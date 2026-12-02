import contextlib
import imaplib
import io
import smtplib
import ssl
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fdb_gui as gui
import fuck_data_brokers as core


class PilotControllerTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)
        self.controller = gui.PilotController(self.directory)
        cert = self.directory / 'bridge.pem'
        cert.touch()  # Network tests inject a transport instead of opening this file.
        self.alias = 'pilot@example.com'
        self.password = str(mock.sentinel.bridge_credential)
        self.settings = gui.BridgeSettings(user=self.alias, certificate=str(cert.resolve()))
        self.profile = {'name': 'Example Person', 'email': self.alias, 'city': '', 'region': '', 'country': '', 'place': 'eu'}

    def setup_profile(self):
        self.controller.save_setup(self.profile, self.settings)

    def setup_queue(self, count=2):
        self.setup_profile()

        def action(state):
            return [core.add_broker(state, f'Example Broker {i}', f'privacy@broker{i}.example.com') for i in range(count)]
        keys = self.controller.update(action)
        contacts = self.controller.contacts(self.controller.state(), keys)
        self.controller.approve(contacts)
        self.assertEqual(self.controller.prepare(), count)
        return keys

    def test_existing_cli_profile_and_gui_config_share_only_non_secret_data(self):
        with core.profile_at(self.directory):
            state = core.load()
            core.set_profile(state, **self.profile)
            core.save(state)
        self.assertEqual(self.controller.state()['profile']['email'], self.alias)
        self.assertEqual(self.controller.settings(), gui.BridgeSettings())
        self.setup_profile()
        self.assertEqual(self.controller.settings(), self.settings)
        self.assertNotIn(self.password, (self.directory / 'gui_settings.json').read_text(encoding='utf-8'))
        self.assertNotIn(self.password, (self.directory / 'state.json').read_text(encoding='utf-8'))

    def test_gui_cli_and_mcp_share_the_profile_lock(self):
        with core.profile_at(self.directory), core.profile_lock(), contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaisesRegex(core.Oops, 'busy'):
                self.setup_profile()
            with self.assertRaisesRegex(core.Oops, 'busy'):
                core.call_tool('fdb_status', {})
            self.assertEqual(core.main(['status']), 1)
            self.assertIn('profile is busy', output.getvalue())
        self.setup_profile()
        self.assertEqual(self.controller.state()['profile']['email'], self.alias)

    def test_connection_checks_separate_tls_errors_from_authentication(self):
        smtp = mock.MagicMock()
        smtp.__enter__.return_value = smtp
        smtp.starttls.side_effect = ssl.SSLCertVerificationError('certificate mismatch')
        imap = mock.MagicMock()
        imap.__enter__.return_value = imap
        imap_error = imaplib.IMAP4.error
        imap.login.side_effect = imap_error('no such user')
        context = ssl.create_default_context()
        with mock.patch.object(core.ssl, 'create_default_context', return_value=context) as tls, \
                mock.patch.object(core.smtplib, 'SMTP', return_value=smtp), \
                mock.patch.object(core.imaplib, 'IMAP4', return_value=imap) as client:
            client.error = imap_error
            results = self.controller.check_connections(self.alias, self.settings, self.password)
        smtp.login.assert_not_called()
        imap.select.assert_not_called()
        self.assertEqual(imap.method_calls[:2], [mock.call.starttls(ssl_context=context), mock.call.login(self.alias, self.password)])
        certificate = str(Path(self.settings.certificate).resolve())
        self.assertEqual(tls.call_args_list, [mock.call(cafile=certificate)] * 2)
        self.assertIn('certificado', results['smtp'])
        self.assertIn('recusou', results['imap'])

    def test_neutral_probe_matches_its_reply_and_never_creates_requests(self):
        self.setup_profile()
        recipient = 'second@example.com'
        state_file = self.directory / 'state.json'
        original = state_file.read_bytes()

        def accept(profile, items, password, callback, *, endpoint):
            self.assertEqual((profile['email'], password, endpoint.port), (self.alias, self.password, 1025))
            self.assertEqual(len(items), 1)
            item = items[0]
            self.assertEqual(item['to'], recipient)
            self.assertNotIn(self.profile['name'], item['body'])
            self.assertNotIn('GDPR', item['body'])
            callback(item)

        with mock.patch.object(core, 'smtp_send', side_effect=accept):
            probe = self.controller.send_test(self.alias, recipient, self.settings, self.password)
        box = mock.MagicMock()
        header = f'From: {recipient}\r\nSubject: Re: Teste Proton Bridge [{probe.token}]\r\n\r\n'.encode()
        other = f'From: someone@example.com\r\nSubject: Teste Proton Bridge [{probe.token}]\r\n\r\n'.encode()
        box.uid.side_effect = [('OK', [b'1 2']), ('OK', [(b'1', other), (b'2', header)])]
        with mock.patch.object(core, 'imap_session') as session:
            session.return_value.__enter__.return_value = box
            self.assertTrue(self.controller.find_test(probe, self.settings, self.password))
        self.assertEqual(box.uid.call_args_list, [mock.call('SEARCH', None, 'HEADER', 'Subject', '"' + probe.token + '"'),
                                                  mock.call('FETCH', b'1,2', '(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])')])
        self.assertEqual(state_file.read_bytes(), original)
        self.assertEqual(self.controller.state()['requests'], {})

    def test_form_submission_rechecks_approval_and_records_only_the_form(self):
        self.setup_profile()
        key = 'form-broker'
        url = 'https://form.example.com/privacy'
        self.controller.update(lambda state: state['brokers'].update({
            key: {'name': 'Example Form Broker', 'email': '', 'rights_url': url},
        }))
        self.controller.approve(self.controller.contacts(self.controller.state(), [key]))
        self.assertEqual(self.controller.prepare(), 1)
        ref = next(iter(self.controller.state()['requests']))
        self.assertEqual(self.controller.form(ref)[0], url)
        with self.assertRaises(core.Oops):
            self.controller.record_form(ref, 'https://old.example.com/privacy')
        self.controller.record_form(ref, url)
        evidence = core.request_history(self.controller.state(), ref)['evidence']
        self.assertEqual([(event['source'], event['to']) for event in evidence], [('form', url)])
        with self.assertRaises(core.Oops):
            self.controller.record_form(ref, url)

    def test_contact_and_draft_changes_invalidate_confirmation_and_limit_the_pilot(self):
        keys = self.setup_queue(5)
        preview = self.controller.preview(self.controller.state())
        self.assertEqual(len(preview), 5)
        before = self.controller.contacts(self.controller.state(), keys)
        key = keys[0]

        def change(state):
            state['brokers'][key]['email'] = 'updated@broker0.example.com'
            return core.add_broker(state, 'Another Example Broker', 'privacy@extra.example.com')
        extra = self.controller.update(change)
        with self.assertRaisesRegex(core.Oops, 'contactos mudaram'):
            self.controller.approve(before)
        with self.assertRaises(core.Oops):
            self.controller.approve(self.controller.contacts(self.controller.state(), keys + [extra]))
        self.assertEqual(set(self.controller.state()['pilot']), set(keys))
        self.assertEqual(len(self.controller.preview(self.controller.state())), 4)
        with mock.patch.object(core, 'smtp_send') as send:
            with self.assertRaisesRegex(core.Oops, 'fila mudou'):
                self.controller.send(preview, self.settings, self.password)
            send.assert_not_called()

    def test_partial_send_preserves_acceptance_and_review_can_be_resolved(self):
        self.setup_queue()
        preview = self.controller.preview(self.controller.state())
        first, second = [item['ref'] for item in preview]

        def interrupt(profile, items, password, accepted, *, endpoint):
            accepted(items[0])
            raise smtplib.SMTPServerDisconnected('connection closed')

        with mock.patch.object(core, 'smtp_send', side_effect=interrupt):
            with self.assertRaisesRegex(core.Oops, 'Check Sent'):
                self.controller.send(preview, self.settings, self.password)
        state = self.controller.state()
        self.assertEqual((state['requests'][first]['state'], state['requests'][second]['state']), ('sent', 'draft'))
        self.assertEqual([item['ref'] for item in self.controller.preview(state)], [second])
        result = self.controller.update(lambda state: core.read_reply(
            state, first, 'Your data has been deleted.', hold=('unauthenticated', 'Verify sender.')))
        self.assertEqual(self.controller.state()['requests'][first]['state'], 'sent')
        self.controller.update(lambda state: core.review_reply(state, first, result['review'], 'Your data has been deleted.'))
        history = core.request_history(self.controller.state(), first)
        self.assertEqual(history['state'], 'done')
        self.assertEqual(history['evidence'][1]['review'], 'reviewed')


if __name__ == '__main__':
    unittest.main()
