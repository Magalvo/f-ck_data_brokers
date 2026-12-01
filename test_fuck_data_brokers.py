"""Tests. Run with:  python -m unittest -v

Everything runs in a temporary folder with made-up people and brokers. Nothing is sent and nothing is downloaded.
"""
import contextlib
import io
import json
import os
import re
import ssl
import subprocess
import tempfile
import textwrap
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

import fuck_data_brokers as fdb

REGISTRY = (
    '﻿Broker ID,Data broker name:,"Doing Business As (DBA)\n if applicable:",Data broker primary website:,'
    'Data broker primary contact email address:,Data broker country:,'
    "Data broker's primary website that contains details on how consumers can exercise their CA Consumer Privacy rights:\n"
    + ''.join(str(n) + ',Example Broker ' + str(n) + ',,https://broker' + str(n) + '.example.com,Privacy@Broker' + str(n) + '.example.com,US,https://broker'
              + str(n) + '.example.com/privacy\n' for n in range(1, 31))
    + 'x,Not A Row,,,,,\n'
)

OREGON = (
    'LICENSE NO.,FACILITY NAME,DOING BUSINESS AS,UPDATE DATE,OPT OUT EMAIL,OPT OUT STREET ADDRESS,OPT OUT PHONE,OPT OUT WEBSITE,ADDITIONAL WEBSITE,OPT OUT OTHER METHODS,OPT OUT NARRATIVE\n'
    '"DATA-00009","Example Broker 7 LLC","Seven","01/03/2025","OptOut@Broker7.example.com","1 Sample Street","555-0100","broker7.example.com","","https://broker7.example.com/dont_sell","Visit our page"\n'
    '"DATA-00010","Brand New Broker LLC","","11/07/2025","privacy@brandnew.example.com","","","brandnew.example.com","","call us","Email us"\n'
    '"DATA-00011","Form Only Broker Inc","","12/16/2025","","","","formonly.example.com","","",""\n'
    '"","No Licence Row","","","","","","","","",""\n'
)
TEXAS = (
    'Registration Number,Full Legal Name,Data Broker Email Address,Website,Consumer Rights Link\n'
    '20240001,"Brand New Broker, LLC",tx@brandnew.example.com,brandnew.example.com,https://brandnew.example.com/rights\n'
    '20240002,Texas Only Broker LLC,Privacy@TexasOnly.example.com,www.texasonly.example.com,https://texasonly.example.com/optout\n'
    'n/a,No Number Row,,,\n'
)



def imap_heads(box, numbers, arrived=None, blank=b''):
    """What a mail server answers to a fetch of INTERNALDATE and a few header lines for a set of messages."""
    items = [b'9 (FLAGS (\\Seen))']  # servers may slip another message's flag change in first (issue #21)
    for number in numbers.split(b','):
        head = re.split(rb'\r?\n\r?\n', box[number] or blank, maxsplit=1)[0] + b'\r\n\r\n'
        stamp = fdb.imaplib.Time2Internaldate((arrived or {}).get(number, fdb.now())).encode()
        items += [(number + b' (INTERNALDATE ' + stamp + b' BODY[HEADER.FIELDS (FROM SUBJECT MESSAGE-ID)] {' + str(len(head)).encode() + b'}', head), b')']
    return 'OK', items


class Case(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        env = mock.patch.dict(os.environ, {'FDB_HOME': self.folder.name})
        env.start()
        self.addCleanup(env.stop)
        for key in ('FDB_SMTP_HOST', 'FDB_SMTP_PORT', 'FDB_SMTP_SSL', 'FDB_SMTP_CA_FILE', 'FDB_SMTP_PASS', 'FDB_SMTP_USER',
                    'FDB_IMAP_HOST', 'FDB_IMAP_PORT', 'FDB_IMAP_TLS', 'FDB_IMAP_CA_FILE', 'FDB_IMAP_AUTHSERV_ID',
                    'FDB_IMAP_USER', 'FDB_IMAP_PASS'):
            os.environ.pop(key, None)
        self.state = fdb.load()
        # The tests build their own lists; the platform file shipped with the tool is used only by the tests that say so.
        self.platforms, fdb.APPS_LIST = fdb.APPS_LIST, Path(self.folder.name, 'no-platforms.json')
        self.more, fdb.MORE_LIST = fdb.MORE_LIST, Path(self.folder.name, 'no-more.json')

    def tearDown(self):
        fdb.APPS_LIST, fdb.MORE_LIST = self.platforms, self.more
        self.folder.cleanup()

    def person(self, place='california'):
        fdb.set_profile(self.state, 'Avery Exampleton', 'avery@example.com', 'Sampleville', 'CA', 'USA', place)
        fdb.import_registry(self.state, REGISTRY)

    def sent_request(self, place='california'):
        self.person(place)
        request = fdb.prepare(self.state, 1)[0]
        fdb.mark_sent(self.state, [request['ref']])
        return request

    def test_profile_rejects_nonsense_and_keeps_only_the_minimum(self):
        for name, email, place in [('Avery', 'avery@example.com', 'california'), ('Avery Exampleton', 'nope', 'california'), ('Avery Exampleton', 'avery@example.com', 'mars')]:
            with self.assertRaises(fdb.Oops):
                fdb.set_profile(self.state, name, email, '', '', '', place)
        profile = fdb.set_profile(self.state, '  Avery   Exampleton ', 'avery@example.com', 'Sampleville', 'CA', 'USA', 'california')
        self.assertEqual(profile['name'], 'Avery Exampleton')
        self.assertEqual(sorted(profile), ['city', 'country', 'email', 'name', 'place', 'region'], 'no street, birthday or ID is ever stored')
        with self.assertRaises(fdb.Oops):
            fdb.set_profile(self.state, 'Avery Exampleton', 'avery@example.com', '', '', '', 'california', 'nope')
        with self.assertRaises(fdb.Oops):
            fdb.set_profile(self.state, 'Avery Exampleton', 'avery@example.com', '', '', '', 'california', 'avery@example.com')
        both = fdb.set_profile(self.state, 'Avery Exampleton', 'avery@example.com', 'Sampleville', 'CA', 'USA', 'california', 'avery.other@example.com')
        self.assertEqual(both['email2'], 'avery.other@example.com')
        self.assertIn('Other email address: avery.other@example.com', '\n'.join(fdb.details(both)))
        self.assertEqual(fdb.own_emails(both), ['avery@example.com', 'avery.other@example.com'])
        cleared = fdb.set_profile(self.state, 'Avery Exampleton', 'avery@example.com', 'Sampleville', 'CA', 'USA', 'california', '')
        self.assertNotIn('email2', cleared)

    def test_the_pages_never_offer_a_letter_that_went_out(self):
        self.person('california')
        letters = fdb.prepare(self.state, 3)
        self.state['brokers']['form-a'] = {'name': 'Alpha Forms Inc', 'email': '', 'website': 'https://form-a.example.com'}
        sheet = fdb.prepare_forms(self.state, 1)[0]
        send_page, forms_page = Path(fdb.write_send_page(self.state)), Path(fdb.write_forms_page(self.state))
        self.assertIn(letters[0]['ref'], send_page.read_text(encoding='utf-8'))
        # Sent by the tool, or by hand and marked: the pages already written follow without being asked.
        fdb.mark_sent(self.state, [letters[0]['ref'], sheet['ref']])
        fdb.save(self.state)
        self.assertNotIn(letters[0]['ref'], send_page.read_text(encoding='utf-8'), 'a letter that went out is not offered again')
        self.assertIn(letters[1]['ref'], send_page.read_text(encoding='utf-8'))
        self.assertNotIn(sheet['ref'], forms_page.read_text(encoding='utf-8'))
        # A person who never opened a page does not get one.
        send_page.unlink()
        fdb.save(self.state)
        self.assertFalse(send_page.exists())

    def test_registry_import_reads_real_columns_and_invents_nothing(self):
        counts = fdb.import_registry(self.state, REGISTRY)
        self.assertEqual(counts, {'in_registry': 30, 'new': 30, 'with_email': 30})
        broker = self.state['brokers']['ca-7']
        self.assertEqual(broker['name'], 'Example Broker 7')
        self.assertEqual(broker['email'], 'privacy@broker7.example.com')
        self.assertEqual(broker['rights_url'], 'https://broker7.example.com/privacy')
        self.assertEqual(fdb.import_registry(self.state, REGISTRY)['new'], 0, 'importing twice adds nothing')
        with self.assertRaises(fdb.Oops):
            fdb.import_registry(self.state, 'Wrong,Columns\n1,2\n')
        with self.assertRaises(fdb.Oops):
            fdb.import_registry(self.state, REGISTRY.split('\n')[0] + '\n' + '\n'.join(REGISTRY.split('\n')[2:5]) + '\n')

    def test_each_place_gets_its_own_law_and_the_letter_carries_no_street_address(self):
        cites = {'california': '1798.105', 'us_other': 'my state of residence', 'quebec': 'section 28.1', 'canada_other': 'Principle 4.3.8', 'eu': 'Article 17(1) of the General Data Protection Regulation',
                 'uk': 'UK General Data Protection Regulation', 'brazil': 'Law No. 13,709/2018', 'australia': 'Australian Privacy Principle 7.6',
                 'switzerland': 'Article 30 paragraph 2 letter b', 'mexico': 'Article 24 of Mexico', 'south_africa': 'section 11(3)(b)', 'japan': 'Article 27, paragraph (2)',
                 'chile': 'Law No. 19.628', 'argentina': 'Law No. 25,326', 'colombia': 'Law 1581 of 2012', 'ecuador': 'Organic Law on Personal Data Protection',
                 'peru': 'Law No. 29733', 'uruguay': 'Law No. 18,331', 'israel': 'section 17F(b)', 'other': 'your privacy policy'}
        for place, cite in cites.items():
            state = {'profile': None, 'brokers': {}, 'requests': {}}
            fdb.set_profile(state, 'Avery Exampleton', 'avery@example.com', 'Sampleville', 'CA', 'USA', place)
            fdb.add_broker(state, 'Example Broker', 'privacy@broker.example.com')
            request = fdb.prepare(state)[0]
            self.assertIn(cite, request['body'], place)
            self.assertIn('This is my own request', request['body'])
            self.assertIn('Full legal name: Avery Exampleton', request['body'])
            self.assertIn('City and region (no street address): Sampleville, CA, USA', request['body'])
            self.assertIn(request['ref'], request['subject'])
            self.assertTrue(Path(request['draft']).exists())
        self.assertEqual(set(fdb.PLACES[p][1] for p in fdb.PLACES), set(fdb.LAW_TEXT), 'every place has a letter')
        self.assertEqual(set(fdb.LAW_TEXT), set(fdb.DEADLINE_DAYS) & set(fdb.REGULATOR) & set(fdb.LAW_NAME))

    def test_letters_are_written_once_per_broker_and_respect_the_limit(self):
        self.person()
        self.assertEqual(len(fdb.prepare(self.state, 5)), 5)
        self.assertEqual(len(fdb.prepare(self.state, 100)), 25)
        self.assertEqual(fdb.prepare(self.state, 100), [], 'nobody is written to twice')
        refs = list(self.state['requests'])
        self.assertEqual(len(fdb.mark_sent(self.state, refs)), 30)
        self.assertEqual(fdb.mark_sent(self.state, refs), [], 'sent once')
        request = self.state['requests'][refs[0]]
        self.assertEqual(request['due_at'] - request['sent_at'], 45 * fdb.DAY)

    def test_replies_are_read_for_what_they_mean(self):
        cases = {
            'Your information has been deleted from our systems.': 'done',
            'We have removed your records and opted you out of future sales.': 'done',
            'We were unable to locate any records matching the information provided.': 'no_record',
            'To proceed, please send a copy of your government-issued photo ID.': 'wants_id',
            'Please submit your request through our privacy portal.': 'use_form',
            'This mailbox does not accept privacy requests by email.': 'use_form',
            'We need additional information to locate your record.': 'wants_details',
            'We are unable to process your request.': 'refused',
            'Your request has been denied.': 'refused',
            'Thank you for contacting us. We have received your request. Ticket 48213.': 'received',
            'Greetings from the support team.': 'unclear',
            'Your privacy request has been processed.': 'unclear',
            'We have opted you out of future sales.': 'unclear',
            # Replies that were once misread. A wrong "no record" would close a request that is still open.
            'We do not have sufficient information to verify your identity. Please provide additional information.': 'wants_details',
            'Your data will be deleted within 45 days.': 'received',
            'Your request cannot be completed at this time.': 'refused',
            'We have not deleted your data because we could not verify you.': 'refused',
            'Unfortunately your information cannot be removed.': 'refused',
            'We have no record of you in our systems.': 'no_record',
            'We do not hold any personal information about you.': 'no_record',
            'To opt out, please visit https://example.com/optout': 'use_form',
            'Please click the link below to verify your email address and confirm your request.': 'click_link',
            'Your information has been deleted. If you need additional information, contact us.': 'done',
            # Something that will happen later, or is not needed, is not what the reply says now.
            'We will be in touch once all necessary actions have been completed.': 'received',
            'We will contact you if we need any additional information.': 'received',
            'You do not need to fill in the opt-out form.': 'unclear',
            'It has not been completed yet. Our team will email you when it is done.': 'received',
            # ... and the rest of a reply still counts.
            'After review, your information has been deleted.': 'done',
            'If you want us to proceed, please send a copy of your passport.': 'wants_id',
            'Once you provide additional information, we will continue.': 'wants_details',
            'If you would like us to proceed please provide additional information so we can locate you.': 'wants_details',
            'You do not need to call us. Please submit your request through our privacy portal.': 'use_form',
        }
        for text, kind in cases.items():
            self.assertEqual(fdb.classify(text), kind, text)
        self.assertEqual(set(fdb.MEANING), {kind for kind, _ in fdb.REPLY_RULES} | {'unclear'})

    def test_real_replies_that_were_misread(self):
        # An acknowledgement that was read as "done", which would have closed the request and stopped the reminders.
        acknowledgement = (
            'Hi, Thank you for contacting us. We\'re writing to confirm that we have received your privacy request and have '
            'begun processing it in accordance with applicable privacy regulations. Our team is now working on your request, '
            'and we will be in touch if we need any additional information from you or once all necessary actions have been '
            'completed. If you have any questions or need additional assistance, please feel free to contact us. '
            'Reference Code: 0000. Regards, Privacy Officer')
        self.assertEqual(fdb.classify(acknowledgement), 'received')
        # A status update that was read as "use our form", though it says the form is not needed.
        status = (
            'Thank you for following up, and we apologize for the delay in getting back to you. Here is where your request '
            'stands. The deletion request we submitted for you on November 26 is on file with our Data Privacy team under '
            'reference #0000. It has not been completed yet, so your information can still appear on our site until it is. '
            'You do not need to submit another request or fill in the opt-out form. The request on file covers it. Our Data '
            'Privacy team will email you directly once it is completed, or if they need anything more from you to verify the '
            'request. We are closing this ticket only because your question has been answered. Your removal request itself '
            'stays open with the Data Privacy team under reference #0000.')
        self.assertEqual(fdb.classify(status), 'received')
        # An address that is not read for requests, which names the right one after some explanation: read as "use our form".
        moved = (
            'Hello, Thank you for contacting us. Please note that this mailbox (privacy@broker1.example.com) is not monitored for '
            'Data Subject Requests (DSRs). To ensure your request is received and processed promptly, please submit your request '
            'through one of the following channels: Data Subject Requests (DSRs) Email: requests@broker1.example.com Web Form: Privacy Center')
        self.assertEqual(fdb.classify(moved), 'moved')
        request = self.sent_request('california')
        self.assertEqual(fdb.read_reply(self.state, request['ref'], moved)['kind'], 'moved')
        self.assertEqual(self.state['brokers'][request['broker']]['email'], 'requests@broker1.example.com', 'the letter goes to the address they named on their own domain')
        # An autoreply that points to the broker's portal, read as "wants more details" because it offers further details.
        portal = (
            'THIS EMAIL RESPONSE IS AN AUTOREPLY. Thank you for contacting us. THIS EMAIL INBOX IS NOT MONITORED REGULARLY. '
            'IF YOU REQUIRE ACTION, PLEASE DO THE FOLLOWING: To ensure efficient processing of any request please utilize the '
            'appropriate link provided below to access our submission portal for the type of request you would like to make. '
            'If you would like to make a data deletion request, please click here. If you require further details regarding '
            'the type of request you would like to make or for general matters, please visit our Privacy Policy.')
        self.assertEqual(fdb.classify(portal), 'use_form')
        for offer in ('For more information, please see our privacy policy.', 'For further details about our practices, visit our site.'):
            self.assertNotEqual(fdb.classify(offer), 'wants_details', offer)
        for demand in ('If you want us to process this request please provide your full address and date of birth.',
                       'If you require us to delete your data please provide the email address associated with your account.',
                       'For further details on your request we will need your date of birth and postal address.'):
            self.assertEqual(fdb.classify(demand), 'wants_details', demand)  # no comma to stop at, and still a demand
        # Replies from a run of several hundred brokers that were read as "unclear", "done" or "refused".
        # Each is a broker's own wording, trimmed, with names taken out.
        replies = {
            'Privacy requests sent by email are not processed. To opt out of the sale or sharing of your personal information, or to ask us to delete or show you your information, please use one of these two methods.': 'use_form',
            'This email address is dedicated to customer service inquiries and is not intended for privacy-related requests. We do not accept privacy requests submitted via email.': 'use_form',
            'We do not accept data requests through email. For data deletion requests you must submit through the privacy portal.': 'use_form',
            'To complete your request, please use our self-service removal form here.': 'use_form',
            'If you wish to make a personal information request, please use our Personal Information Request Form. That form is the designated method that we use.': 'use_form',
            'If you believe we have collected personal data on you, and would like it removed, please complete a request for removal by completing this form.': 'use_form',
            'In order to help you with your data rights request, you must fill out the following form.': 'use_form',
            'Please complete this Data Subject Request Form. We cannot process your request until we have received the completed form.': 'use_form',
            'You can exercise your privacy rights under applicable law, including GDPR, using our Privacy Choices Portal.': 'use_form',
            'Result. No record was found. We hold no personal data relating to the details you provided.': 'no_record',
            'A search based on your name, email and phone number has provided no results.': 'no_record',
            'We do not hold any information associated with your name, email, phone, address or other directly-identifiable information you may have provided.': 'no_record',
            'We have processed your data request, and we were unable to find any data matching your request in our records as of this date.': 'no_record',
            'Your privacy request is complete. We did not find your information in our records. We added the contact details you provided to our suppression list.': 'no_record',
            "Thanks for reaching out! We'll review your request and follow-up if necessary.": 'received',
            'Thanks for getting in touch with us. We aim to get back to all of our customers within 24 hours.': 'received',
            'Your request has been successfully submitted. Your Request ID is shown below.': 'received',
            'If you are asking us to delete your personal data, we can confirm that we will delete all personal data associated with your email.': 'received',
        }
        # And what those wider rules must leave alone: "we could not find you" followed by a demand is still the demand, so it
        # gets its answer; thanks for a form is a receipt; a contact form in a footer is not a demand; a deletion is still done.
        replies = {
            'We were unable to locate any records matching the information you provided. Please provide your date of birth and current address so we can search again.': 'wants_details',
            'We could not locate any records for you. To proceed, please send a copy of your government-issued ID.': 'wants_id',
            'We have processed your request. Unfortunately we could not find you; please provide your date of birth.': 'wants_details',
            'Thank you for completing our request form. Your ticket number is 12345.': 'received',
            'We have received your request and will respond within 45 days. Please do not reply to this email; for questions please use our contact form.': 'received',
            'You can use the form on our website or reply to this email, whichever you prefer. We have received your request.': 'received',
            'We have processed your request. Your data has been deleted. We could not find you on our marketing list.': 'done',
        }
        for text, kind in replies.items():
            self.assertEqual(fdb.classify(text), kind, text)

    def test_a_reply_it_cannot_read_is_taught_once_and_read_from_then_on(self):
        request = self.sent_request('california')
        odd = 'Your file is now in the purge queue with our vendor.'
        first = fdb.read_reply(self.state, request['ref'], odd)
        self.assertEqual(first['kind'], 'unclear')
        self.assertIn('teach', first['meaning'])
        # What it is taught must be a meaning it knows and plain words that say nothing about the person.
        for kind, phrase in [('nonsense', 'purge queue'), ('unclear', 'purge queue'), ('received', 'queue'),
                             ('received', 'ticket 4471 purge queue'), ('received', 'write to sample@example.com please'), ('received', 'see example.com/optout page')]:
            with self.assertRaises(fdb.Oops, msg=phrase):
                fdb.teach(self.state, kind, phrase)
        # Each refusal says what was wrong, so a phrase that is only too long is not mistaken for one that names someone.
        with self.assertRaisesRegex(fdb.Oops, 'that was 14'):
            fdb.teach(self.state, 'received', 'please allow sufficient time for our team to verify your identity and process it')
        with self.assertRaisesRegex(fdb.Oops, 'numbers, addresses and links'):
            fdb.teach(self.state, 'received', 'ticket 4471 purge queue')
        self.assertEqual(fdb.teach(self.state, 'received', '  In the PURGE queue ')['share'], ['received: in the purge queue'])
        self.assertEqual(fdb.read_reply(self.state, request['ref'], odd)['kind'], 'received')
        # Teaching the same words again changes the rule; it does not pile up.
        fdb.teach(self.state, 'done', 'in the purge queue')
        self.assertEqual(fdb.share(self.state), ['done: in the purge queue'])
        # What a person teaches is checked before the built-in rules.
        self.assertEqual(fdb.classify('We have received your request.', [['refused', 'received your request']]), 'refused')
        self.assertEqual(fdb.classify(odd), 'unclear')
        self.assertTrue(all(len(rule) == 2 and rule[0] in fdb.MEANING for rule in fdb.LEARNED))

    def test_more_than_brokers_lists_only_steps_for_where_the_person_lives_each_with_its_official_page(self):
        seen = set()
        for place in fdb.PLACES:
            fdb.set_profile(self.state, 'Sample Person', 'sample@example.com', 'Town', '', '', place)
            steps = fdb.more(self.state)
            seen.update(steps)
            self.assertTrue(all('https://' in step for step in steps), place)
            self.assertEqual(bool(steps), place not in ('brazil', 'switzerland', 'mexico', 'south_africa', 'japan', 'chile', 'argentina', 'colombia', 'ecuador', 'peru', 'uruguay', 'israel', 'other'), place)
        self.assertEqual(len(seen), len(fdb.MORE))
        self.assertTrue(all(place in fdb.PLACES for places, _ in fdb.MORE for place in places))
        fdb.set_profile(self.state, 'Sample Person', 'sample@example.com', 'Town', '', '', 'uk')
        self.assertTrue(all('Do Not Call' not in step and 'credit' not in step.lower() for step in fdb.more(self.state)))

    def test_a_bounce_a_moved_address_and_a_broker_that_said_done_long_ago(self):
        request = self.sent_request('california')
        ref, broker = request['ref'], self.state['brokers'][request['broker']]
        domain = broker['email'].split('@')[1]
        # An address somewhere else is never believed, whatever the reply says.
        elsewhere = fdb.read_reply(self.state, ref, 'This mailbox is no longer monitored. Please write to privacy@somewhere-else.example instead.')
        self.assertEqual((elsewhere['kind'], request['state'], broker['email'].split('@')[1]), ('moved', 'sent', domain))
        # An address on the broker's own domain is, and the same letter is ready to go there.
        moved = fdb.read_reply(self.state, ref, 'Please send your request to dsar@' + domain + ' instead. Thank you.')
        self.assertEqual((moved['kind'], request['state'], broker['email']), ('moved', 'draft', 'dsar@' + domain))
        self.assertIn(ref, [item['ref'] for item in fdb.unsent(self.state)])
        fdb.mark_sent(self.state, [ref])
        # A bounce is not silence to be chased: the request stops at "their address is dead", or moves to their form.
        bounce = 'Delivery Status Notification (Failure). Address not found. Your message was not delivered. Subject: ' + request['subject']
        self.assertEqual(fdb.classify(bounce), 'bounced')
        self.assertEqual(fdb.read_reply(self.state, '', bounce)['kind'], 'bounced')
        self.assertIn(request['state'], ('bounced', 'form'))
        self.assertEqual(fdb.chase(self.state)['reminders'], [])
        fdb.status(self.state)
        # A broker that said "done" is left alone for AGAIN_DAYS, then asked again with a new letter.
        request['state'] = 'done'
        self.assertNotIn(request['broker'], [r['broker'] for r in fdb.prepare(self.state, 999)])
        request['sent_at'] = fdb.now() - (fdb.AGAIN_DAYS + 1) * fdb.DAY
        again = [r for r in fdb.prepare(self.state, 999) if r['broker'] == request['broker']]
        self.assertEqual(len(again), 1)
        self.assertNotEqual(again[0]['ref'], ref)
        self.assertEqual(fdb.prepare(self.state, 999), [])
        for text, kind in {'Your information has been deleted. Questions? Write to privacy@example.com instead of replying.': 'done',
                           'This mailbox is not monitored. Please use our web form.': 'use_form',
                           'We have received your request and will respond within 45 days.': 'received'}.items():
            self.assertEqual(fdb.classify(text), kind, text)

    def raw_mail(self, sender, subject, body, ident=None, markup=False, headers=None):
        from email.message import EmailMessage
        message = EmailMessage()
        if sender is not None:
            message['From'] = sender
        if subject is not None:
            message['Subject'] = subject
        if ident is not None:
            message['Message-ID'] = ident
        for name, value in (headers or {}).items():
            message[name] = value
        message.set_content(body, subtype='html' if markup else 'plain')
        return bytes(message)

    def imap_server(self, boxes, calls=None):
        """A stand-in for the IMAP mailbox: `boxes` maps `ref` -> {msg_num: raw_bytes_or_None}."""
        calls = [] if calls is None else calls
        flat = {number: raw for per_ref in boxes.values() for number, raw in per_ref.items()}
        # A message whose body never comes back still has headers: its subject names the request it is filed under.
        heads = {number: raw or ('Subject: Re: ' + ref).encode() for ref, per_ref in boxes.items() for number, raw in per_ref.items()}

        class Mailbox:
            def __init__(self, host, ssl_context=None):
                calls.append(('connect', host, ssl_context is not None))

            def __enter__(self):
                return self

            def __exit__(self, *problem):
                return False

            def login(self, user, password):
                calls.append(('login', user, password))
                if password != 'app-password-for-test':
                    raise fdb.imaplib.IMAP4.error('AUTHENTICATIONFAILED')

            def select(self, folder, readonly=False):
                calls.append(('select', folder, readonly))

            def search(self, charset, *criteria):
                calls.append(('search',) + criteria)
                return 'OK', [b' '.join(sorted(flat))]

            def fetch(self, number, what):
                calls.append(('fetch', what))
                if what.startswith('(INTERNALDATE'):
                    return imap_heads(heads, number)
                raw = flat.get(number)
                # Servers may slip another message's flag change in first, or send no body at all (issue #21).
                return 'OK', [b'9 (FLAGS (\\Seen))', (b'x', raw), b')'] if raw else [number + b' (BODY[] NIL)']

        return Mailbox, calls

    def test_replies_are_read_from_the_persons_own_mailbox_without_changing_it(self):
        request = self.sent_request('california')
        ref, broker = request['ref'], self.state['brokers'][request['broker']]
        draft = fdb.prepare(self.state, 1)[0]
        domain = broker['email'].split('@')[1]
        auth = {'Authentication-Results': 'mx.example.com; dmarc=pass (p=reject) header.from=' + domain}
        box = {b'1': self.raw_mail('Privacy Team <noreply@' + domain + '>', 'Re: ' + request['subject'], '<p>Your information <b>has&nbsp;been deleted</b>. We&#39;re done.</p>', '<one@example.com>', True, headers=auth),
               b'2': self.raw_mail('helper@somewhere-else.example', 'Re: ' + request['subject'], 'Please send a copy of your passport.', '<two@example.com>'),
               b'3': self.raw_mail(self.state['profile']['email'], request['subject'], 'my own letter', '<three@example.com>'),
               b'4': None}  # a match whose body never comes back
        Mailbox, calls = self.imap_server({ref: box})

        with self.assertRaises(fdb.Oops, msg='a provider it does not know is said so, not guessed'):
            fdb.inbox(self.state, 'app-password-for-test', Mailbox)
        self.assertEqual(calls, [])
        os.environ['FDB_IMAP_HOST'] = 'imap.example.com'
        os.environ['FDB_IMAP_AUTHSERV_ID'] = 'mx.example.com'
        with self.assertRaises(fdb.Oops):
            fdb.inbox(self.state, 'wrong', Mailbox)
        found = fdb.inbox(self.state, 'app-password-for-test', Mailbox)
        self.assertEqual([item['kind'] for item in found], ['done', 'stranger'])
        self.assertEqual(request['state'], 'done', 'the reply from the broker\'s own domain was acted on; the stranger\'s was not')
        evidence = fdb.request_history(self.state, ref)['evidence']
        self.assertEqual((evidence[1]['message_id'], evidence[1]['authentication']), ('<one@example.com>', 'dmarc_pass'))
        self.assertIn('has been deleted', evidence[1]['excerpt'])
        self.assertEqual(evidence[2]['review'], 'pending')
        self.assertIn('somewhere-else.example', found[1]['meaning'])
        # It only looks: the folder is opened read-only, messages are peeked at, and only its own references are searched for.
        self.assertIn(('select', 'INBOX', True), calls)
        self.assertEqual({call[1] for call in calls if call[0] == 'fetch'}, {'(INTERNALDATE BODY.PEEK[HEADER.FIELDS (FROM SUBJECT MESSAGE-ID)])', '(BODY.PEEK[])'})
        since = fdb.imap_day(request['sent_at'])
        self.assertEqual([call[1:] for call in calls if call[0] == 'search'], [('SINCE', since)], 'one search a look, for mail since the first letter; the matching is done here')
        self.assertNotIn(b'my own letter', b''.join(str(call).encode() for call in calls))
        self.assertEqual(sum(1 for call in calls if call == ('fetch', '(BODY.PEEK[])')), 3, 'only the matches are downloaded, and not your own letter')
        self.assertTrue(all(call[2] for call in calls if call[0] == 'connect'))
        self.assertNotIn(draft['ref'], str(calls))
        # A second look reads nothing twice.
        self.assertEqual(fdb.inbox(self.state, 'app-password-for-test', Mailbox), [])
        self.assertNotIn('app-password-for-test', json.dumps(self.state))

    def test_a_bounce_and_a_reply_that_drops_the_reference_are_still_read(self):
        from email.message import EmailMessage
        fdb.set_profile(self.state, 'Avery Exampleton', 'avery@example.com', 'Sampleville', 'CA', 'USA', 'california')  # only the brokers below
        for n in (1, 2, 3):
            self.state['brokers']['b-' + str(n)] = {'name': 'Broker ' + str(n), 'email': 'privacy@broker' + str(n) + '.example.com', 'website': 'https://broker' + str(n) + '.example.com'}
        self.state['brokers']['b-4'] = {'name': 'Broker 1 Again', 'email': 'other@broker1.example.com', 'website': 'https://broker1.example.com'}  # once privacy@broker4, corrected
        self.state['brokers']['b-5'] = {'name': 'Free Mail Broker', 'email': 'brokerfive@freemail.example.com', 'website': ''}
        made = {r['broker']: r for r in fdb.prepare(self.state, 10)}
        fdb.mark_sent(self.state, [r['ref'] for r in made.values()])
        dead, quiet = made['b-2'], made['b-3']
        self.state['brokers']['b-2']['website'] = ''  # no form to fall back on, so the bounce closes the request

        bounce = EmailMessage()
        bounce['From'], bounce['Subject'], bounce['Message-ID'] = 'Mail Delivery Subsystem <mailer-daemon@mail.example.com>', 'Delivery Status Notification (Failure)', '<bounce@example.com>'
        bounce['Authentication-Results'] = 'mx.example.com; dmarc=pass header.from=mail.example.com'
        fdb.add_evidence(dead, fdb.now(), event='sent', source='smtp', to='privacy@broker2.example.com', message_id='<outbound@example.com>')
        bounce.set_content("Address not found. Your message wasn't delivered to privacy@broker2.example.com because the address couldn't be found.")
        bounce.add_attachment('From: x\nSubject: ' + dead['subject'] + '\nMessage-ID: <outbound@example.com>\n', subtype='rfc822-headers')
        reply = EmailMessage()
        reply['From'], reply['Subject'], reply['Message-ID'] = 'privacy@broker3.example.com', 'Identity Verification Required', '<reply@example.com>'
        reply['Authentication-Results'] = 'mx.example.com; dmarc=pass header.from=broker3.example.com'
        reply.set_content("Please respond to this email with a copy of your driver's license or passport.\n\n> Subject: " + quiet['subject'])
        # Mail from the broker's domain that does not name the request may be about something else entirely.
        receipt = EmailMessage()
        receipt['From'], receipt['Subject'], receipt['Message-ID'] = 'orders@broker3.example.com', 'Your order', '<receipt@example.com>'
        receipt.set_content('Your payment has been processed. Thank you for shopping with us.')
        # A server still trying says so in its delivery report; it has not given up.
        delay = ('From: Mail Delivery Subsystem <mailer-daemon@mail.example.com>\nSubject: Delivery Status Notification (Delay)\nMessage-ID: <delay@example.com>\n'
                 'MIME-Version: 1.0\nContent-Type: multipart/report; report-type=delivery-status; boundary="b"\n\n'
                 '--b\nContent-Type: text/plain\n\nDelivery incomplete. There was a temporary problem delivering your message to privacy@broker3.example.com. Gmail will retry for 46 more hours.\n'
                 '--b\nContent-Type: message/delivery-status\n\nReporting-MTA: dns; mail.example.com\n\nFinal-Recipient: rfc822; privacy@broker3.example.com\nAction: delayed\nStatus: 4.4.1\n'
                 '--b\nContent-Type: text/rfc822-headers\n\nTo: privacy@broker3.example.com\nSubject: ' + quiet['subject'] + '\n--b--\n').encode()
        # Outlook's bounce carries the letter's subject, so the reference search finds it; it still must name the address in use now.
        outlook = EmailMessage()
        outlook['From'], outlook['Subject'], outlook['Message-ID'] = 'postmaster@outlook.example.com', 'Undeliverable: ' + made['b-4']['subject'], '<outlook@example.com>'
        outlook.set_content("Your message to privacy@broker4.example.com couldn't be delivered.")
        # A bounce from before the letter was sent again to a corrected address names the old address. It is not a bounce of this letter.
        old = EmailMessage()
        old['From'], old['Subject'], old['Message-ID'] = 'Mail Delivery Subsystem <mailer-daemon@mail.example.com>', 'Delivery Status Notification (Failure)', '<old-bounce@example.com>'
        old.set_content("Address not found. Your message wasn't delivered to privacy@broker4.example.com because the domain couldn't be found.")
        old.add_attachment('From: x\nTo: privacy@broker4.example.com\nSubject: ' + made['b-4']['subject'] + '\n', subtype='rfc822-headers')
        # Mail from a domain two open requests share, from a free mail domain, or from before the letter, names nobody.
        shared_domain, free, early = EmailMessage(), EmailMessage(), EmailMessage()
        for message, sender, ident in ((shared_domain, 'news@broker1.example.com', '<shared@example.com>'), (free, 'brokerfive@freemail.example.com', '<free@example.com>'),
                                       (early, 'privacy@broker3.example.com', '<early@example.com>')):
            message['From'], message['Subject'], message['Message-ID'] = sender, 'Your data has been deleted', ident
            message.set_content('Your data has been deleted.')
        box = {b'5': bytes(outlook), b'6': bytes(old), b'7': bytes(bounce), b'8': bytes(reply), b'9': bytes(receipt), b'10': delay,
               b'11': bytes(shared_domain), b'12': bytes(free), b'13': bytes(early)}
        arrived = {b'13': dead['sent_at'] - 3 * fdb.DAY}  # a server's search by day can still return it
        searched, fetched = [], []

        class Mailbox:
            def __init__(self, host, ssl_context=None):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *problem):
                return False

            def login(self, user, password):
                pass

            def select(self, folder, readonly=False):
                assert readonly

            def search(self, charset, *criteria):
                searched.append(criteria)
                return 'OK', [b' '.join(sorted(box, key=int)) if criteria == ('SINCE', fdb.imap_day(dead['sent_at'])) else b'']

            def fetch(self, number, what):
                fetched.append(number)
                return imap_heads(box, number, arrived) if what.startswith('(INTERNALDATE') else ('OK', [(b'x', box[number]), b')'])

        os.environ['FDB_IMAP_HOST'] = 'imap.example.com'
        os.environ['FDB_IMAP_AUTHSERV_ID'] = 'mx.example.com'
        self.addCleanup(os.environ.pop, 'FDB_IMAP_HOST', None)
        shared = mock.patch.object(fdb, 'SHARED_MAIL', fdb.SHARED_MAIL | {'freemail.example.com'})
        shared.start()
        self.addCleanup(shared.stop)
        found = fdb.inbox(self.state, 'app-password-for-test', Mailbox)
        self.assertEqual([(item['ref'], item['kind']) for item in found], [(dead['ref'], 'bounced'), (quiet['ref'], 'wants_id'), (quiet['ref'], 'unconfirmed'), (quiet['ref'], 'delayed')])
        self.assertEqual(dead['state'], 'bounced', 'the bounce is matched by the copy of the letter it carries')
        self.assertIn('I do not agree to send one', found[1]['answer']['body'], 'the reply that names the request only in its quote is answered like any other')
        self.assertEqual((found[2]['reads_as'], found[2]['answer']), ('unclear', None))
        self.assertNotIn(quiet['state'], ('done', 'bounced'), 'neither the delay nor the receipt closed the request')
        self.assertFalse({b'11', b'12', b'13'} & set(fetched[1:]), 'a shared domain, a free mail domain and mail from before the letter are not downloaded')
        self.assertEqual(len(searched), 1)
        before = len(fetched)
        self.assertEqual(fdb.inbox(self.state, 'app-password-for-test', Mailbox), [], 'nothing is read twice')
        self.assertEqual(len(fetched) - before, 1, 'nor downloaded twice, not even a bounce of an old address: only the header list is asked for again')
        self.assertNotIn(made['b-4']['state'], ('bounced', 'form'), 'the old bounce left the corrected letter alone')
        self.assertEqual(fdb.imap_day(fdb.DAY), '01-Jan-1970', 'a server dates mail in its own timezone, so the search starts a day early')

    def test_form_sheets_can_be_kept_to_brokers_the_person_names(self):
        self.person()
        for key, name in (('form-a', 'Alpha Forms Inc'), ('form-b', 'Beta Lookup LLC'), ('form-c', 'Gamma Forms Ltd')):
            self.state['brokers'][key] = {'name': name, 'email': '', 'website': 'https://' + key + '.example.com'}
        self.assertEqual([self.state['brokers'][r['broker']]['name'] for r in fdb.prepare_forms(self.state, 10, 'beta')], ['Beta Lookup LLC'])
        fdb.save(self.state)
        result = fdb.mcp_reply({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'fdb_forms', 'arguments': {'match': 'gamma'}}})['result']
        self.assertFalse(result['isError'])
        named = [form['broker'] for form in json.loads(result['content'][0]['text'])['forms']]
        self.assertEqual(sorted(named), ['Beta Lookup LLC', 'Gamma Forms Ltd'], 'over MCP too, only the named broker gets a new sheet; the earlier one is still waiting')
        self.assertNotIn('Alpha Forms Inc', named)

    def test_a_platform_is_never_written_to_unless_named_and_its_account_is_left_alone_unless_asked(self):
        shipped = json.loads(self.platforms.read_text(encoding='utf-8'))
        self.assertGreater(len(shipped['platforms']), 10)
        for entry in shipped['platforms']:
            self.assertEqual(sorted(set(entry) - {'name', 'email', 'website', 'rights_url', 'delete_url', 'export_url', 'evidence', 'checked'}), [], entry['name'])
            self.assertRegex(entry['evidence'], r'^https://', entry['name'] + ' says where it was read')
            self.assertRegex(entry['checked'], r'^\d{4}-\d\d-\d\d$')
            self.assertTrue(all(str(value).startswith('https://') for key, value in entry.items() if key.endswith('_url')), entry['name'])
        fdb.APPS_LIST = self.platforms
        found = fdb.read_more()
        self.assertEqual(len(found), len(shipped['platforms']), 'every shipped platform has a name, a way to reach it and evidence')
        self.assertTrue(all(key.startswith('app-') and broker['source'] == 'platform, read on its own pages' for key, broker in found.items()))
        self.person('eu')
        fdb.take(self.state, found)
        named = next(broker for broker in found.values() if broker['email'])
        # The routine, plain letters and the forms page never touch a platform.
        everyone = fdb.prepare(self.state, 9999) + fdb.prepare_forms(self.state, 9999)
        self.assertGreater(len(everyone), 5)
        self.assertFalse([r for r in everyone if r['broker'].startswith('app-')])
        self.assertEqual(fdb.prepare(self.state, 9999), [], 'a second pass, as the routine makes, still writes to no platform')
        self.assertFalse([r for r in self.state['requests'].values() if r['broker'].startswith('app-')])
        # Named, it gets a letter that leaves the account alone.
        kept = fdb.prepare(self.state, 5, named['name'])
        self.assertEqual(len(kept), 1)
        self.assertIn('I am not asking you to close it', kept[0]['body'])
        self.assertIn('Article 17', kept[0]['body'], 'the law of the place the person lives is still the one quoted')
        self.assertNotIn('closes the account', kept[0]['body'])
        self.assertNotIn('I am not pointing to one listing', kept[0]['body'])
        # Asked for everything, the letter says so in words nobody can misread. An AI cannot ask for that.
        del self.state['requests'][kept[0]['ref']]
        everything = fdb.prepare(self.state, 5, named['name'], everything=True)
        self.assertIn('this closes the account and cannot be undone', everything[0]['body'])
        self.assertNotIn('I am not asking you to close it', everything[0]['body'])
        del self.state['requests'][everything[0]['ref']]
        fdb.save(self.state)
        written = fdb.call_tool('fdb_write_letters', {'match': named['name'], 'everything': 'yes'})
        self.assertEqual(written['written'], 1)
        self.assertIn('I am not asking you to close it', Path(written['letters'][0]['draft']).read_text(encoding='utf-8').replace('=\n', ''))
        # "everything" changes nothing for a broker: its letter is the same one as before.
        broker = next(b for key, b in self.state['brokers'].items() if key.startswith('ca-'))
        profile = self.state['profile']
        self.assertEqual(fdb.first_letter(profile, broker, 'gdpr', 'req-00000000'), fdb.first_letter(profile, broker, 'gdpr', 'req-00000000', None))
        # The company's own pages are shown, and the list reports a platform as what it is.
        listed = fdb.apps(self.state, named['name'])
        self.assertEqual([item['name'] for item in listed], [named['name']])
        self.assertEqual(len(fdb.call_tool('fdb_apps', {})['platforms']), len(found))
        self.assertTrue(all(item['their_privacy_page'].startswith('https://') or item['letter'].startswith('letters') for item in fdb.apps(self.state)))
        target = Path(self.folder.name, 'list.json')
        with mock.patch.object(fdb, 'SOURCES', [dict(source, least=1, url='') for source in fdb.SOURCES]):
            report = fdb.write_list(target)
        self.assertTrue(report['new'] and all(name.endswith('(a platform, not a broker)') for name in report['new']))

    def test_a_reported_broker_of_one_place_is_only_written_to_by_people_who_live_there(self):
        fdb.MORE_LIST = self.more
        shipped = json.loads(fdb.MORE_LIST.read_text(encoding='utf-8'))['brokers']
        self.assertTrue(shipped)
        for entry in shipped:
            self.assertEqual(sorted(set(entry) - {'name', 'email', 'website', 'rights_url', 'evidence', 'checked', 'only'}), [], entry['name'])
            self.assertRegex(entry['evidence'], r'^https://', entry['name'] + ' says where it was read')
            self.assertTrue(set(entry.get('only', [])) <= set(fdb.PLACES), entry['name'])
        found = fdb.read_more()
        self.assertEqual(len(found), len(shipped))
        local = {key for key, broker in found.items() if broker.get('only') == ['eu'] and broker['email']}
        self.assertTrue(local)
        self.person('california')
        fdb.take(self.state, found)
        self.assertFalse(local & {r['broker'] for r in fdb.prepare(self.state, 9999) + fdb.prepare_forms(self.state, 9999)}, 'someone in California is never made to write to them')
        fdb.set_profile(self.state, 'Avery Exampleton', 'avery@example.com', 'Sampleville', '', 'Austria', 'eu')
        self.assertEqual(local & {r['broker'] for r in fdb.prepare(self.state, 9999)}, local, 'someone in the European Union is')

    def test_an_id_demand_is_answered_once_then_gets_a_final_notice_then_the_regulator(self):
        request = self.sent_request('california')
        ref = request['ref']
        first = fdb.read_reply(self.state, ref, 'Please send a copy of your driver\'s license.')
        self.assertEqual(first['kind'], 'wants_id')
        self.assertIn('I do not agree to send one', first['answer']['body'])
        self.assertIn('11 CCR section 7026', first['answer']['body'])
        self.assertEqual(first['answer']['to'], 'privacy@broker1.example.com')
        second = fdb.read_reply(self.state, ref, 'We still require your photo ID.')
        self.assertEqual(second['answer']['kind'], 'final_notice')
        self.assertIn('I will file a complaint about this refusal with the California Privacy Protection Agency', second['answer']['body'])
        third = fdb.read_reply(self.state, ref, 'We still require your photo ID.')
        self.assertIsNone(third['answer'], 'the notice is never repeated')
        self.assertEqual(fdb.chase(self.state)['complaints'], [], 'not before the notice period ends')
        sent_at = fdb.now() + 30 * fdb.DAY
        with mock.patch.object(fdb, 'now', return_value=sent_at):
            self.assertEqual(fdb.chase(self.state)['complaints'], [], 'a draft notice never starts the clock')
            fdb.mark_sent(self.state, [ref])
            self.assertEqual(request['notice_due'], sent_at + fdb.NOTICE_DAYS * fdb.DAY)
            self.assertEqual(fdb.chase(self.state)['complaints'], [])
        with mock.patch.object(fdb, 'now', return_value=request['notice_due']):
            complaint = fdb.chase(self.state)['complaints'][0]
        self.assertEqual(complaint['regulator'], 'the California Privacy Protection Agency')
        self.assertIn('https://cppa.ca.gov/webapplications/complaint', complaint['how'])

    def test_a_request_with_no_law_behind_it_never_threatens_a_complaint(self):
        request = self.sent_request('other')
        fdb.read_reply(self.state, request['ref'], 'Your request has been denied.')
        again = fdb.read_reply(self.state, request['ref'], 'Your request has been denied.')
        self.assertIsNone(again['answer'])
        self.assertIn('No law backs this request', again['meaning'])

    def test_a_broker_that_insists_on_its_form_goes_to_the_forms_page_for_the_person_to_fill(self):
        request = self.sent_request()
        result = fdb.read_reply(self.state, request['ref'], 'Please submit your request through our privacy portal.')
        self.assertEqual(result['form'], 'https://broker1.example.com/privacy')
        self.assertIsNone(result['answer'])
        self.assertEqual(self.state['requests'][request['ref']]['state'], 'form')
        page = Path(fdb.write_forms_page(self.state)).read_text(encoding='utf-8')
        self.assertIn('href="https://broker1.example.com/privacy"', page)
        self.assertIn('data-copy="Avery Exampleton"', page)
        self.assertIn('do their CAPTCHA', page)
        self.assertEqual(fdb.mark_sent(self.state, [request['ref']]), [request['ref']])
        self.assertEqual(self.state['requests'][request['ref']]['state'], 'sent')
        # A form address that is not a plain web address is never offered.
        self.assertEqual(fdb.form_url({'rights_url': 'javascript:alert(1)'}), '')
        self.assertEqual(fdb.form_url({'rights_url': 'https://x.example.com/a b'}), '')
        # Brokers often register the address without https:// in front; that is still their page.
        self.assertEqual(fdb.form_url({'rights_url': 'www.example.com'}), 'https://www.example.com')
        self.assertEqual(fdb.form_url({'rights_url': 'example.com/privacy;'}), 'https://example.com/privacy')
        self.assertEqual(fdb.form_url({'rights_url': 'call us', 'website': 'https://example.com'}), 'https://example.com')
        self.assertEqual(fdb.form_url({'rights_url': 'call us on the phone', 'website': ''}), '')

    def test_done_and_no_record_close_the_request_and_quiet_brokers_get_one_reminder(self):
        self.person()
        a, b, c = fdb.prepare(self.state, 3)
        fdb.mark_sent(self.state, [a['ref'], b['ref'], c['ref']])
        fdb.read_reply(self.state, a['ref'], 'Your information has been deleted.')
        fdb.read_reply(self.state, b['ref'], 'We could not find any records matching your details.')
        self.assertEqual((a['state'], b['state']), ('done', 'no_record'))
        self.assertEqual(fdb.chase(self.state)['reminders'], [])
        c['due_at'] = fdb.now() - 1
        reminders = fdb.chase(self.state)['reminders']
        self.assertEqual([r['ref'] for r in reminders], [c['ref']])
        self.assertRegex(reminders[0]['body'], r'That was \d+ days ago and I have no answer')
        self.assertEqual(fdb.chase(self.state)['reminders'], [], 'one reminder, not a campaign')

    def test_the_send_page_needs_no_password_and_escapes_what_brokers_put_in_their_names(self):
        fdb.set_profile(self.state, 'Avery Exampleton', 'avery@example.com', '', '', '', 'uk')
        fdb.add_broker(self.state, 'Bad <script>alert(1)</script> Broker', 'privacy@broker.example.com')
        fdb.prepare(self.state)
        page = Path(fdb.write_send_page(self.state)).read_text(encoding='utf-8')
        self.assertNotIn('<script>alert(1)', page)
        self.assertIn('href="mailto:privacy%40broker.example.com?subject=', page)
        self.assertIn('https://mail.google.com/mail/?view=cm', page)
        self.assertIn('Copy letter', page)
        self.assertIn('background:#fff;color:#000', page, 'readable in a dark-themed browser too')

    def test_free_mailboxes_are_recognised_and_sending_without_a_known_server_explains_itself(self):
        self.assertEqual(fdb.smtp_host({'email': 'someone@gmail.com'}), 'smtp.gmail.com')
        self.assertEqual(fdb.smtp_host({'email': 'someone@unknown.example.org'}), '')
        self.person()
        fdb.prepare(self.state, 1)
        with self.assertRaises(fdb.Oops) as caught:
            fdb.send_all(self.state)
        self.assertIn('example.com', str(caught.exception), 'says which address it has no server for (issue #44)')
        self.assertIn('FDB_SMTP_HOST', str(caught.exception))
        self.assertNotIn('paste it when asked', str(caught.exception), 'never tells someone who just ran "send" to run "send"')

    def test_send_asks_for_the_server_of_a_provider_it_does_not_know(self):
        """Issue #44: "send" printed its help and stopped for any address outside the few providers it knows."""
        fdb.set_profile(self.state, 'Avery Exampleton', 'avery@example.org', '', '', '', 'other')
        fdb.import_registry(self.state, REGISTRY)
        for typed, host in (('mail.example.org', ('mail.example.org', 587)), ('', None)):
            fdb.prepare(self.state, 1)
            seen, server, no_wait = self.mail_server()
            asked, answers = [], iter([typed])
            with server, no_wait, mock.patch.dict(os.environ), contextlib.redirect_stdout(io.StringIO()) as shown, \
                    mock.patch('builtins.input', lambda prompt='': asked.append(prompt) or next(answers)), \
                    mock.patch.object(fdb.getpass, 'getpass', lambda prompt: asked.append(prompt) or 'app-password-for-test'):
                fdb.attempt(lambda: fdb.do_send(self.state))
            self.assertEqual(seen['host'], host)
            self.assertIn('example.org', asked[0], 'the server is asked for first, naming the address it is for')
            if typed:
                self.assertEqual(len(asked), 2, 'then the app password')
                self.assertEqual(seen['login'], ('avery@example.org', 'app-password-for-test'))
                self.assertEqual(len(seen['messages']), 1)
            else:
                self.assertEqual(len(asked), 1, 'no server, so no password is asked for')
                self.assertIn('send page', shown.getvalue())

    def mail_server(self, fail_after=None, refuse=()):
        """A stand-in for the mail provider: records what the tool does with it and sends nothing anywhere."""
        seen = {'messages': [], 'tls': None, 'login': None, 'host': None, 'implicit': False}

        class Server:
            def __init__(self, host, port, local_hostname=None, timeout=None):
                seen['host'], seen['hello'] = (host, port), local_hostname

            def __enter__(self):
                return self

            def __exit__(self, *problem):
                return False

            def starttls(self, context=None):
                seen['tls'] = context

            def login(self, user, password):
                seen['login'] = (user, password)

            def send_message(self, message):
                if fail_after is not None and len(seen['messages']) >= fail_after:
                    raise fdb.smtplib.SMTPServerDisconnected('connection lost')
                if message['To'] in refuse:  # what a server says at RCPT TO for an address it knows does not exist
                    raise fdb.smtplib.SMTPRecipientsRefused({message['To']: (550, b'5.1.1 The email account that you tried to reach does not exist')})
                seen['messages'].append(message)

        class Implicit(Server):  # SMTPS: encrypted from the first byte, so the server offers no STARTTLS
            def __init__(self, host, port, local_hostname=None, timeout=None, context=None):
                super().__init__(host, port, local_hostname, timeout)
                seen['tls'], seen['implicit'] = context, True

            def starttls(self, context=None):
                raise fdb.smtplib.SMTPNotSupportedError('STARTTLS extension not supported by server.')

        return seen, mock.patch.multiple(fdb.smtplib, SMTP=Server, SMTP_SSL=Implicit), mock.patch.object(fdb.time, 'sleep', lambda seconds: None)

    def test_port_465_is_encrypted_from_the_first_byte(self):
        """Self-hosted mail often takes letters only on 465 (implicit TLS, SMTPS); FDB_SMTP_SSL=1 asks for it on any other port."""
        fdb.set_profile(self.state, 'Avery Exampleton', 'avery@example.org', '', '', '', 'other')
        fdb.import_registry(self.state, REGISTRY)
        fdb.prepare(self.state, 2)
        for settings, port in (({'FDB_SMTP_PORT': '465'}, 465), ({'FDB_SMTP_PORT': '2465', 'FDB_SMTP_SSL': '1'}, 2465)):
            seen, server, no_wait = self.mail_server()
            with server, no_wait, mock.patch.dict(os.environ, {'FDB_SMTP_HOST': 'mail.example.org', **settings}):
                fdb.send_all(self.state, 1, 'app-password-for-test')
            self.assertEqual(seen['host'], ('mail.example.org', port))
            self.assertTrue(seen['implicit'])
            self.assertEqual(seen['tls'].verify_mode, ssl.CERT_REQUIRED, 'the server is checked before the password is given')
            self.assertTrue(seen['tls'].check_hostname)
            self.assertEqual(seen['login'], ('avery@example.org', 'app-password-for-test'))
            self.assertEqual(len(seen['messages']), 1)

    def test_sending_goes_through_an_encrypted_checked_connection_and_records_each_letter(self):
        fdb.set_profile(self.state, 'Avery Exampleton', 'avery@gmail.com', 'Sampleville', 'CA', 'USA', 'california')
        fdb.import_registry(self.state, REGISTRY)
        fdb.prepare(self.state, 3)
        seen, server, no_wait = self.mail_server()
        with server, no_wait:
            done = fdb.send_all(self.state, 20, 'app-password-for-test')
        self.assertEqual(seen['host'], ('smtp.gmail.com', 587))
        self.assertEqual(seen['hello'], 'localhost', 'the name of the computer is never given to the mail server')
        self.assertIsInstance(seen['tls'], ssl.SSLContext)
        self.assertEqual(seen['tls'].verify_mode, ssl.CERT_REQUIRED, 'the server is checked before the password is given')
        self.assertTrue(seen['tls'].check_hostname)
        self.assertEqual(seen['login'], ('avery@gmail.com', 'app-password-for-test'))
        self.assertEqual(len(seen['messages']), 3)
        first = seen['messages'][0]
        self.assertEqual(first['From'], 'avery@gmail.com')
        self.assertEqual(first['To'], 'privacy@broker1.example.com')
        self.assertTrue(first['Date'] and first['Message-ID'].endswith('@gmail.com>'), 'mail with no Date or Message-ID is spam')
        self.assertIn('1798.105', first.get_content())
        self.assertEqual(len(done), 3)
        self.assertEqual({r['state'] for r in self.state['requests'].values()}, {'sent'})
        stored = fdb.request_history(fdb.load(), done[0])['evidence'][0]
        self.assertEqual((stored['event'], stored['source'], stored['to'], stored['message_id']),
                         ('sent', 'smtp', str(first['To']), str(first['Message-ID'])))
        self.assertNotIn('app-password-for-test', Path(self.folder.name, 'state.json').read_text(encoding='utf-8'), 'the password is never saved')
        with server, no_wait:
            self.assertEqual(fdb.send_all(self.state), [], 'nothing is sent twice')

    def test_bridge_transports_use_configured_tls_before_authenticating(self):
        self.person('eu')
        fdb.prepare(self.state, 1)
        cafile = str(Path(self.folder.name) / 'cert.pem')
        settings = {'FDB_SMTP_HOST': '127.0.0.1', 'FDB_SMTP_PORT': '1025', 'FDB_SMTP_CA_FILE': cafile,
                    'FDB_IMAP_HOST': '127.0.0.1', 'FDB_IMAP_PORT': '1143', 'FDB_IMAP_TLS': 'starttls',
                    'FDB_IMAP_CA_FILE': cafile}
        context = ssl.create_default_context()
        imap_error = fdb.imaplib.IMAP4.error
        seen, server, no_wait = self.mail_server()
        with server, no_wait, mock.patch.dict(os.environ, settings), \
                mock.patch.object(fdb.ssl, 'create_default_context', return_value=context) as tls, \
                mock.patch.object(fdb.imaplib, 'IMAP4') as imap_plain, \
                mock.patch.object(fdb.imaplib, 'IMAP4_SSL') as imap_ssl:
            imap_plain.error = imap_error
            fdb.send_all(self.state, 1, 'app-password-for-test')
            self.assertEqual(seen['host'], ('127.0.0.1', 1025))
            self.assertIs(seen['tls'], context)
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(context.check_hostname)
            box = imap_plain.return_value.__enter__.return_value
            box.search.return_value = ('OK', [b''])
            self.assertEqual(fdb.inbox(self.state, 'app-password-for-test'), [])
            imap_plain.assert_called_once_with('127.0.0.1', 1143)
            self.assertEqual(box.method_calls[:3], [mock.call.starttls(ssl_context=context),
                                                     mock.call.login('avery@example.com', 'app-password-for-test'),
                                                     mock.call.select('INBOX', readonly=True)])

            box.reset_mock()
            box.starttls.side_effect = ssl.SSLCertVerificationError('certificate mismatch')
            with self.assertRaises(ssl.SSLCertVerificationError):
                fdb.inbox(self.state, 'app-password-for-test')
            box.login.assert_not_called()
            imap_ssl.assert_not_called()

            os.environ['FDB_IMAP_TLS'] = 'ssl'
            secure = imap_ssl.return_value.__enter__.return_value
            secure.search.return_value = ('OK', [b''])
            self.assertEqual(fdb.inbox(self.state, 'app-password-for-test'), [])
            imap_ssl.assert_called_once_with('127.0.0.1', 1143, ssl_context=context)
            secure.starttls.assert_not_called()
            self.assertEqual(tls.call_args_list, [mock.call(cafile=cafile)] * 4)

    def test_a_connection_lost_half_way_never_causes_a_second_copy(self):
        fdb.set_profile(self.state, 'Avery Exampleton', 'avery@gmail.com', '', '', '', 'other')
        fdb.import_registry(self.state, REGISTRY)
        fdb.prepare(self.state, 5)
        seen, server, no_wait = self.mail_server(fail_after=2)
        with server, no_wait, self.assertRaises(fdb.Oops) as caught:
            fdb.send_all(self.state, 20, 'x')
        self.assertIn('2 sent and recorded', str(caught.exception))
        states = sorted(r['state'] for r in fdb.load()['requests'].values())
        self.assertEqual(states, ['draft'] * 3 + ['sent'] * 2, 'the two that went are saved as sent')
        again, server, no_wait = self.mail_server()
        with server, no_wait:
            fdb.send_all(self.state, 20, 'x')
        self.assertEqual(len(again['messages']), 3, 'only the three that never went are sent')
        self.assertEqual({m['To'] for m in again['messages']} & {m['To'] for m in seen['messages']}, set())

    def test_an_address_the_mail_server_refuses_is_a_bounce_and_the_rest_still_go(self):
        fdb.set_profile(self.state, 'Avery Exampleton', 'avery@gmail.com', '', '', '', 'other')
        fdb.import_registry(self.state, REGISTRY)
        made = fdb.prepare(self.state, 4)
        dead = self.state['brokers'][made[1]['broker']]['email']
        seen, server, no_wait = self.mail_server(refuse=[dead])
        with server, no_wait:
            done = fdb.send_all(self.state, 20, 'x')
        self.assertEqual(len(seen['messages']), 3, 'one refused address never holds up the others')
        self.assertIn(made[1]['ref'] + ' (bounced: ' + dead + ' does not exist)', done)
        self.assertIn(self.state['requests'][made[1]['ref']]['state'], ('form', 'bounced'), 'handled like a bounce reply')
        with server, no_wait:
            self.assertEqual(fdb.send_all(self.state, 20, 'x'), [], 'and never tried again')

    def test_answers_reminders_and_notices_wait_on_the_send_page_and_go_out_with_send(self):
        request = self.sent_request('california')
        ref = request['ref']
        fdb.read_reply(self.state, ref, 'Please send a copy of your passport.')
        self.assertEqual([m['label'] for m in self.state['mail']], ['answer-wants_id'])
        page = Path(fdb.write_send_page(self.state)).read_text(encoding='utf-8')
        self.assertIn('answer wants id', page)
        self.assertIn('I do not agree to send one', page)
        fdb.set_profile(self.state, 'Avery Exampleton', 'avery@gmail.com', 'Sampleville', 'CA', 'USA', 'california')
        seen, server, no_wait = self.mail_server()
        with server, no_wait:
            done = fdb.send_all(self.state, 20, 'x')
        self.assertEqual(done, [ref + ' (answer-wants_id)'])
        self.assertEqual(self.state['mail'], [])
        self.assertTrue(seen['messages'][0]['Subject'].startswith('Re: '))
        # Marking a request as sent by hand clears its follow-ups too.
        fdb.read_reply(self.state, ref, 'We still need your passport.')
        self.assertEqual([m['label'] for m in self.state['mail']], ['final-notice'])
        fdb.mark_sent(self.state, [ref])
        self.assertEqual(self.state['mail'], [])

    def test_a_reply_finds_its_own_request_and_an_empty_paste_is_refused(self):
        request = self.sent_request()
        other = fdb.prepare(self.state, 1)[0]
        fdb.mark_sent(self.state, [other['ref']])
        text = 'Subject: RE: ' + request['subject'].upper() + '\n\nYour information has been deleted.'
        result = fdb.read_reply(self.state, '', text)
        self.assertEqual((result['ref'], result['kind']), (request['ref'], 'done'))
        self.assertEqual(other['state'], 'sent', 'the other request is untouched')
        with self.assertRaises(fdb.Oops) as caught:
            fdb.read_reply(self.state, '', 'Your information has been deleted.')
        self.assertIn('which request', str(caught.exception))
        with self.assertRaises(fdb.Oops):
            fdb.read_reply(self.state, other['ref'], '   \n')
        reply = Path(self.folder.name, 'reply.txt')
        reply.write_text('About ' + other['ref'] + ': we found no records matching your details.', encoding='utf-8')
        fdb.save(self.state)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fdb.main(['reply', str(reply)]), 0, 'a file alone is enough')
        self.assertEqual(fdb.load()['requests'][other['ref']]['state'], 'no_record')

    def test_our_own_letters_quoted_back_are_not_read_as_the_broker_speaking(self):
        for place in fdb.PLACES:  # every law's letter, each broker a new request
            request = self.sent_request(place)
            profile, broker = self.state['profile'], self.state['brokers'][request['broker']]
            law = request['law']
            ours = {'request': request['body'], 'reminder': fdb.reminder_letter(profile, broker, law, request)[1], 'id refusal': fdb.ID_WALL}
            ours.update(('answer to ' + kind, fdb.answer_letter(profile, broker, law, request, kind)[1]) for kind in fdb.ANSWERS)
            if fdb.REGULATOR[law][0]:
                ours['final notice'] = fdb.final_notice(profile, broker, law, request)[1]
            for name, letter in ours.items():
                quotes = {
                    'marked': 'On Mon, 30 Nov 2026 at 09:00, ' + profile['name'] + ' <' + profile['email'] + '> wrote:\n'
                              + '\n'.join('> ' + line for paragraph in letter.split('\n') for line in textwrap.wrap(paragraph, 60) or ['']),
                    'flattened': 'On Mon, 30 Nov 9:00 AM , ' + profile['name'] + ' <' + profile['email'] + '> wrote: ' + ' '.join(letter.split()),
                }
                for style, quote in quotes.items():
                    for theirs, kind in [('Thank you for your request. We are still working on it.', 'received'),
                                         ('Your information has been deleted from our systems.', 'done'),
                                         ('To proceed, please send a copy of your passport.', 'wants_id')]:
                        reply = theirs + '\n\n' + quote
                        self.assertEqual(fdb.classify(fdb.without_our_words(reply, fdb.our_letters(self.state, request))), kind, place + ', ' + name + ' quoted ' + style + ': ' + theirs)
                    self.assertEqual(fdb.classify(fdb.without_our_words(quote, fdb.our_letters(self.state, request))), 'unclear', 'our letter alone says nothing about the broker')
                    below = quote + '\n\nWe were unable to locate any records matching the information provided.'
                    self.assertEqual(fdb.classify(fdb.without_our_words(below, fdb.our_letters(self.state, request))), 'no_record', 'an answer under the quote is read too')
        # A real ticket closure that quoted the whole letter after "wrote:" was read as a refusal, because the letter
        # asks for "the specific reason any part of this request is declined". The reference in the quote still finds it.
        request = self.sent_request('us_other')
        closing = ('Dear Requestor, Thank you for submitting a deletion request. We have submitted your information into the '
                   'platform our organization uses to process data deletion requests. Once the deletion request is complete, you '
                   'will receive an automated notification. We are closing this ticket at this time but if you have any additional '
                   'questions or concerns, please do not hesitate to contact us. Kind regards, Privacy Team\n'
                   'On Thu, 26 Nov 3:41 PM , Avery <avery@example.com> wrote: ' + ' '.join(request['body'].split()))
        self.assertEqual(fdb.classify(closing), 'refused', 'read whole, the quote is what decides')
        result = fdb.read_reply(self.state, '', 'Subject: Re: Request Updated - ' + request['subject'] + '\n\n' + closing)
        self.assertEqual((result['ref'], result['kind'], result['answer']), (request['ref'], 'received', None))
        self.assertEqual(request['state'], 'acknowledged')

    def test_a_long_letter_never_rides_in_a_link_that_mail_programs_cut_short(self):
        profile = {'name': 'Alexandria Montgomery-Fitzgerald', 'email': 'alexandria.montgomery@example.com', 'city': 'Sault Ste. Marie', 'region': 'Ontario', 'country': 'Canada'}
        broker = {'name': 'Example Data Broker Holdings International LLC', 'email': 'privacy@broker.example.com'}
        for law in fdb.LAW_TEXT:
            subject, body = fdb.first_letter(profile, broker, law, 'req-1a2b3c4d')
            link, paste = fdb.mail_link(broker['email'], subject, body)
            self.assertLessEqual(len(link), fdb.MAILTO_LIMIT, law)
            self.assertEqual(paste, 'body=' not in link, law)
            self.assertIn(urllib.parse.quote(subject), link, law)
        link, paste = fdb.mail_link('p@b.example.com', 'Short', 'Short letter.')
        self.assertEqual((paste, 'body=Short%20letter.' in link), (False, True))
        self.person('canada_other')
        fdb.prepare(self.state, 1)
        self.assertIn('too long for some mail apps', Path(fdb.write_send_page(self.state)).read_text(encoding='utf-8'))

    def test_a_broker_that_never_answers_a_reminder_can_be_reported_too(self):
        request = self.sent_request('canada_other')
        request['due_at'] = fdb.now() - 1
        self.assertEqual(len(fdb.chase(self.state)['reminders']), 1)
        self.assertEqual([m['label'] for m in self.state['mail']], ['reminder'])
        self.assertEqual(fdb.chase(self.state)['complaints'], [], 'not straight after the reminder')
        sent_at = fdb.now() + 30 * fdb.DAY
        with mock.patch.object(fdb, 'now', return_value=sent_at):
            self.assertEqual(fdb.chase(self.state), {'reminders': [], 'complaints': []})
            fdb.mark_sent(self.state, [request['ref']])
            self.assertEqual(request['reminded'], sent_at)
            self.assertEqual(fdb.chase(self.state)['complaints'], [])
        with mock.patch.object(fdb, 'now', return_value=sent_at + fdb.SILENCE_DAYS * fdb.DAY):
            complaint = fdb.chase(self.state)['complaints'][0]
        self.assertEqual(complaint['why'], 'never answered, even after a reminder')
        self.assertEqual(complaint['regulator'], 'the Office of the Privacy Commissioner of Canada')
        # With no law behind the request there is nobody to report to.
        state = {'profile': None, 'brokers': {}, 'requests': {}}
        fdb.set_profile(state, 'Avery Exampleton', 'avery@example.com', '', '', '', 'other')
        fdb.add_broker(state, 'Example Broker', 'privacy@broker.example.com')
        quiet = fdb.prepare(state)[0]
        fdb.mark_sent(state, [quiet['ref']])
        quiet.update(due_at=fdb.now() - 40 * fdb.DAY, reminded=fdb.now() - 30 * fdb.DAY)
        self.assertEqual(fdb.chase(state)['complaints'], [])

    def test_a_closed_request_loses_its_pending_mail_without_recording_a_send(self):
        request = self.sent_request('california')
        ref = request['ref']
        request['due_at'] = fdb.now() - 1
        fdb.chase(self.state)
        old_queue = list(self.state['mail'])
        self.assertEqual([item['label'] for item in old_queue], ['reminder'])
        fdb.read_reply(self.state, ref, 'Your personal data has been deleted.')
        self.assertEqual(request['state'], 'done')
        self.assertEqual(self.state['mail'], [])
        self.assertNotIn('reminded', request)

        # Older state files could retain a reminder after closing the request.
        self.state['mail'] = old_queue
        fdb.save(self.state)
        restored = fdb.load()
        self.assertEqual(restored['mail'], [])
        self.assertEqual(fdb.unsent(restored), [])
        self.assertEqual(fdb.record_sent(restored, ['all']), [])

    def test_a_broker_that_wrote_back_is_never_told_it_did_not_answer(self):
        request = self.sent_request('california')
        fdb.read_reply(self.state, request['ref'], 'To process your request, please provide a copy of a government-issued photo ID.')
        request['due_at'] = fdb.now() - 1
        reminder = fdb.chase(self.state)['reminders'][0]
        self.assertNotIn('no answer', reminder['body'], 'they did answer: a broker could wave the reminder away on that')
        self.assertIn('you have not confirmed that it was carried out', reminder['body'])
        fdb.mark_sent(self.state, [request['ref']])
        with mock.patch.object(fdb, 'now', return_value=request['reminded'] + fdb.SILENCE_DAYS * fdb.DAY):
            self.assertEqual(fdb.chase(self.state)['complaints'][0]['why'], 'did not carry it out, even after a reminder')

    def test_without_a_connection_the_list_shipped_with_the_tool_is_used(self):
        if not fdb.BUNDLED_LIST.exists():
            self.skipTest('no bundled list yet')
        with mock.patch.object(fdb.urllib.request, 'urlopen', side_effect=OSError('offline')):
            counts = fdb.load_brokers(self.state)
        self.assertEqual(counts['from'], 'the list shipped with this tool')
        self.assertGreater(len(self.state['brokers']), 100)

    def test_a_company_merged_or_left_out_later_leaves_a_copy_of_the_list_made_before(self):
        self.person('california')
        self.state['brokers'] = {key: {'name': name, 'email': 'privacy@' + key + '.example.com', 'website': ''}
                                 for key, name in (('ca-1', 'Alpha Data'), ('tx-2', 'Alpha Data Marketing'), ('tx-3', 'Beta Data Corp'), ('or-data-4', 'Gamma Tax Office'))}
        written = {r['broker']: r for r in fdb.prepare(self.state, 10)}
        fdb.mark_sent(self.state, [written['tx-3']['ref']])  # written to before the list learned Beta is Alpha's copy
        later = {'ca-1': {'name': 'Alpha Data', 'email': 'privacy@ca-1.example.com', 'website': ''},
                 'tx-2': {'name': 'Alpha Data Marketing', 'email': 'privacy@ca-1.example.com', 'website': '', 'same_as': 'ca-1'},
                 'tx-3': {'name': 'Beta Data Corp', 'email': 'privacy@tx-3.example.com', 'website': '', 'same_as': 'ca-5'},
                 'ca-5': {'name': 'Beta Data', 'email': 'privacy@ca-5.example.com', 'website': ''},
                 'or-data-4': {'name': 'Gamma Tax Office', 'email': 'privacy@or-data-4.example.com', 'website': ''}}
        with mock.patch.object(fdb, 'gather', return_value=({'brokers': later, 'sources': {}}, [])), \
                mock.patch.object(fdb, 'corrections', return_value={'left_out': {'or-data-4': {'why': 'a tax office'}}}):
            counts = fdb.load_brokers(self.state)
        self.assertEqual(counts['dropped'], 2)
        self.assertNotIn('tx-2', self.state['brokers'], 'the second copy of Alpha is gone, and so is its unsent letter')
        self.assertNotIn('or-data-4', self.state['brokers'])
        self.assertEqual({r['broker'] for r in self.state['requests'].values()}, {'ca-1', 'tx-3'})
        self.assertEqual(self.state['brokers']['tx-3']['same_as'], 'ca-5', 'a letter that went out keeps its broker, for the replies')
        self.assertEqual(fdb.prepare(self.state, 10), [], 'Beta was asked through its other copy; nobody gets a second letter')

    def test_an_ai_cannot_send_without_the_persons_app_password(self):
        self.person()
        fdb.prepare(self.state, 1)
        fdb.save(self.state)
        result = fdb.mcp_reply({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'fdb_send', 'arguments': {}}})['result']
        self.assertTrue(result['isError'])
        self.assertIn('only the person can create', result['content'][0]['text'])
        self.assertEqual({r['state'] for r in fdb.load()['requests'].values()}, {'draft'})

    def test_a_link_to_click_is_explained_and_never_followed_or_answered(self):
        request = self.sent_request()
        result = fdb.read_reply(self.state, request['ref'], 'Please click the link below to verify your email address.')
        self.assertEqual(result['kind'], 'click_link')
        self.assertIsNone(result['answer'])
        self.assertIn('never clicks links', result['meaning'])
        self.assertEqual(self.state['requests'][request['ref']]['state'], 'sent', 'the request stays open')

    def test_setup_asks_again_when_someone_says_they_live_everywhere(self):
        answers = iter(['Avery Exampleton', 'avery@example.com', '', '', '', '', 'everywhere', 'the moon', '4'])
        shown = io.StringIO()
        with mock.patch('builtins.input', lambda prompt='': next(answers)), contextlib.redirect_stdout(shown):
            fdb.do_setup(self.state)
        self.assertEqual(self.state['profile']['place'], 'canada_other')
        self.assertEqual(self.state['profile']['name'], 'Avery Exampleton', 'nothing they typed was thrown away')
        self.assertIn('Pick one number from the list', shown.getvalue())
        # A bad name keeps the other answers and asks again.
        answers = iter(['Avery', 'avery@example.com', '', '', '', '', str(list(fdb.PLACES).index('other') + 1), 'Avery Exampleton', '', '', '', '', '', ''])
        with mock.patch('builtins.input', lambda prompt='': next(answers)), contextlib.redirect_stdout(io.StringIO()):
            fdb.do_setup(self.state)
        self.assertEqual((self.state['profile']['name'], self.state['profile']['place']), ('Avery Exampleton', 'other'))

    def test_nothing_ends_in_a_stack_trace(self):
        def run(argv, typed=()):
            answers, shown = iter(typed), io.StringIO()

            def typing(prompt=''):
                try:
                    return next(answers)
                except StopIteration:
                    raise EOFError
            with mock.patch('builtins.input', typing), contextlib.redirect_stdout(shown):
                code = fdb.main(argv)
            return code, shown.getvalue()

        self.assertEqual(run([], ['9', 'x'])[0], None, 'the menu ends quietly when input ends')
        code, shown = run(['setup'], ['Avery Exampleton'])
        self.assertEqual(code, 130)
        self.assertIn('Stopped. Nothing was lost.', shown)
        self.assertEqual(run(['letters'])[0], 1, 'a command before setup explains itself')
        self.assertIn('app password, not your normal one', fdb.explain(fdb.smtplib.SMTPAuthenticationError(535, b'no')))

    def test_a_console_that_cannot_print_a_broker_name_does_not_crash(self):
        fdb.set_profile(self.state, 'Avery Exampleton', 'avery@example.com', '', '', '', 'other')
        fdb.add_broker(self.state, 'Caf\u00e9 Data \u2019Broker\u2019', 'privacy@broker.example.com')
        fdb.save(self.state)
        plain = io.TextIOWrapper(io.BytesIO(), encoding='ascii')
        with mock.patch.object(fdb.sys, 'stdout', plain):
            self.assertEqual(fdb.main(['letters']), 0)

    def test_state_survives_a_restart_and_is_one_plain_file(self):
        self.sent_request()
        fdb.save(self.state)
        again = fdb.load()
        self.assertEqual(again, self.state)
        self.assertEqual(fdb.status(again)['by_state'], {'sent, waiting': 1})
        self.assertEqual([p.name for p in Path(self.folder.name).iterdir() if p.is_file()], ['state.json'])

    def test_an_ai_can_run_the_whole_thing_over_mcp(self):
        def rpc(method, params=None, ident=1):
            return fdb.mcp_reply({'jsonrpc': '2.0', 'id': ident, 'method': method, **({'params': params} if params else {})})

        def call(tool, **args):
            result = rpc('tools/call', {'name': tool, 'arguments': args})['result']
            return result['isError'], result['content'][0]['text']

        hello = rpc('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'test', 'version': '0'}})['result']
        self.assertEqual(hello['protocolVersion'], '2025-06-18')
        self.assertEqual(hello['serverInfo']['name'], 'fuck_data_brokers')
        self.assertIsNone(fdb.mcp_reply({'jsonrpc': '2.0', 'method': 'notifications/initialized'}))
        tools = rpc('tools/list')['result']['tools']
        self.assertEqual([t['name'] for t in tools], [t[0] for t in fdb.TOOLS])
        for tool in tools:
            self.assertEqual(tool['inputSchema']['type'], 'object')
        self.assertEqual(rpc('nope')['error']['code'], -32601)
        failed, text = call('fdb_write_letters')
        self.assertTrue(failed)
        self.assertIn('setup', text)
        failed, _ = call('fdb_setup', name='Avery Exampleton', email='avery@example.com', place='canada_other')
        self.assertFalse(failed)
        failed, _ = call('fdb_add_broker', name='Example Broker', email='privacy@broker.example.com')
        self.assertFalse(failed)
        failed, text = call('fdb_write_letters')
        letters = json.loads(text)
        self.assertEqual(letters['written'], 1)
        self.assertTrue(Path(letters['send_page']).exists())
        ref = letters['letters'][0]['ref']
        self.assertEqual(json.loads(call('fdb_mark_sent', refs='all')[1])['marked_sent'], [ref])
        failed, text = call('fdb_read_reply', ref=ref, text='We are unable to process your request.')
        self.assertFalse(failed)
        self.assertEqual(json.loads(text)['kind'], 'refused')
        self.assertEqual(json.loads(call('fdb_status')[1])['requests'], 1)
        self.assertTrue(call('fdb_read_reply', ref='req-nope', text='x')[0])

    def test_an_ai_can_read_the_mailbox_over_mcp_only_with_the_persons_app_password(self):
        def call(tool, **args):
            result = fdb.mcp_reply({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': tool, 'arguments': args}})['result']
            return result['isError'], result['content'][0]['text']

        self.assertIn('fdb_check_inbox', [tool[0] for tool in fdb.TOOLS])
        request = self.sent_request('california')
        fdb.save(self.state)
        looked = []

        def fake_inbox(state, password=None, connect=None):
            looked.append(password)
            state['read'] = ['<one@example.com>']
            return [{'ref': request['ref'], 'broker': 'Example Broker 1', 'kind': 'wants_id', 'meaning': 'They want ID.', 'answer': {'subject': 'Re: x', 'body': 'No.'}},
                    {'ref': request['ref'], 'broker': 'Example Broker 1', 'kind': 'stranger', 'meaning': 'Someone else wrote.', 'answer': None}]

        with mock.patch.object(fdb, 'inbox', fake_inbox):
            failed, text = call('fdb_check_inbox')
            self.assertTrue(failed, 'without the person\'s app password the mailbox is not touched')
            self.assertIn('FDB_SMTP_PASS', text)
            self.assertEqual(looked, [])
            os.environ['FDB_SMTP_PASS'] = 'app-password-for-test'
            self.addCleanup(os.environ.pop, 'FDB_SMTP_PASS', None)
            failed, text = call('fdb_check_inbox')
        self.assertFalse(failed)
        result = json.loads(text)
        self.assertEqual(looked, [None], 'the password comes from the environment, never from the AI')
        self.assertEqual(result['new_replies'], 2)
        self.assertEqual([item['kind'] for item in result['replies']], ['wants_id', 'stranger'])
        self.assertTrue(Path(result['send_page']).exists(), 'an answer was written, so the send page is offered')
        self.assertIn('not sent', result['next'])
        self.assertEqual(fdb.load()['read'], ['<one@example.com>'], 'what was read is remembered, so nothing is read twice')
        self.assertNotIn('app-password-for-test', json.dumps(fdb.load()))
        with mock.patch.object(fdb, 'routine', lambda state, limit=20, send=False, read=False: {'read': read, 'send': send}):
            self.assertEqual(json.loads(call('fdb_routine', read_inbox='yes')[1]), {'read': True, 'send': False}, 'the routine reads when asked and still never sends')
            self.assertEqual(json.loads(call('fdb_routine')[1]), {'read': False, 'send': False})

    def test_the_bundled_list_if_present_is_real_and_credited(self):
        if not fdb.BUNDLED_LIST.exists():
            self.skipTest('no bundled list yet')
        bundled = json.loads(fdb.BUNDLED_LIST.read_text(encoding='utf-8'))
        self.assertEqual(sorted(bundled['sources']), sorted(source['key'] for source in fdb.SOURCES))
        for source in fdb.SOURCES:
            self.assertIn(source['name'], bundled['credit'])
            self.assertEqual(bundled['sources'][source['key']]['url'], source['url'])
            if not source['url']:
                self.assertRegex(bundled['sources'][source['key']]['captured'], r'^\d{4}-\d\d-\d\d$', 'a hand-refreshed registry says when it was taken')
        self.assertGreater(len(fdb.usable(bundled['brokers'])), 100)
        for key, broker in bundled['brokers'].items():
            self.assertRegex(key, r'^(ca-\d+|or-[a-z]+-\d+|tx-\d+|more-[a-z0-9-]+|app-[a-z0-9-]+)$')
            self.assertEqual(sorted(k for k in broker if k not in ('same_as', 'delete_url', 'export_url', 'only')), ['email', 'name', 'rights_url', 'source', 'website'])
            if 'same_as' in broker:
                self.assertIn(broker['same_as'], bundled['brokers'])
                self.assertNotIn('same_as', bundled['brokers'][broker['same_as']], 'a duplicate points at a real entry, never at another duplicate')

    def test_only_a_registry_whose_website_allows_it_is_fetched_by_the_program(self):
        allowed = [source['key'] for source in fdb.SOURCES if source['url']]
        self.assertEqual(allowed, ['ca'], 'Oregon forbids automated fetching and Texas has no file to fetch; a person downloads those')
        calls = []

        def fetcher(url, known=None):
            calls.append(url)
            return REGISTRY, {}

        with mock.patch.object(fdb, 'MORE_LIST', Path(self.folder.name, 'more.json')):
            fdb.gather(None, fetcher)
        self.assertEqual(calls, [fdb.REGISTRY_URL])

    def gathered(self, texts, old=None, least=1):
        """Build the list from test text: California through the downloader, the others from files as a person would supply them."""
        calls, files = [], {}
        for key, text in texts.items():
            if key != 'ca' and isinstance(text, str):
                file = Path(self.folder.name, key + '.csv')
                file.write_text(text, encoding='utf-8')
                files[key] = str(file)

        def fetcher(url, known=None):
            calls.append((url, known))
            text = texts.get('ca')
            if isinstance(text, Exception):
                raise text
            if text is None:
                return None, known
            return text, {'etag': '"v-ca"', 'last_modified': ''}

        with mock.patch.object(fdb, 'SOURCES', [dict(source, least=least) for source in fdb.SOURCES]), mock.patch.object(fdb, 'MORE_LIST', Path(self.folder.name, 'more.json')):
            data, problems = fdb.gather(old, fetcher, files=files)
        self.calls = calls
        return data, problems

    def test_oregon_and_texas_are_read_and_a_company_listed_twice_is_written_to_once(self):
        found = fdb.read_oregon(OREGON)
        self.assertEqual(sorted(found), ['or-data-00009', 'or-data-00010', 'or-data-00011'])
        self.assertEqual(found['or-data-00009'], {'name': 'Example Broker 7 LLC', 'email': 'optout@broker7.example.com', 'website': 'broker7.example.com',
                                                  'rights_url': 'https://broker7.example.com/dont_sell', 'source': 'oregon registry'})
        self.assertEqual(found['or-data-00011']['email'], '', 'a broker with no email is kept; its form page is its route')
        texas = fdb.read_texas(TEXAS)
        self.assertEqual(sorted(texas), ['tx-20240001', 'tx-20240002'])
        self.assertEqual(texas['tx-20240002'], {'name': 'Texas Only Broker LLC', 'email': 'privacy@texasonly.example.com', 'website': 'www.texasonly.example.com',
                                                'rights_url': 'https://texasonly.example.com/optout', 'source': 'texas registry'})
        for reader in (fdb.read_oregon, fdb.read_texas):
            with self.assertRaises(fdb.Oops):
                reader('Wrong,Columns\n1,2\n')
        self.assertEqual(fdb.name_key('Example Broker 7, Inc. d/b/a Seven'), fdb.name_key('EXAMPLE BROKER 7 LLC'))
        self.assertNotEqual(fdb.name_key('Example Broker 7'), fdb.name_key('Example Broker 70'))
        data, problems = self.gathered({'ca': REGISTRY, 'or': OREGON, 'tx': TEXAS})
        self.assertEqual(problems, [])
        self.assertEqual(data['brokers']['or-data-00009']['same_as'], 'ca-7', 'California listed it first')
        self.assertEqual(data['brokers']['tx-20240001']['same_as'], 'or-data-00010', 'Oregon listed it before Texas')
        self.assertNotIn('same_as', data['brokers']['ca-7'])
        self.assertEqual(len(fdb.usable(data['brokers'])), 33, '30 from California, 2 only Oregon has, 1 only Texas has')
        # An address known to be dead gives way to the one another registry lists for the same company, or to none.
        twice = {'ca-1': {'name': 'Twice Listed LLC', 'email': 'gone@dead.example.com', 'website': 'https://twice.example.com'},
                 'or-1': {'name': 'Twice Listed', 'email': 'privacy@twice.example.com', 'website': 'https://twice.example.com', 'same_as': 'ca-1'},
                 'ca-2': {'name': 'Once Listed LLC', 'email': 'Gone@Other.example.com', 'website': 'https://once.example.com'}}
        self.assertEqual([b['email'] for b in fdb.usable(twice).values()], ['gone@dead.example.com', 'Gone@Other.example.com'], 'nothing changes while no address is marked dead')
        fdb.MORE_LIST = Path(self.folder.name, 'dead.json')
        fdb.MORE_LIST.write_text(json.dumps({'dead': {'gone@dead.example.com': 'no mail records', 'gone@other.example.com': 'no mail records'}}), encoding='utf-8')
        self.assertEqual({k: b['email'] for k, b in fdb.usable(twice).items()}, {'ca-1': 'privacy@twice.example.com', 'ca-2': ''})
        # A registrant that has closed, or that its own pages show is no broker, is written to by nobody.
        fdb.MORE_LIST.write_text(json.dumps({'left_out': {'ca-2': {'name': 'Once Listed LLC', 'checked': '2026-11-29', 'why': 'closed'}}}), encoding='utf-8')
        self.assertEqual(list(fdb.usable(twice)), ['ca-1'])
        shipped = json.loads(self.more.read_text(encoding='utf-8'))
        self.assertTrue(shipped['left_out'] and all(entry.get('name') and entry.get('checked') and len(entry.get('why', '')) > 20 for entry in shipped['left_out'].values()), 'every registrant left out says when it was read and why')
        self.assertRegex(data['sources']['or']['captured'], r'^\d{4}-\d\d-\d\d$')

    def test_everything_waiting_goes_to_the_address_the_list_has_when_it_goes(self):
        """Issue 35: 5x5's registered address stopped taking mail. Once it is marked dead, nothing more goes there."""
        fdb.set_profile(self.state, 'Avery Exampleton', 'avery@example.org', '', '', '', 'other')
        two = {'ca-1': {'name': 'One Listed LLC', 'email': 'gone@one.example.com'}, 'or-1': {'name': 'One', 'email': 'privacy@one.example.com', 'same_as': 'ca-1'},
               'ca-2': {'name': 'Two Listed LLC', 'email': 'gone@two.example.com'}, 'or-2': {'name': 'Two', 'email': 'privacy@two.example.com', 'same_as': 'ca-2'}}
        fdb.take(self.state, fdb.usable(two))
        first = fdb.prepare(self.state, 2)[0]
        fdb.mark_sent(self.state, [first['ref']])
        first['due_at'] = 1
        fdb.chase(self.state)  # a reminder waits, written while the old address was the only one known
        fdb.MORE_LIST = Path(self.folder.name, 'dead.json')
        fdb.MORE_LIST.write_text(json.dumps({'dead': {'gone@one.example.com': 'no mail records', 'gone@two.example.com': 'no mail records'}}), encoding='utf-8')
        fdb.take(self.state, fdb.usable(two))
        self.assertEqual(sorted((i['label'], i['to']) for i in fdb.unsent(self.state)), [('reminder', 'privacy@one.example.com'), ('request', 'privacy@two.example.com')])

    def test_a_letter_waiting_for_a_company_now_reached_only_by_its_page_becomes_its_form_sheet(self):
        """Connatix answered that it holds cookie IDs only and cannot match a named person; its page is the way in."""
        fdb.set_profile(self.state, 'Avery Exampleton', 'avery@example.org', '', '', '', 'other')
        listed = {'ca-1': {'name': 'Cookie Only LLC', 'email': 'privacy@cookie.example.com', 'website': 'www.other.example.com', 'rights_url': 'www.other.example.com;'},
                  'ca-2': {'name': 'Ordinary Broker LLC', 'email': 'privacy@ordinary.example.com', 'website': '', 'rights_url': ''}}
        fdb.take(self.state, fdb.usable(listed))
        letters = {self.state['requests'][r['ref']]['broker']: r['ref'] for r in fdb.prepare(self.state, 2)}
        fdb.MORE_LIST = Path(self.folder.name, 'more.json')
        fdb.MORE_LIST.write_text(json.dumps({'dead': {'privacy@cookie.example.com': 'answers that it cannot match a request naming a person'},
                                             'found': {'ca-1': {'rights_url': 'portal.cookie.example.com/data-rights-request', 'why': 'the page it names'}}}), encoding='utf-8')
        fdb.take(self.state, fdb.usable(listed))
        moved = self.state['requests'][letters['ca-1']]
        self.assertTrue(fdb.form_waiting(moved))
        self.assertIn(letters['ca-1'], moved['body'], 'the form sheet carries its reference')
        self.assertEqual([(i['ref'], i['to']) for i in fdb.unsent(self.state)], [(letters['ca-2'], 'privacy@ordinary.example.com')], 'nothing is left to mail to nobody')
        self.assertIn('https://portal.cookie.example.com/data-rights-request', Path(fdb.write_forms_page(self.state)).read_text(encoding='utf-8'))

    def test_an_address_found_on_the_company_s_pages_fills_a_gap_and_a_typo_does_not_split_a_company(self):
        fixes = {'dead': {'privacy@brandnew.example.com': 'answers that it is not read for privacy requests',
                          'privacy@texasonly.example.com': 'answers that it holds cookie IDs only and cannot match a request naming a person'},
                 'found': {'or-data-00011': {'email': 'Privacy@FormOnly.example.com', 'rights_url': 'formonly.example.com/privacy', 'why': 'its own page'},
                           'ca-1': {'email': 'other@broker1.example.com', 'why': 'California already gives one that works'},
                           'ca-2': {'rights_url': 'elsewhere.example.com/page', 'why': 'California already gives an address that works'},
                           'tx-20240002': {'rights_url': 'texasonly.example.com/data-rights-request', 'why': 'the page it names in its answer'},
                           'or-data-00010': {'email': 'privacy@brandnew.example.com', 'why': 'dead, so never used'}},
                 'same': {'or-data-00010': {'as': 'ca-3', 'why': 'a typo in the name'}, 'tx-20240002': {'as': 'nobody', 'why': 'no such entry'}}}
        Path(self.folder.name, 'more.json').write_text(json.dumps(fixes), encoding='utf-8')
        data, problems = self.gathered({'ca': REGISTRY, 'or': OREGON, 'tx': TEXAS})
        self.assertEqual(problems, [])
        brokers = data['brokers']
        self.assertEqual(brokers['or-data-00010']['same_as'], 'ca-3', '"same" joins two entries the names keep apart')
        self.assertEqual(brokers['tx-20240001']['same_as'], 'ca-3', 'a later entry with the same name points at the company, never at another duplicate')
        self.assertNotIn('same_as', brokers['tx-20240002'], 'a "same" naming no entry is ignored')
        with mock.patch.object(fdb, 'MORE_LIST', Path(self.folder.name, 'more.json')):
            ready = fdb.usable(brokers)
        self.assertEqual((ready['or-data-00011']['email'], ready['or-data-00011']['rights_url']), ('privacy@formonly.example.com', 'https://formonly.example.com/privacy'))
        self.assertEqual(ready['ca-1']['email'], 'privacy@broker1.example.com', 'a registry address that works always wins')
        self.assertEqual(ready['ca-2']['rights_url'], brokers['ca-2']['rights_url'], 'a page alone does not replace a working address either')
        # A company that answers it cannot match a named person, and names a page, is reached through that page.
        self.assertEqual((ready['tx-20240002']['email'], fdb.form_url(ready['tx-20240002'])), ('', 'https://texasonly.example.com/data-rights-request'))
        self.assertNotIn('or-data-00010', ready)
        # The shipped corrections name real entries and say why.
        if fdb.BUNDLED_LIST.exists():
            shipped, bundled = json.loads(self.more.read_text(encoding='utf-8')), json.loads(fdb.BUNDLED_LIST.read_text(encoding='utf-8'))['brokers']
            for group in ('found', 'same'):
                for key, fix in shipped.get(group, {}).items():
                    self.assertIn(key, bundled, group + ' names a registry entry')
                    self.assertEqual(fix['name'], bundled[key]['name'], key)
                    self.assertRegex(fix['checked'], r'^\d{4}-\d\d-\d\d$', key)
                    self.assertTrue(fix['why'], key)
            for key, fix in shipped.get('found', {}).items():
                self.assertEqual(fdb.clean_email(fix.get('email')), fix.get('email', ''), key)
                self.assertTrue(fix.get('email') or fdb.web_address(fix.get('rights_url')), key + ' gives an address or a page')
            for key, fix in shipped.get('same', {}).items():
                self.assertIn(fix['as'], bundled, key)

    def test_a_registry_that_is_down_or_nearly_empty_keeps_the_brokers_it_had(self):
        good, _ = self.gathered({'ca': REGISTRY, 'or': OREGON, 'tx': TEXAS})
        down, problems = self.gathered({'ca': OSError('connection refused')}, good)
        self.assertEqual(len(problems), 1)
        self.assertIn('California', problems[0])
        self.assertEqual(down['brokers'], good['brokers'], 'nothing was lost')
        one = '\n'.join(REGISTRY.split('\n')[:2]) + '\n1,Only One,,https://one.example.com,p@one.example.com,US,https://one.example.com/p\n'  # the header spans two lines
        shrunk, problems = self.gathered({'ca': one}, good, least=3)
        self.assertIn('only 1 brokers', problems[0])
        self.assertEqual(shrunk['brokers'], good['brokers'], 'a registry that suddenly lists one broker is not believed')
        # A hand-supplied file that is nearly empty is not believed either.
        thin, problems = self.gathered({'ca': REGISTRY, 'or': OREGON.split('\n')[0] + '\n'}, good, least=2)
        self.assertIn('Oregon', problems[0])
        self.assertEqual(thin['brokers'], good['brokers'])
        # An unchanged registry is not downloaded again, and its brokers stay. The others are left as they were.
        same, problems = self.gathered({'ca': None}, good)
        self.assertEqual((problems, same['brokers']), ([], good['brokers']))
        self.assertEqual([known['etag'] for _, known in self.calls], ['"v-ca"'], 'the request says what we already have')
        self.assertEqual(same['sources']['or']['captured'], good['sources']['or']['captured'])

    def test_the_list_file_reports_exactly_which_brokers_are_new_or_gone(self):
        target, oregon = Path(self.folder.name, 'list.json'), Path(self.folder.name, 'oregon.csv')
        oregon.write_text(OREGON, encoding='utf-8')
        with mock.patch.object(fdb, 'fetch', lambda url, known=None: (REGISTRY, {'etag': '', 'last_modified': ''})), \
                mock.patch.object(fdb, 'SOURCES', [dict(source, least=1) for source in fdb.SOURCES]), mock.patch.object(fdb, 'MORE_LIST', Path(self.folder.name, 'more.json')):
            first = fdb.write_list(target, {'or': str(oregon)})
            self.assertEqual((first['brokers'], len(first['new']), first['gone'], first['listed_twice']), (32, 32, [], 1))
            before = target.read_bytes()
            second = fdb.write_list(target)
            self.assertEqual((second['new'], second['gone'], second['line']), ([], [], 'Broker list: 32 brokers'))
            self.assertEqual(target.read_bytes(), before, 'an unchanged registry leaves the file byte for byte the same')
            oregon.write_text(OREGON.replace('"DATA-00010","Brand New Broker LLC"', '"DATA-00012","Newest Broker Inc"'), encoding='utf-8')
            third = fdb.write_list(target, {'or': str(oregon)})
            self.assertEqual((third['new'], third['gone'], third['line']), (['Newest Broker Inc'], ['Brand New Broker LLC'], 'Broker list: 32 brokers, 1 new, 1 gone'))
        self.assertNotIn(b'\r\n', target.read_bytes())
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            self.assertEqual(fdb.main(['update-list', str(target), '--from', 'zz=nope.csv']), 1)
        self.assertIn('one of: ca, or, tx', shown.getvalue())

    def test_a_reported_broker_needs_a_name_a_way_to_reach_it_and_evidence(self):
        more = Path(self.folder.name, 'more.json')
        more.write_text(json.dumps({'brokers': [
            {'name': 'Reported Broker Ltd', 'email': 'privacy@reported.example.com', 'website': 'reported.example.com', 'evidence': 'https://news.example.org/reported-sells-data'},
            {'name': 'No Evidence Inc', 'email': 'privacy@noevidence.example.com'},
            {'name': 'No Contact Inc', 'evidence': 'https://news.example.org/x'},
            {'name': 'Example Broker 7', 'email': 'privacy@other.example.com', 'evidence': 'https://news.example.org/y'},
        ]}), encoding='utf-8')
        with mock.patch.object(fdb, 'MORE_LIST', more):
            self.assertEqual(sorted(fdb.read_more()), ['more-example-broker-7', 'more-reported-broker'])
            with mock.patch.object(fdb, 'SOURCES', [dict(source, least=1) for source in fdb.SOURCES]):
                data, _ = fdb.gather(None, lambda url, known=None: (REGISTRY, {}))
        self.assertEqual(data['brokers']['more-reported-broker']['source'], 'reported, with evidence')
        self.assertEqual(data['brokers']['more-example-broker-7']['same_as'], 'ca-7', 'a report never overrides an official registry')


    def test_you_choose_who_gets_a_letter(self):
        self.person()
        found = fdb.find_brokers(self.state, 'broker 1')
        self.assertEqual(found['matching'], 11, 'Example Broker 1 and 10 to 19')
        self.assertEqual({b['status'] for b in found['brokers']}, {'not asked yet'})
        self.assertEqual(fdb.find_brokers(self.state)['matching'], 30)
        only = fdb.prepare(self.state, 100, 'BROKER 2')
        self.assertEqual(len(only), 11, 'only names containing the text, whatever the case')
        self.assertTrue(all('Example Broker 2' in self.state['brokers'][r['broker']]['name'] for r in only))
        # Skipping leaves brokers out for good and throws away an unsent letter for them.
        skipped = fdb.skip_brokers(self.state, 'broker 2')
        self.assertEqual(len(skipped['brokers']), 11)
        self.assertEqual(len(self.state['requests']), 0, 'the unsent letters are gone')
        rest = fdb.prepare(self.state, 100)
        self.assertEqual(len(rest), 19)
        self.assertFalse(any('Example Broker 2' in self.state['brokers'][r['broker']]['name'] for r in rest))
        self.assertEqual(fdb.find_brokers(self.state, 'broker 20')['brokers'][0]['status'], 'skipped by you')
        # A letter already sent is never thrown away by skipping.
        fdb.mark_sent(self.state, [rest[0]['ref']])
        fdb.skip_brokers(self.state, self.state['brokers'][rest[0]['broker']]['name'])
        self.assertIn(rest[0]['ref'], self.state['requests'])
        fdb.skip_brokers(self.state, 'broker 2', undo=True)
        self.assertEqual(len(fdb.prepare(self.state, 100)), 11, 'put back, they get letters again')
        with self.assertRaises(fdb.Oops):
            fdb.skip_brokers(self.state, '  ')

    def test_a_form_that_demands_id_is_not_the_end_of_the_request(self):
        # 1. They already had the request by email and sent you to a form that wants ID: the demand is answered.
        request = self.sent_request('california')
        fdb.read_reply(self.state, request['ref'], 'Please submit your request through our privacy portal.')
        self.assertEqual(request['state'], 'form')
        result = fdb.form_demands_id(self.state, request['ref'])
        self.assertEqual(result['kind'], 'wants_id')
        self.assertIn('I do not agree to send one', result['answer']['body'])
        self.assertEqual(request['state'], 'answered')
        self.assertEqual([m['label'] for m in self.state['mail']], ['answer-wants_id'])
        # 2. A broker that also has an email address, and whose form was never submitted: the letter goes by email and says why.
        self.state['brokers']['me-both'] = {'name': 'Both Ways Broker', 'email': 'privacy@both.example.com', 'website': 'both.example.com', 'rights_url': 'both.example.com/privacy', 'source': 'added by you'}
        ref = fdb.new_ref()
        self.state['requests'][ref] = {'ref': ref, 'broker': 'me-both', 'law': 'ccpa', 'state': 'draft', 'via': 'form', 'subject': 'x', 'body': 'x', 'sent_at': 0, 'due_at': 0, 'answers': []}
        result = fdb.form_demands_id(self.state, ref)
        moved = self.state['requests'][ref]
        self.assertEqual((moved['state'], 'via' in moved), ('draft', False))
        self.assertIn('will not accept this request without a government identity document', moved['body'])
        self.assertIn('1798.105', moved['body'])
        self.assertIn(ref, [item['ref'] for item in fdb.unsent(self.state)], 'it is on the send page now')
        self.assertIn('send page', result['meaning'])
        # 3. No email anywhere and the only form wants ID: that is a refusal, and the regulator is next.
        self.state['brokers']['me-wall'] = {'name': 'Form Only Broker', 'email': '', 'website': 'wall.example.com', 'rights_url': '', 'source': 'added by you'}
        wall = fdb.prepare_forms(self.state, 5)[0]
        result = fdb.form_demands_id(self.state, wall['ref'])
        self.assertEqual(wall['state'], 'id_wall')
        self.assertIn('Complain to the California Privacy Protection Agency', result['meaning'])
        complaints = [c for c in fdb.chase(self.state)['complaints'] if c['ref'] == wall['ref']]
        self.assertEqual(complaints[0]['why'], 'takes requests only through a form that demands an identity document')
        self.assertIn('screenshot of the form', complaints[0]['include'])
        self.assertIn('their only form demands ID', fdb.status(self.state)['by_state'])
        # A request that is not on a form cannot be marked this way.
        other = fdb.prepare(self.state, 1)[0]
        with self.assertRaises(fdb.Oops):
            fdb.form_demands_id(self.state, other['ref'])
        with self.assertRaises(fdb.Oops):
            fdb.form_demands_id(self.state, 'req-nope')

    def test_the_new_choices_work_from_the_command_line_and_for_an_ai(self):
        self.person()
        fdb.save(self.state)
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            self.assertEqual(fdb.main(['find', 'broker 7']), 0)
            self.assertEqual(fdb.main(['skip', 'broker 7']), 0)
            self.assertEqual(fdb.main(['letters', '--limit', '50', '--match', 'broker']), 0)
            self.assertEqual(fdb.main(['skip', 'broker 7', '--undo']), 0)
        text = shown.getvalue()
        self.assertIn('Example Broker 7  <privacy@broker7.example.com>  not asked yet', text)
        self.assertIn('Skipping 1 brokers: Example Broker 7', text)
        self.assertIn('Wrote 29 letters', text)
        self.assertIn('your name, your email address and your city', text)
        result = fdb.mcp_reply({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'fdb_find_brokers', 'arguments': {'text': 'broker 7'}}})['result']
        self.assertFalse(result['isError'])
        self.assertEqual(json.loads(result['content'][0]['text'])['brokers'][0]['status'], 'not asked yet')
        result = fdb.mcp_reply({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {'name': 'fdb_form_demands_id', 'arguments': {'ref': 'req-nope'}}})['result']
        self.assertTrue(result['isError'])

    def test_brazil_gets_its_own_law_and_no_deadline_is_claimed_that_the_law_does_not_set(self):
        self.assertEqual(fdb.PLACES['brazil'], ('Brazil', 'lgpd'))
        self.assertEqual(list(fdb.PLACES)[-1], 'other', 'the catch-all stays last')
        request = self.sent_request('brazil')
        for words in ('item IV', 'item VI', 'item IX', 'item VII', 'paragraph 2 of Article 18'):
            self.assertIn(words, request['body'])
        self.assertNotRegex(request['body'], r'within \d+ days|fifteen days|15 days', 'the law fixes no time for deletion, so the letter claims none')
        fdb.read_reply(self.state, request['ref'], 'Your request has been denied.')
        notice = fdb.read_reply(self.state, request['ref'], 'Your request has been denied.')['answer']
        self.assertIn('Autoridade Nacional de Proteção de Dados (ANPD)', notice['body'])
        self.assertIn('gov.br/anpd', fdb.REGULATOR['lgpd'][1])
        self.assertIn('edpb.europa.eu', fdb.REGULATOR['gdpr'][1])

    def test_australia_quotes_the_rights_it_has_and_claims_no_right_to_erasure_it_lacks(self):
        self.assertEqual(fdb.PLACES['australia'], ('Australia', 'au_privacy'))
        self.assertEqual(list(fdb.PLACES)[-1], 'other', 'the catch-all stays last')
        request = self.sent_request('australia')
        for words in ('Privacy Act 1988 (Cth)', 'APP 7.7', 'free of charge', 'source of my personal information', 'section 6D(4)', 'APP 11.2', 'section 5B'):
            self.assertIn(words, request['body'])
        self.assertNotRegex(request['body'].lower(), r'right to (erasure|be forgotten|deletion)', 'Australian law gives no general right to erasure, so the letter claims none')
        self.assertEqual(fdb.DEADLINE_DAYS['au_privacy'], 30)
        fdb.read_reply(self.state, request['ref'], 'Your request has been denied.')
        notice = fdb.read_reply(self.state, request['ref'], 'Your request has been denied.')['answer']
        self.assertIn('Office of the Australian Information Commissioner (OAIC)', notice['body'])
        self.assertIn('oaic.gov.au/privacy/privacy-complaints', fdb.REGULATOR['au_privacy'][1])
        fdb.set_profile(self.state, 'Sample Person', 'sample@example.com', 'Town', '', '', 'australia')
        steps = fdb.more(self.state)
        self.assertTrue(any('donotcall.gov.au' in step for step in steps) and any('idcare.org' in step for step in steps))
        self.assertTrue(all('National Do Not Call Registry' not in step and 'FTC' not in step for step in steps), 'no US advice for Australians')

    def test_switzerland_and_mexico_quote_their_own_law_and_the_eea_shares_the_gdpr(self):
        self.assertEqual((fdb.PLACES['switzerland'], fdb.PLACES['mexico']), (('Switzerland', 'fadp'), ('Mexico', 'lfpdppp')))
        self.assertEqual(list(fdb.PLACES)[-1], 'other', 'the catch-all stays last')
        self.assertTrue(all(country in fdb.PLACES['eu'][0] for country in ('Norway', 'Iceland', 'Liechtenstein')), 'the GDPR applies in the whole EEA')
        swiss = self.sent_request('switzerland')
        for words in ('Federal Act on Data Protection', 'Article 30 paragraph 2 letter b', 'Article 32 paragraph 2', 'Article 25 paragraph 6', 'within 30 days', 'Article 3'):
            self.assertIn(words, swiss['body'])
        self.assertNotIn('General Data Protection Regulation', swiss['body'], 'Swiss law is the FADP, not the GDPR')
        self.assertIn('edoeb.admin.ch/en/report-form-data-subjects', fdb.REGULATOR['fadp'][1])
        mexico = self.sent_request('mexico')
        for words in ('Article 24', 'Article 7', 'twenty business days', 'fifteen business days', 'Article 34', 'Article 28'):
            self.assertIn(words, mexico['body'])
        self.assertNotRegex(mexico['body'], r'\b(20|twenty|15|fifteen) days', 'the law counts business days (Article 2), so the letter never says plain days')
        self.assertNotRegex(mexico['body'].lower(), r'attach|enclos|copy of my (id|passport)', 'the letter offers no identity document; the company has to ask')
        self.assertNotIn('INAI', mexico['body'], 'the 2025 law gave the INAI\'s role to the Secretaría')
        self.assertNotIn('General Data Protection Regulation', mexico['body'])
        fdb.read_reply(self.state, mexico['ref'], 'Your request has been denied.')
        notice = fdb.read_reply(self.state, mexico['ref'], 'Your request has been denied.')['answer']
        self.assertIn('Secretaría Anticorrupción y Buen Gobierno', notice['body'])
        self.assertEqual((fdb.DEADLINE_DAYS['fadp'], fdb.DEADLINE_DAYS['lfpdppp']), (30, 30))

    def test_south_africa_and_japan_quote_the_rights_they_have_and_no_deadline_their_law_does_not_set(self):
        self.assertEqual((fdb.PLACES['south_africa'], fdb.PLACES['japan']), (('South Africa', 'popia'), ('Japan', 'appi')))
        self.assertEqual(list(fdb.PLACES)[-1], 'other', 'the catch-all stays last')
        south_africa = self.sent_request('south_africa')
        for words in ('Protection of Personal Information Act, 2013', 'section 11(3)(b)', 'section 11(4)', 'section 11(2)(b)', 'section 24(1)', 'as soon as reasonably practicable'):
            self.assertIn(words, south_africa['body'])
        japan = self.sent_request('japan')
        for words in ('Act No. 57 of 2003', 'Article 27, paragraph (2)', 'Article 35, paragraph (5)', 'without delay', 'Article 37'):
            self.assertIn(words, japan['body'])
        for body in (south_africa['body'], japan['body']):
            self.assertNotRegex(body, r'within (one month|\d+ days)', 'neither law fixes a number of days, so neither letter claims one')
            self.assertNotIn('General Data Protection Regulation', body)
        self.assertIn('eservices.inforegulator.org.za', fdb.REGULATOR['popia'][1])
        self.assertIn('two weeks', fdb.REGULATOR['appi'][1], 'Article 39: a court case can start two weeks after the request arrives')

    def test_south_america_quotes_each_countrys_own_law_and_never_offers_an_id(self):
        cases = {'argentina': ('Law No. 25,326', 'Article 27, paragraph 3', 'Article 16', 'five business days', 'Decree 1558/2001'),
                 'colombia': ('Law 1581 of 2012', 'Decree 1377 of 2013', 'Article 15', 'fifteen business days', 'letters b) and c)'),
                 'ecuador': ('Organic Law on Personal Data Protection', 'Article 16, item 2', 'Article 15, item 6', 'fifteen days', 'Article 12, item 6'),
                 'peru': ('Law No. 29733', 'Article 26.5', '016-2024-JUS', 'ten business days', 'Article 21'),
                 'uruguay': ('Law No. 18,331', 'Article 21', 'Article 15', 'five business days')}
        for place, words in cases.items():
            body = self.sent_request(place)['body']
            for word in words:
                self.assertIn(word, body, place)
            self.assertNotIn('General Data Protection Regulation', body, place)
            self.assertNotRegex(body.lower(), r'attach|enclos|copy of my|identity document', place + ': the letter offers no identity document')
        for place in ('argentina', 'uruguay'):
            self.assertNotIn('Article 14', self.sent_request(place)['body'], 'access under Article 14 needs an identity document first, so the letter does not ask for it')
        routes = {'ley_25326': 'denunciar-incumplimientos', 'ley_1581': 'contactenos@sic.gov.co', 'lopdp_ec': 'servicios.spdp.gob.ec/denuncia',
                  'ley_29733': 'Article 63', 'ley_18331': 'denuncias-unidad-reguladora'}
        for law, route in routes.items():
            self.assertIn(route, fdb.REGULATOR[law][1], law)

    def test_chile_quotes_the_law_in_force_and_israel_the_direct_mailing_demand(self):
        self.assertEqual((fdb.PLACES['chile'], fdb.PLACES['israel']), (('Chile', 'ley_19628'), ('Israel', 'il_privacy')))
        self.assertEqual(list(fdb.PLACES)[-1], 'other', 'the catch-all stays last')
        chile = self.sent_request('chile')
        for words in ('Law No. 19.628', 'Article 12', 'commercial communications', 'Article 3', 'Article 4', 'free of charge', 'two business days'):
            self.assertIn(words, chile['body'])
        self.assertNotIn('21.719', chile['body'], 'Law 21.855 moved the new law to 15 October 2027; the letter quotes the law in force')
        self.assertIn('15 October 2027', fdb.REGULATOR['ley_19628'][1])
        israel = self.sent_request('israel')
        for words in ('5741-1981', 'section 17F(b)', 'section 17F(c)', 'section 17F(e)', '30 days', 'section 13(b)', 'section 17B1(a)(2)'):
            self.assertIn(words, israel['body'])
        self.assertNotIn('section 14', israel['body'], 'section 14 needs the data to have been seen under section 13 first')
        self.assertIn('ppa@justice.gov.il', fdb.REGULATOR['il_privacy'][1])
        for body in (chile['body'], israel['body']):
            self.assertNotIn('General Data Protection Regulation', body)

    def test_complaint_advice_follows_the_regulators_own_rules(self):
        self.assertIn('Data protection complaint', fdb.REGULATOR['uk_gdpr'][1], 'since the Data (Use and Access) Act the ICO asks for the complaint made to the company')
        for address in ('oipc.ab.ca', 'oipc.bc.ca'):
            self.assertIn(address, fdb.REGULATOR['pipeda'][1], 'the provincial Acts apply when the information never left Alberta or British Columbia')

    def test_a_californian_is_told_about_the_states_own_service(self):
        answers = iter(['Avery Exampleton', 'avery@example.com', '', '', '', '', '1'])
        with mock.patch('builtins.input', lambda prompt='': next(answers)), contextlib.redirect_stdout(io.StringIO()) as shown:
            fdb.do_setup(self.state)
        self.assertIn('https://privacy.ca.gov/drop/', shown.getvalue())
        self.assertIn('every 45 days', shown.getvalue())
        answers = iter(['Avery Exampleton', 'avery@example.com', 'avery.other@example.com', '', '', '', '6'])
        with mock.patch('builtins.input', lambda prompt='': next(answers)), contextlib.redirect_stdout(io.StringIO()) as shown:
            fdb.do_setup(self.state)
        self.assertNotIn('DROP', shown.getvalue())
        self.assertEqual(self.state['profile']['email2'], 'avery.other@example.com')
        self.assertIn('both email addresses', shown.getvalue())
        fdb.save(self.state)
        result = fdb.mcp_reply({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'fdb_setup', 'arguments': {'name': 'Avery Exampleton', 'email': 'avery@example.com', 'place': 'california'}}})['result']
        self.assertIn('privacy.ca.gov/drop', result['content'][0]['text'])

    def test_one_command_does_the_whole_routine_and_can_run_again_and_again(self):
        self.person('california')
        fdb.save(self.state)
        offline = mock.patch.object(fdb.urllib.request, 'urlopen', side_effect=OSError('offline'))
        with offline, mock.patch.object(fdb, 'BUNDLED_LIST', Path(self.folder.name, 'none.json')):
            first = fdb.routine(self.state, 5)
            self.assertEqual((first['letters_written'], first['waiting_to_send'], first['sent']), (5, 5, []))
            self.assertIn('not refreshed', first['notes'][0], 'a list that cannot be refreshed does not stop the run')
            self.assertTrue(Path(first['send_page']).exists() and Path(first['forms_page']).exists())
            again = fdb.routine(self.state, 5)
            self.assertEqual(again['letters_written'], 5, 'the next five brokers, never the same ones')
            self.assertEqual(len({r['broker'] for r in self.state['requests'].values()}), 10)
            # A late broker gets its reminder on the next run, once.
            ref = next(iter(self.state['requests']))
            fdb.mark_sent(self.state, [ref])
            self.state['requests'][ref]['due_at'] = fdb.now() - 1
            self.assertEqual(fdb.routine(self.state, 0)['reminders_written'], 1)
            self.assertEqual(fdb.routine(self.state, 0)['reminders_written'], 0)
            # Asked to send with no password set: nothing goes out, and it says why.
            quiet = fdb.routine(self.state, 0, send=True)
            self.assertEqual(quiet['sent'], [])
            self.assertIn('Nothing was sent', quiet['notes'][-1])
            # With the password set, it sends and records.
            fdb.set_profile(self.state, 'Avery Exampleton', 'avery@gmail.com', 'Sampleville', 'CA', 'USA', 'california')
            seen, server, no_wait = self.mail_server()
            with server, no_wait, mock.patch.dict(os.environ, {'FDB_SMTP_PASS': 'app-password-for-test'}):
                skipped = fdb.routine(self.state, 0, send=True)
                self.assertEqual(skipped['sent'], [])
                self.assertEqual(seen['messages'], [])
                sent = fdb.routine(self.state, 2, send=True)
            self.assertEqual(len(seen['messages']), 2)
            self.assertEqual(sent['sent'][0], ref + ' (reminder)')
            self.assertEqual(len(sent['sent']), 2)
            self.assertGreater(sent['waiting_to_send'], 0)
            self.assertIn('reminded', self.state['requests'][ref])
            fdb.save(self.state)
            with contextlib.redirect_stdout(io.StringIO()) as shown:
                self.assertEqual(fdb.main(['auto', '--limit', '2']), 0)
        self.assertIn('Letters written:         2', shown.getvalue())
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            os.environ['FDB_HOME'] = tempfile.mkdtemp(dir=self.folder.name)
            self.assertEqual(fdb.main(['auto']), 1, 'before setup it explains itself')
        self.assertIn('setup', shown.getvalue())

    def repository_files(self):
        root = Path(fdb.__file__).resolve().parent
        try:
            listed = subprocess.run(['git', 'ls-files'], cwd=root, capture_output=True, text=True, timeout=30)
            names = [name for name in listed.stdout.splitlines() if name] if listed.returncode == 0 else []
        except (OSError, subprocess.SubprocessError):
            names = []
        if not names:  # not a git checkout: look at everything that is not obviously local
            names = [str(p.relative_to(root)).replace(os.sep, '/') for p in root.rglob('*') if p.is_file() and '.git/' not in str(p).replace(os.sep, '/') + '/' and '__pycache__' not in p.parts]
        return root, names

    def test_overdue_form_only_broker_never_queues_a_broken_reminder(self):
        self.person('california')
        self.state['brokers']['form-only'] = {'name': 'Form Only Broker Inc', 'email': '', 'website': 'https://formonly.example.com', 'rights_url': 'https://formonly.example.com/privacy'}
        sheet = fdb.prepare_forms(self.state, 1)[0]
        fdb.mark_sent(self.state, [sheet['ref']])
        sheet['due_at'] = fdb.now() - 1
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            fdb.do_chase(self.state)
        self.assertIn('placed on your forms page', shown.getvalue())
        self.assertIn('forms.html', shown.getvalue())
        self.assertEqual(self.state.get('mail', []), [])
        self.assertEqual(fdb.unsent(self.state), [])
        self.assertEqual(sheet['state'], 'form')
        self.assertTrue(sheet.get('form_reminder'))
        self.assertNotIn('reminded', sheet, 'the form has not been submitted')
        page = Path(fdb.home(), 'outbox', 'forms.html').read_text(encoding='utf-8')
        self.assertIn('Form Only Broker Inc', page)
        self.assertIn('<small>reminder</small>', page)
        self.assertEqual(fdb.chase(self.state), {'reminders': [], 'complaints': []}, 'no duplicate reminder or premature complaint before submitting')
        self.assertEqual(fdb.mark_sent(self.state, [sheet['ref']]), [sheet['ref']])
        self.assertEqual(sheet['state'], 'sent')
        self.assertEqual(sheet['due_at'] - sheet['reminded'], fdb.SILENCE_DAYS * fdb.DAY)
        self.assertEqual(fdb.chase(self.state), {'reminders': [], 'complaints': []}, 'not before SILENCE_DAYS after the reminder')
        sheet['reminded'] = fdb.now() - (fdb.SILENCE_DAYS + 1) * fdb.DAY
        chased = fdb.chase(self.state)
        self.assertEqual(chased['reminders'], [])
        self.assertEqual(len(chased['complaints']), 1)
        self.assertEqual(chased['complaints'][0]['ref'], sheet['ref'])
        self.assertEqual(chased['complaints'][0]['why'], 'never answered, even after a reminder')
        self.assertEqual(chased['complaints'][0]['regulator'], 'the California Privacy Protection Agency')
        self.assertEqual(self.state.get('mail', []), [])
        # Without a governing law there is a form reminder, then no regulator complaint and still no broken email.
        fdb.set_profile(self.state, 'Avery Exampleton', 'avery@example.com', '', '', '', 'other')
        self.state['brokers']['form-other'] = {'name': 'Form Only Other LLC', 'email': '', 'website': 'https://otherform.example.com'}
        other_sheet = fdb.prepare_forms(self.state, 1, 'other')[0]
        fdb.mark_sent(self.state, [other_sheet['ref']])
        other_sheet['due_at'] = fdb.now() - 1
        chased_other = fdb.chase(self.state)
        self.assertEqual([r['ref'] for r in chased_other['reminders']], [other_sheet['ref']])
        self.assertNotIn('to', chased_other['reminders'][0])
        self.assertEqual(chased_other['reminders'][0]['form'], 'https://otherform.example.com')
        fdb.mark_sent(self.state, [other_sheet['ref']])
        other_sheet['reminded'] = fdb.now() - (fdb.SILENCE_DAYS + 1) * fdb.DAY
        self.assertEqual([c for c in fdb.chase(self.state)['complaints'] if c['ref'] == other_sheet['ref']], [])
        self.assertEqual(self.state.get('mail', []), [])

    def test_inbox_reads_multiple_headerless_messages_without_blocking_or_repeating(self):
        request = self.sent_request('california')
        ref, broker = request['ref'], self.state['brokers'][request['broker']]
        domain = broker['email'].split('@')[1]
        auth = 'mx.example.com; dmarc=pass header.from=' + domain
        box = {
            b'1': self.raw_mail('privacy@' + domain, 'Re: ' + request['subject'], 'We have received your request. Ticket 101.', None, headers={'Date': 'Mon, 30 Nov 2026 10:00:00 +0000', 'X-Server-Tag': 'fetch-1', 'Authentication-Results': auth}),
            b'2': self.raw_mail('privacy@' + domain, 'Re: ' + request['subject'], 'Your information has been deleted.', '   ', headers={'Date': 'Mon, 30 Nov 2026 10:05:00 +0000', 'Authentication-Results': auth}),
        }
        Mailbox, _ = self.imap_server({ref: box})
        os.environ['FDB_IMAP_HOST'] = 'imap.example.com'
        os.environ['FDB_IMAP_AUTHSERV_ID'] = 'mx.example.com'
        found = fdb.inbox(self.state, 'app-password-for-test', Mailbox)
        self.assertEqual([item['kind'] for item in found], ['received', 'done'])
        self.assertEqual(request['state'], 'done')
        self.assertNotIn('None', self.state['read'])
        self.assertEqual(len(self.state['read']), 2)
        self.assertTrue(all(ident.startswith('sha256:') for ident in self.state['read']))
        box[b'1'] = self.raw_mail('privacy@' + domain, 'Re: ' + request['subject'], 'We have received your request. Ticket 101.', None, headers={'Date': 'Mon, 30 Nov 2026 10:00:00 +0000', 'X-Server-Tag': 'fetch-2'})
        self.assertEqual(fdb.inbox(self.state, 'app-password-for-test', Mailbox), [])

    def test_inbox_never_matches_empty_domains(self):
        self.person('california')
        self.state['brokers']['form-only'] = {'name': 'Form Only Broker Inc', 'email': '', 'website': 'https://formonly.example.com'}
        sheet = fdb.prepare_forms(self.state, 1)[0]
        fdb.mark_sent(self.state, [sheet['ref']])
        emailed = fdb.prepare(self.state, 1)[0]
        fdb.mark_sent(self.state, [emailed['ref']])
        Mailbox, _ = self.imap_server({
            sheet['ref']: {
                b'1': self.raw_mail(None, 'Re: ' + sheet['subject'], 'Your information has been deleted.', '<no-from-form@example.com>'),
                b'2': self.raw_mail('someone@other.example.com', 'Re: ' + sheet['subject'], 'Your information has been deleted.', '<stranger-form@example.com>'),
            },
            emailed['ref']: {
                b'3': self.raw_mail(None, 'Re: ' + emailed['subject'], 'Your information has been deleted.', '<no-from-mail@example.com>'),
            },
        })
        os.environ['FDB_IMAP_HOST'] = 'imap.example.com'
        found = fdb.inbox(self.state, 'app-password-for-test', Mailbox)
        self.assertEqual([item['kind'] for item in found], ['stranger', 'stranger', 'stranger'])
        self.assertEqual((sheet['state'], emailed['state']), ('sent', 'sent'))
        self.assertIn('an unknown address', found[0]['meaning'])

    def test_inbox_persists_unverified_and_partial_replies_for_local_review(self):
        request = self.sent_request('eu')
        ref = request['ref']
        sender = self.state['brokers'][request['broker']]['email']
        domain = sender.split('@')[1]
        subject = 'Re: ' + request['subject']
        claim = 'Your personal data has been deleted.'
        box = {
            b'1': self.raw_mail(sender, subject, claim, '<without-auth@example.com>'),
            b'2': self.raw_mail(sender, subject, claim, '<wrong-server@example.com>', headers={
                'Authentication-Results': 'outside.example.com; dmarc=pass header.from=' + domain}),
            b'3': self.raw_mail(sender, subject, claim, '<comment@example.com>', headers={
                'Authentication-Results': 'mx.example.com; dmarc=fail (nested (test); dmarc=pass header.from=' + domain + ') header.from=' + domain}),
            b'4': self.raw_mail(sender, subject, claim + ' We could not delete all records.', '<partial@example.com>', headers={
                'Authentication-Results': 'mx.example.com; dmarc=pass header.from=' + domain}),
        }
        Mailbox, _ = self.imap_server({ref: box})
        os.environ['FDB_IMAP_HOST'] = 'imap.example.com'
        os.environ['FDB_IMAP_AUTHSERV_ID'] = 'mx.example.com'
        found = fdb.inbox(self.state, 'app-password-for-test', Mailbox)
        self.assertEqual([item['kind'] for item in found], ['unauthenticated'] * 3 + ['partial'])
        self.assertEqual(request['state'], 'sent')
        self.assertFalse(any(item['answer'] for item in found))
        fdb.save(self.state)
        self.assertEqual(fdb.status(fdb.load())['review_pending'][ref], [2, 3, 4, 5])
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            self.assertEqual(fdb.main(['request', ref]), 0)
        evidence = json.loads(shown.getvalue())['evidence']
        self.assertIn('could not delete all records', evidence[-1]['excerpt'])
        self.assertEqual(evidence[0]['to'], sender)
        self.assertEqual(evidence[0]['source'], 'manual')
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fdb.main(['review', ref, '3', '--dismiss']), 0)
        reply_file = Path(self.folder.name) / 'verified.txt'
        reply_file.write_text('We hold no personal data matching your information.', encoding='utf-8')
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fdb.main(['review', ref, '2', '--file', str(reply_file)]), 0)
        saved = fdb.load()
        history = fdb.request_history(saved, ref)
        self.assertEqual(history['state'], 'no_record')
        self.assertEqual(history['evidence'][1]['reviewed_as'], 6)
        self.assertEqual(history['evidence'][2]['review'], 'dismissed')
        self.assertEqual(history['evidence'][-1]['source'], 'manual')
        self.assertEqual(fdb.status(saved)['review_pending'][ref], [4, 5])

    def test_listing_verification_records_observations_without_changing_the_request(self):
        from email.message import Message

        request = self.sent_request('eu')
        ref = request['ref']
        url = 'https://broker1.example.com/people/sample'
        fdb.save(self.state)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fdb.main(['listing', ref, url, '--match', 'Avery Exampleton', '--match', 'Sampleville',
                                       '--absent', 'This listing was removed']), 0)

        def response(status, content, **fields):
            headers = Message()
            headers['Content-Type'] = 'text/html; charset=utf-8'
            for key, value in fields.items():
                headers[key] = value
            return mock.Mock(status=status, headers=headers, read=mock.Mock(return_value=content.encode('utf-8')))

        cases = [
            (response(404, '<p>Not found</p>'), 'inconclusive'),
            (response(200, '<script>Avery Exampleton</script><div hidden><p>Avery Exampleton</p></div><p>Sampleville</p>'), 'inconclusive'),
            (response(200, '<h1>Avery <b>Exampleton</b></h1><p>Sampleville</p>'), 'visible'),
            (response(404, '<title>Just a moment...</title>'), 'inconclusive'),
            (response(200, '<h1>Avery Exampleton</h1><p>Sampleville</p>', **{'cf-mitigated': 'challenge'}), 'inconclusive'),
            (response(302, '', Location='https://outside.example.com/'), 'inconclusive'),
            (response(403, 'Access denied'), 'inconclusive'),
            (response(429, 'Too many requests'), 'inconclusive'),
            (TimeoutError(), 'inconclusive'),
            (response(200, '<p>This listing was removed</p>'), 'not_visible'),
            (response(410, '<p>Gone</p>'), 'not_visible'),
        ]
        with mock.patch.object(fdb, 'PublicListingConnection') as connect:
            connect.return_value.getresponse.side_effect = [page for page, _ in cases]
            for _, expected in cases:
                with contextlib.redirect_stdout(io.StringIO()) as shown:
                    self.assertEqual(fdb.main(['verify', ref]), 0)
                self.assertEqual(json.loads(shown.getvalue())[0]['result'], expected)
            self.assertEqual(connect.call_count, len(cases), 'each check connects just once without following redirects')
            self.assertEqual(connect.return_value.request.call_args.args[:2], ('GET', '/people/sample'))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fdb.main(['listing', ref, url, '--remove']), 0)
        history = fdb.request_history(fdb.load(), ref)
        self.assertEqual(history['state'], 'sent')
        self.assertEqual(history['listings'], [])
        observations = [event for event in history['evidence'] if event['event'] == 'listing_check']
        self.assertEqual([event['result'] for event in observations], [result for _, result in cases])
        self.assertTrue(all(event['url'] == url and event['at'].endswith('Z') for event in observations))
        self.assertNotIn('Just a moment', json.dumps(history), 'the page content is not persisted')

    def test_auto_checks_a_registered_listing_again_after_a_broker_declaration(self):
        request = self.sent_request('eu')
        ref = request['ref']
        url = 'https://broker1.example.com/people/sample'
        fdb.register_listing(self.state, ref, url, ['Avery Exampleton'])
        with mock.patch.object(fdb, 'load_brokers', return_value={'new': 0}), mock.patch.object(fdb, 'fetch_listing') as fetch:
            fdb.routine(self.state, 0)
            fetch.assert_not_called()
            fetch.return_value = (200, 'avery exampleton', '')
            self.assertEqual(fdb.routine(self.state, 0, verify=True)['listing_checks'][0]['result'], 'visible')
            self.assertEqual(fdb.routine(self.state, 0, verify=True)['listing_checks'], [])
            fdb.read_reply(self.state, ref, 'Your personal data has been deleted.')
            fetch.return_value = (404, 'not found', '')
            self.assertEqual(fdb.routine(self.state, 0, verify=True)['listing_checks'][0]['result'], 'not_visible')
            self.assertEqual(fdb.routine(self.state, 0, verify=True)['listing_checks'], [])
            fdb.register_listing(self.state, ref, url, ['Different marker'])
            self.assertEqual(fdb.routine(self.state, 0, verify=True)['listing_checks'][0]['result'], 'inconclusive')
        with self.assertRaises(fdb.Oops):
            fdb.register_listing(self.state, ref, 'http://broker1.example.com/people/sample', ['Avery Exampleton'])
        with mock.patch.object(fdb.socket, 'getaddrinfo', return_value=[(None, None, None, '', ('127.0.0.1', 443))]), \
                mock.patch.object(fdb.socket, 'create_connection') as connect:
            with self.assertRaises(OSError):
                fdb.PublicListingConnection('broker1.example.com').connect()
            connect.assert_not_called()

    def test_pilot_restricts_the_full_flow_to_approved_brokers_and_destinations(self):
        self.person('eu')
        fdb.set_profile(self.state, 'Avery Exampleton', 'alias@example.com', 'Sampleville', '', '', 'eu')
        outsider, unrelated = fdb.prepare(self.state, 2)
        fdb.mark_sent(self.state, [outsider['ref']])
        fdb.read_reply(self.state, outsider['ref'], 'Please send a copy of your passport.')
        unreachable = 'https://outside.example.com/people/sample'
        fdb.register_listing(self.state, outsider['ref'], unreachable, ['Avery Exampleton'])
        chosen = fdb.find_brokers(self.state, 'Example Broker 19')['brokers'][0]['id']
        self.state['brokers']['form-pilot'] = {'name': 'Form Broker', 'email': '', 'website': 'https://formonly.example.com/privacy'}
        fdb.save(self.state)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fdb.main(['pilot', chosen, 'form-pilot']), 0)
        state = fdb.load()
        with self.assertRaises(fdb.Oops):
            fdb.configure_pilot(state, list(state['brokers'])[:6])
        self.assertEqual(set(state['pilot']), {chosen, 'form-pilot'})
        with mock.patch.object(fdb, 'load_brokers') as refresh:
            batch = fdb.routine(state)
            refresh.assert_not_called()
        self.assertEqual((batch['letters_written'], batch['forms_waiting'], batch['waiting_to_send']), (1, 1, 1))
        selected = next(request for request in state['requests'].values() if request['broker'] == chosen)
        ref = selected['ref']
        self.assertEqual([item['ref'] for item in fdb.pilot_report(state)['email_queue']], [ref])
        recipient = state['brokers'][chosen]['email']
        state['brokers'][chosen]['email'] = 'updated@broker19.example.com'
        self.assertEqual(fdb.unsent(state), [], 'a changed destination needs explicit reapproval')
        self.assertEqual(fdb.record_sent(state, ['all']), [], 'even manual bulk recording stays within the approved queue')
        self.assertEqual(state['requests'][unrelated['ref']]['state'], 'draft')
        state['brokers'][chosen]['email'] = recipient
        url = 'https://broker19.example.com/people/sample'
        fdb.register_listing(state, ref, url, ['Avery Exampleton'])
        with mock.patch.object(fdb, 'fetch_listing', return_value=(200, 'avery exampleton', '')) as fetch:
            self.assertEqual(fdb.verify_listings(state, scheduled=True)[0]['result'], 'visible')
            fetch.assert_called_once_with(url)
        seen, server, no_wait = self.mail_server()
        with server, no_wait, mock.patch.dict(os.environ, {'FDB_SMTP_HOST': 'smtp.example.com', 'FDB_SMTP_USER': 'relay@example.com'}):
            self.assertEqual(fdb.send_all(state, 5, 'app-password-for-test'), [ref])
        self.assertEqual(len(seen['messages']), 1)
        self.assertEqual(seen['messages'][0]['To'], recipient)
        self.assertEqual(seen['messages'][0]['From'], 'alias@example.com')
        self.assertEqual(seen['login'][0], 'relay@example.com')
        self.assertNotIn('relay@example.com', json.dumps(fdb.load()))

        domain = fdb.email_domain(recipient)
        auth = {'Authentication-Results': 'mx.example.com; dmarc=pass header.from=' + domain}
        confirmed = self.raw_mail(recipient, 'Re: ' + selected['subject'], 'Your personal data has been deleted.', headers=auth)
        unrelated_reply = self.raw_mail(recipient, 'Re: ' + outsider['subject'], 'Unrelated reply.')
        Mailbox, calls = self.imap_server({ref: {b'1': confirmed}, outsider['ref']: {b'2': unrelated_reply}})
        config = {'FDB_IMAP_HOST': 'imap.example.com', 'FDB_IMAP_USER': 'mailbox@example.com',
                  'FDB_IMAP_PASS': 'app-password-for-test', 'FDB_IMAP_AUTHSERV_ID': 'mx.example.com', 'FDB_SMTP_PASS': 'unused-password'}
        with mock.patch.dict(os.environ, config):
            self.assertEqual([reply['ref'] for reply in fdb.inbox(state, connect=Mailbox)], [ref])
        self.assertIn(('login', 'mailbox@example.com', 'app-password-for-test'), calls)
        with mock.patch.object(fdb, 'fetch_listing', return_value=(410, 'gone', '')):
            self.assertEqual(fdb.verify_listings(state, scheduled=True)[0]['result'], 'not_visible')
        self.assertEqual(fdb.request_history(state, ref)['state'], 'done')
        fdb.save(state)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fdb.main(['pilot', '--pause']), 0)
        paused = fdb.load()
        self.assertEqual(paused['pilot'], {})
        self.assertEqual(fdb.unsent(paused), [])
        self.assertEqual(fdb.available_forms(paused), [])

    def test_cli_forms_supports_match(self):
        self.person('california')
        for key, name in (('form-a', 'Alpha Forms Inc'), ('form-b', 'Beta Lookup LLC'), ('form-c', 'Gamma Forms Ltd')):
            self.state['brokers'][key] = {'name': name, 'email': '', 'website': 'https://' + key + '.example.com'}
        fdb.save(self.state)
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            self.assertEqual(fdb.main(['forms', '--match', 'nobody']), 0)
        self.assertIn('matching "nobody"', shown.getvalue())
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            self.assertEqual(fdb.main(['forms', '--match', 'beta']), 0)
        self.assertIn('1 brokers insist on their own form', shown.getvalue())
        loaded = fdb.load()
        self.assertEqual([loaded['brokers'][r['broker']]['name'] for r in loaded['requests'].values()], ['Beta Lookup LLC'])
        page = Path(fdb.home(), 'outbox', 'forms.html').read_text(encoding='utf-8')
        self.assertIn('Beta Lookup LLC', page)
        self.assertNotIn('Alpha Forms Inc', page)
        self.assertNotIn('Gamma Forms Ltd', page)

    def test_cli_sent_all_records_and_reports_queued_follow_up_mail(self):
        request = self.sent_request('california')
        ref = request['ref']
        fdb.read_reply(self.state, ref, 'Please send a copy of your passport.')
        self.assertEqual([m['label'] for m in self.state['mail']], ['answer-wants_id'])
        fdb.save(self.state)
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            self.assertEqual(fdb.main(['sent', 'all']), 0)
        output = shown.getvalue()
        self.assertIn('Marked as sent: ' + ref + ' (answer-wants_id)', output)
        self.assertNotIn('nothing', output)
        reloaded = fdb.load()
        self.assertEqual(reloaded['mail'], [])
        self.assertTrue(any('Answer wants id sent.' in entry for entry in reloaded['requests'][ref]['log']))

    def test_mcp_mark_sent_all_records_queued_follow_up_mail_and_drafts(self):
        request = self.sent_request('california')
        ref = request['ref']
        draft = fdb.prepare(self.state, 1)[0]
        self.state['brokers']['form-a'] = {'name': 'Alpha Forms Inc', 'email': '', 'website': 'https://form-a.example.com'}
        form_req = fdb.prepare_forms(self.state, 1)[0]
        request['due_at'] = fdb.now() - 1
        fdb.chase(self.state)
        fdb.save(self.state)
        result = fdb.mcp_reply({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'fdb_mark_sent', 'arguments': {'refs': 'all'}}})['result']
        self.assertFalse(result['isError'])
        marked = json.loads(result['content'][0]['text'])['marked_sent']
        self.assertEqual(marked, [draft['ref'], ref + ' (reminder)'])
        after = fdb.load()
        self.assertEqual(after['mail'], [])
        self.assertEqual(after['requests'][draft['ref']]['state'], 'sent')
        self.assertEqual(after['requests'][form_req['ref']]['state'], 'draft')
        self.assertTrue(any('Reminder sent.' in entry for entry in after['requests'][ref]['log']))

    def test_nothing_personal_or_secret_is_in_the_repository(self):
        """Runs on every push. It knows nobody's name: it looks for the shapes that leaks take."""
        root, names = self.repository_files()
        self.assertIn('fuck_data_brokers.py', names)
        local_only = [name for name in names if name.split('/')[0] in ('outbox', '.fuck_data_brokers') or name.endswith(('state.json', '.eml', 'send.html', 'forms.html', 'update.txt', 'message.txt'))]
        self.assertEqual(local_only, [], 'files that hold a real person\'s details are never committed')
        shapes = {
            'a path on someone\'s computer': r'[A-Za-z]:\\{1,2}Users\\{1,2}[^\\\s<]|/(?:home|Users)/(?!runner/)[a-z][a-z0-9_.-]+/|\bOneDrive\b|\bAppData\b',
            'a private network address': r'\b(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b',
            'a key or token': r'gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|sk-[A-Za-z0-9_-]{24,}|AKIA[0-9A-Z]{16}|xox[abpr]-[A-Za-z0-9-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----',
            'a saved password': r'(?i)\b(?:FDB_SMTP_PASS|password|passwd|secret|api[_-]?key)\b\s*[:=]\s*["\'][^"\'\s]{8,}["\']',
        }
        allowed_mail = re.compile(r'@(?:[a-z0-9-]+\.)*example(?:\.(?:com|org|net))?$|@users\.noreply\.github\.com$')
        known_mail = {'cai.communications@cai.gouv.qc.ca', 'oaicintake@oaic.gov.au', 'ppa@justice.gov.il', 'contactenos@sic.gov.co','someone@gmail.com', 'avery@gmail.com'}
        found = []
        for name in names:
            if name.endswith(('.png', '.jpg', '.ico', '.gif')):
                continue
            text = (root / name).read_text(encoding='utf-8', errors='replace')
            if name == 'test_fuck_data_brokers.py':  # this test holds the shapes themselves, and an obvious fake password
                text = text.split('    def test_nothing_personal_or_secret_is_in_the_repository')[0].replace('app-password-for-test', '')
            for what, shape in shapes.items():
                for hit in re.finditer(shape, text):
                    found.append(name + ': ' + what + ': ' + hit.group(0)[:40])
            if name in ('brokers.json', 'more_brokers.json', 'platforms.json'):
                continue  # the companies' own published privacy contacts
            for address in set(re.findall(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}', text)):
                if not allowed_mail.search(address.lower()) and address.lower() not in known_mail:
                    found.append(name + ': an email address that is not a made-up one: ' + address)
            for phone in re.findall(r'\(\d{3}\)\s?\d{3}[-. ]\d{4}|\b\d{3}[-.]\d{3}[-.]\d{4}\b', text):
                found.append(name + ': a phone number: ' + phone)
        self.assertEqual(found, [])

    def test_the_leak_check_would_catch_a_leak(self):
        shapes = [r'[A-Za-z]:\\{1,2}Users\\{1,2}[^\\\s<]', r'[A-Za-z]:\\{1,2}Users\\{1,2}[^\\\s<]', r'/(?:home|Users)/(?!runner/)[a-z][a-z0-9_.-]+/', r'gh[pousr]_[A-Za-z0-9]{30,}', r'\(\d{3}\)\s?\d{3}[-. ]\d{4}']
        leaks = ['C:' + '\\' + 'Users' + '\\' + 'someone' + '\\' + 'file.txt', 'C:' + '\\\\' + 'Users' + '\\\\' + 'someone' + '\\\\' + 'file.txt', '/' + 'home' + '/someone/file', 'gh' + 'p_' + 'a' * 36, '(555) ' + '123-4567']
        for shape, leak in zip(shapes, leaks):
            self.assertRegex(leak, shape)
        for placeholder in ('C:' + '\\' + 'Users' + '\\' + '<you>', 'C:' + '\\\\' + 'Users' + '\\\\' + '<you>'):
            self.assertNotRegex(placeholder, shapes[0])

if __name__ == '__main__':
    unittest.main()
