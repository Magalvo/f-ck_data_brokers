#!/usr/bin/env python3
"""f*ck_data_brokers

Data brokers collect your name, address and habits without asking, sell them to
strangers, and then act confused when you object. This tool makes them delete you.

One file. No dependencies. Everything stays on your computer.

    python fuck_data_brokers.py          manual mode: a menu, no AI needed
    python fuck_data_brokers.py mcp      let your AI drive it over MCP
    python fuck_data_brokers.py auto     the whole routine in one go; schedule it
    python fuck_data_brokers.py --help   every command

What it does:
  1. Gets the list of registered data brokers from official public registries.
  2. Writes each one a proper legal deletion and opt-out letter, in your name.
  3. When a broker insists on its web form, gives you the form and what to paste.
  4. Reads their replies and tells you what the excuse means and what to answer.
  5. Chases the ones that go quiet, and tells you where to complain.

What it never does: send your ID, send your street address, click their links,
get past a CAPTCHA for you, or believe a broker that says "we value your privacy".
"""
import argparse
import csv
import email
import email.policy
import email.utils
import getpass
import hashlib
import html
import http.client
import imaplib
import io
import ipaddress
import json
import os
import re
import secrets
import smtplib
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from email.message import EmailMessage
from html.parser import HTMLParser
from pathlib import Path

VERSION = '1.0.0'
DAY = 86400
REGISTRY_URL = 'https://cppa.ca.gov/data_broker_registry/registry.csv'

# ---------------------------------------------------------------- the law

# Where you live decides which law your letter quotes.
PLACES = {
    'california': ('California', 'ccpa'),
    'us_other': ('Another US state', 'us_other'),
    'quebec': ('Quebec', 'quebec'),
    'canada_other': ('Canada, outside Quebec', 'pipeda'),
    'eu': ('European Union, Norway, Iceland or Liechtenstein', 'gdpr'),  # the GDPR applies in all of the EEA
    'uk': ('United Kingdom', 'uk_gdpr'),
    'brazil': ('Brazil', 'lgpd'),
    'australia': ('Australia', 'au_privacy'),
    'switzerland': ('Switzerland', 'fadp'),
    'mexico': ('Mexico', 'lfpdppp'),
    'south_africa': ('South Africa', 'popia'),
    'japan': ('Japan', 'appi'),
    'chile': ('Chile', 'ley_19628'),  # Law 21.719 replaces it on 15 October 2027 (Law 21.855); read the new text then
    'argentina': ('Argentina', 'ley_25326'),
    'colombia': ('Colombia', 'ley_1581'),
    'ecuador': ('Ecuador', 'lopdp_ec'),
    'peru': ('Peru', 'ley_29733'),
    'uruguay': ('Uruguay', 'ley_18331'),
    'israel': ('Israel', 'il_privacy'),
    'other': ('Anywhere else', 'policy'),
}

# Days a broker gets before you chase it.
# For Brazil and for requests under a broker's own policy no law fixes the time; 30 days is how long this tool waits.
# Australia's APP 7.7 says "a reasonable period"; the OAIC's guidance says generally 30 days.
# Switzerland: FADP Article 25(7), in general 30 days. Mexico: twenty business days (LFPDPPP Articles 2 and 31); the tool waits 30.
# South Africa: "as soon as reasonably practicable" (POPIA section 24(2)). Japan: "without delay" (APPI Article 35(7)); the tool waits 30 for both.
# Chile: two business days (Law 19.628 Article 16); the letter says so, and the tool waits 30. Israel: 30 days for the written notice (section 17F(e)).
# Argentina and Uruguay: five business days; Peru: ten; Colombia: fifteen; Ecuador: fifteen days. The letters say so; the tool waits 30.
DEADLINE_DAYS = {'ccpa': 45, 'us_other': 45, 'pipeda': 30, 'quebec': 30, 'gdpr': 30, 'uk_gdpr': 30, 'lgpd': 30, 'au_privacy': 30, 'fadp': 30, 'lfpdppp': 30, 'popia': 30, 'appi': 30,
                 'ley_19628': 30, 'ley_25326': 30, 'ley_1581': 30, 'lopdp_ec': 30, 'ley_29733': 30, 'ley_18331': 30, 'il_privacy': 30, 'policy': 30}

LAW_NAME = {
    'ccpa': 'California Consumer Privacy Act deletion and opt-out request',
    'us_other': 'State privacy law deletion and opt-out request',
    'pipeda': 'PIPEDA withdrawal of consent and deletion request',
    'quebec': 'Quebec Law 25 cessation of dissemination request',
    'gdpr': 'GDPR Article 17 erasure and Article 21 objection',
    'uk_gdpr': 'UK GDPR Article 17 erasure and Article 21 objection',
    'lgpd': 'LGPD Article 18 elimination and objection request',
    'au_privacy': 'Privacy Act 1988 direct marketing opt-out and destruction request',
    'fadp': 'Swiss FADP objection, deletion and access request',
    'lfpdppp': 'LFPDPPP Article 24 cancellation request and withdrawal of consent',
    'popia': 'POPIA section 11 objection and section 24 deletion request',
    'appi': 'APPI request to stop third-party provision and delete (Articles 27 and 35)',
    'ley_19628': 'Chile Law 19.628 Article 12 elimination and blocking request',
    'ley_25326': 'Argentina Law 25,326 withdrawal from advertising databases and suppression request',
    'ley_1581': 'Colombia Law 1581 claim to revoke authorization and suppress data',
    'lopdp_ec': 'Ecuador LOPDP objection to direct marketing and deletion request',
    'ley_29733': 'Peru Law 29733 refusal of advertising use and suppression request',
    'ley_18331': 'Uruguay Law 18,331 withdrawal from advertising databases and suppression request',
    'il_privacy': 'Israel Protection of Privacy Law section 17F deletion demand',
    'policy': 'Deletion request under your privacy policy',
}

LAW_TEXT = {
    'ccpa': 'Under the California Consumer Privacy Act, Cal. Civ. Code section 1798.105, I request that you delete all personal information you hold about me and direct your service providers and contractors to do the same. Under section 1798.120 I also direct you not to sell or share my personal information. Please confirm within the time the law allows, and state the categories of information deleted or the specific reason any part of this request is declined.',
    'us_other': 'Under the privacy law of my state of residence and your own privacy policy, I request that you delete the personal information you hold about me and opt me out of the sale of personal information, targeted advertising and profiling. Please confirm the action taken or state the specific reason any part of this request is declined.',
    'pipeda': 'Under the Personal Information Protection and Electronic Documents Act (PIPEDA), I withdraw any consent to your collection, use and disclosure of my personal information (Schedule 1, Principle 4.3.8) and ask that it be destroyed, erased or made anonymous (Principle 4.5.3). Under Principle 4.9 I also ask you to confirm what personal information you hold about me and its source. Section 8 of PIPEDA requires a written response not later than thirty days after this request is received; a request that is not answered in that time is treated as refused.',
    'quebec': 'Under section 28.1 of Quebec\'s Act respecting the protection of personal information in the private sector, I request that you cease disseminating my personal information and de-index any hyperlink attached to my name that gives access to it. Under sections 28 and 30, I also request correction or deletion of the information and a written response within 30 days.',
    'gdpr': 'Under Article 17(1) of the General Data Protection Regulation, I request erasure of the personal data you hold about me, and under Article 21(1) and 21(2) I object to further processing, including for direct marketing. Article 12(3) requires a response without undue delay and in any event within one month; Article 17(2) requires you to inform other controllers to which you disclosed the data.',
    'uk_gdpr': 'Under Article 17(1) of the UK General Data Protection Regulation and the Data Protection Act 2018, I request erasure of the personal data you hold about me, and under Article 21 I object to further processing, including for direct marketing. A response is required within one month of receipt.',
    'lgpd': 'Under Article 18 of Brazil\'s General Data Protection Law (LGPD, Law No. 13,709/2018), I request the anonymization, blocking or elimination of my personal data that is unnecessary, excessive or processed in non-compliance with the Law (item IV), and the elimination of any personal data processed with my consent (item VI). I revoke any such consent (item IX). I also request information on the public and private entities with which you have shared my data (item VII). Under paragraph 2 of Article 18, I object to any processing carried out without my consent that does not comply with the Law. Under paragraph 4, if you cannot act on this at once, please reply stating that you are not the processing agent and naming that agent where possible, or giving the reasons of fact or law that prevent you.',
    'au_privacy': 'Under Australian Privacy Principle 7.6 in Schedule 1 of the Privacy Act 1988 (Cth), I request that you send me no direct marketing communications, that you not use or disclose my personal information to facilitate direct marketing by other organisations, and that you tell me the source of my personal information. APP 7.7 requires you to do this free of charge and within a reasonable period, which the Office of the Australian Information Commissioner generally treats as 30 days. I withdraw any consent I may have given to the collection, use or disclosure of my personal information, including its disclosure for a benefit, service or advantage (section 6D(4)). If, once this request takes effect, you no longer need my personal information for any purpose permitted by the Australian Privacy Principles, APP 11.2 requires you to take reasonable steps to destroy it or ensure it is de-identified; I ask you to do so and to confirm in writing. If you carry on business in Australia, the Act applies to you wherever you hold my information (section 5B).',
    'fadp': 'Under the Swiss Federal Act on Data Protection (FADP), I expressly object to any further processing of my personal data, including its disclosure to third parties and its use for marketing. Processing personal data against the express wishes of the person concerned breaches their personality rights (Article 30 paragraph 2 letter b), and Article 32 paragraph 2 allows such processing and disclosure to be prohibited and the data to be deleted. I ask you to delete my personal data, stop disclosing it, and tell those to whom you disclosed it (Article 32 paragraph 4). Under Article 25 I also ask what personal data you hold about me and where it came from; Article 25 paragraph 6 makes this free of charge, and paragraph 7 says it is in general provided within 30 days. The Act applies to circumstances that have an effect in Switzerland, even if they were initiated abroad (Article 3).',
    'lfpdppp': 'Under Article 24 of Mexico\'s Federal Law on the Protection of Personal Data Held by Private Parties (LFPDPPP), I request the cancellation of my personal data from your files, records and systems, and that you inform any third party to which you transmitted it, so that it cancels it too. I revoke any consent I gave to the processing of my personal data (Article 7). Article 31 requires you to communicate your decision within twenty business days of receiving this request and, if it is granted, to carry it out within the following fifteen business days; Article 34 makes this free of charge. If you need proof of my identity under Article 28, reply and say exactly what you need.',
    'popia': 'Under section 11(3)(b) of South Africa\'s Protection of Personal Information Act, 2013 (POPIA), I object to the processing of my personal information for purposes of direct marketing; once I object, section 11(4) says you may no longer process it. I withdraw any consent I gave to its processing (section 11(2)(b)). Under section 24(1) I request that you delete personal information about me that is irrelevant, excessive, out of date or obtained unlawfully, and destroy or delete any record of it that you are no longer authorised to retain; section 24(2) requires you to act as soon as reasonably practicable. If you require the prescribed form for this request, send it to me.',
    'appi': 'Under Japan\'s Act on the Protection of Personal Information (Act No. 57 of 2003), I request that you stop providing personal data that identifies me to any third party; if you provide it under Article 27, paragraph (2), you have undertaken to stop at my request. Under Article 35, paragraph (5), I also request that you cease to use and delete the personal data you hold about me, because its handling is likely to harm my rights and interests. Article 35, paragraph (7) requires you to tell me without delay what you have done or decided. If you have set a method for receiving requests under Article 37, tell me what it is.',
    'ley_19628': 'Under Article 12 of Chile\'s Law No. 19.628 on the protection of private life, I demand that you eliminate or block my personal data, because it is used for commercial communications and I do not wish to remain in your register, permanently. Under Article 3 I object to the use of my personal data for advertising, market research or opinion polls, and under Article 4 I revoke in writing any authorization I gave for its processing. Under Article 12 I also ask what data you hold about me, where it came from, for what purpose it is stored and to whom it is regularly transmitted. Article 12 makes this free of charge and requires you to tell anyone to whom you communicated the data that it was eliminated. Article 13 says these rights cannot be limited by any act or agreement. Article 16 gives you two business days to answer.',
    'il_privacy': 'Under section 17F(b) of Israel\'s Protection of Privacy Law, 5741-1981, I demand in writing that the personal data relating to me be deleted from your database, and under section 17F(c) that it not be delivered to any person or type of persons, permanently. Section 17F(d) requires you to act in accordance with these demands and notify me in writing that you did; under section 17F(e), if that notice does not reach me within 30 days of your receiving this demand, I may apply to the Magistrate\'s Court. Under section 13 I also ask for access to the personal data about me kept in your database, in English, as section 13(b) allows. If your main purpose is collecting personal data to provide it to others and your database holds more than 10,000 people, section 17B1(a)(2) requires you to have a data protection officer, who handles requests like this one (section 17B2(a)(4)).',
    'ley_25326': 'Under Article 27, paragraph 3 of Argentina\'s Personal Data Protection Law No. 25,326, I request the withdrawal or blocking of my name from your databases used for advertising, direct sale or similar activities; the Law lets me ask for this at any time. Under Article 16 I also request the suppression of my personal data from your database. Paragraph 2 of that article gives you at most five business days from receipt, and paragraph 4 requires you to notify the suppression, within five business days, to anyone to whom you transferred the data. Under Article 27 of Decree 1558/2001, tell me the name of whoever provided you with my information.',
    'ley_1581': 'Under Article 8, letter e) of Colombia\'s Statutory Law 1581 of 2012 and Article 9 of Decree 1377 of 2013, I revoke any authorization for the processing of my personal data and request its suppression; the Decree allows this at any time unless a legal or contractual duty requires me to remain in your database, and I know of none. This is a claim under Article 15 of the Law, which gives you at most fifteen business days from the day after you receive it to answer. Under Article 8, letters b) and c), I also ask for proof of the authorization you hold from me and for the use you have made of my data.',
    'lopdp_ec': 'Under Article 16, item 2 of Ecuador\'s Organic Law on Personal Data Protection, I object to the processing of my personal data for direct marketing, including profiling; that item lets me object at any time, and the data must then stop being processed for those purposes. Under Article 8 I revoke any consent I gave, and under Article 15, item 6, I request the deletion of my personal data, free of charge, within the fifteen days that article sets. Article 16 also requires an answer to this objection within fifteen days. Under Article 12, item 6, tell me where my data came from.',
    'ley_29733': 'Under Article 26.5 of the Regulation of Peru\'s Personal Data Protection Law No. 29733 (Supreme Decree 016-2024-JUS), I refuse, revoke and object to the processing of my personal data for advertising and commercial prospecting. That article gives me this right in all cases, requires a simple and free means for the request and an answer within ten business days, and says it may be no harder than giving consent. Under Article 13.7 of the Law I revoke any consent I gave, and under Article 21 I exercise my right to prevent my personal data from being supplied to others. Under Article 20 I also request the suppression of my personal data, and that you tell anyone to whom you transferred it.',
    'ley_18331': 'Under Article 21 of Uruguay\'s Personal Data Protection Law No. 18,331, I request the withdrawal or blocking of my data from your databases used for advertising, commercial prospecting, sale or similar activities; the article lets me ask for this at any time. Under Article 15 I also request the suppression of my personal data. That article gives you at most five business days from receipt to do it or to give your reasons, makes it free of charge, and requires you to notify anyone to whom you communicated the data within the fifth business day.',
    'policy': 'Under your privacy policy and any privacy law that applies where I live, I request that you delete the personal information you hold about me, stop publishing it, and confirm the action taken or the reason it is declined.',
}

# Where to complain when a broker refuses. Read from each regulator's own pages, November 2026.
REGULATOR = {
    'ccpa': ('the California Privacy Protection Agency', 'File at https://cppa.ca.gov/webapplications/complaint (anyone may complain; you do not need to live in California). The Attorney General also takes complaints: https://oag.ca.gov/contact/consumer-complaint-against-business-or-company'),
    'pipeda': ('the Office of the Privacy Commissioner of Canada', 'File at https://www.priv.gc.ca/en/report-a-concern/file-a-formal-privacy-complaint/file-a-complaint-about-a-business/ . They expect you to have tried the company first (you have). Complain within six months of the refusal. If the company is in Alberta or British Columbia and your information never left that province, the province\'s own Act applies instead and its commissioner takes the complaint once you have complained to the company: https://oipc.ab.ca/privacy-correction-complaint/ or https://www.oipc.bc.ca/forms/individuals/complaint-and-request-for-review/'),
    'quebec': ('the Commission d\'acces a l\'information du Quebec', 'Fill in the form at https://www.cai.gouv.qc.ca/uploads/pdfs/CAI_FO_Plainte_Citoyen.pdf and email it to cai.communications@cai.gouv.qc.ca .'),
    'uk_gdpr': ('the Information Commissioner\'s Office', 'The ICO asks for a copy of the data protection complaint you made to the company, so first email the company a short message headed "Data protection complaint" that says what it did wrong and what you want; it has 30 days to acknowledge it. Then file at https://ico.org.uk/make-a-complaint/data-protection-complaints/ , ideally within three months of the company\'s response, and attach your original request, your complaint and its replies.'),
    'gdpr': ('your national data protection authority', 'GDPR Article 77 gives you the right to complain to the data protection authority of the country where you live or work. Every authority and its contact details are listed at https://www.edpb.europa.eu/about-edpb/about-edpb/members_en'),
    'lgpd': ('the Autoridade Nacional de Proteção de Dados (ANPD)', 'Read https://www.gov.br/anpd/pt-br/canais_atendimento/cidadao-titular-de-dados/denuncia-peticao-de-titular-referente-lgpd . A petition has to name you and include proof that you asked the company first; your letter is that proof. It is filed with a gov.br login. The ANPD says it usually does not reply to each person.'),
    'au_privacy': ('the Office of the Australian Information Commissioner (OAIC)', 'Complain to the company first (your letter is that complaint) and give it 30 days to respond. Then lodge a written complaint at https://www.oaic.gov.au/privacy/privacy-complaints/lodge-a-privacy-complaint-with-us . Name the company, say what happened and when, attach your request and their replies, and say what outcome you want. If the online form does not work, email the downloadable form to oaicintake@oaic.gov.au .'),
    'fadp': ('the Federal Data Protection and Information Commissioner (FDPIC)', 'Report it with the form for data subjects at https://www.edoeb.admin.ch/en/report-form-data-subjects once the company has not answered within a month, or answered incompletely and did not fix it when you said so. Do not send a copy of your ID. The FDPIC may remind the company of its duties or open an investigation (Article 49) and tells you what it did. It does not decide your own claim: that goes to a civil court (Article 32), and the FDPIC says court fees are waived there.'),
    'lfpdppp': ('the Secretaría Anticorrupción y Buen Gobierno', 'Under Articles 40 and 41 of the LFPDPPP you file a "solicitud de protección de datos" with the Secretaría within fifteen business days of the company\'s answer or, if it never answered, once its twenty business days have passed. It may be written freely: give your name, an address for notices, the company and what it did, and attach your request and any answer. The Secretaría is at https://www.gob.mx/buengobierno ; no online form for this was found there in November 2026.'),
    'popia': ('the Information Regulator', 'Register on its eService Portal and lodge the complaint there: https://eservices.inforegulator.org.za/complaints/default.aspx . Its complaints page lists a failure to respond to a POPIA rights request, such as deletion or objection, as something you can report: https://inforegulator.org.za/complaints/ . A complaint must be in writing (section 75); attach your request and any reply.'),
    'appi': ('the Personal Information Protection Commission (PPC)', 'Its consultation line takes complaints about how a business handles personal information, by phone and in Japanese, and gives advice from its guidelines; it does not rule on whether the law was broken: https://www.ppc.go.jp/personalinfo/pipldial/ . Under Article 39 you may sue once two weeks have passed since your request arrived, or at once if it was refused.'),
    'ley_19628': ('the civil court of your domicile', 'Chile has no data protection authority taking complaints until Law 21.719 takes effect on 15 October 2027. Until then, Article 16 of Law 19.628 lets you ask the civil judge (juez de letras en lo civil) of the company\'s domicile to protect your rights when it has not answered within two business days or has refused. The claim states the breach and the facts and attaches your request and any reply. It is filed where the company is domiciled, so it needs a company based in Chile.'),
    'il_privacy': ('the Privacy Protection Authority', 'Email the complaint to ppa@justice.gov.il or use the online form linked from https://www.gov.il/en/pages/public_inquiries_ilita . Attach your request and any reply. The Authority chooses which complaints to pursue and does not help with lawsuits. Separately, section 17F(e) lets you apply to the Magistrate\'s Court once 30 days pass without the written notice the company owes you; a lawsuit under the Law must be filed within two years.'),
    'ley_25326': ('the Agencia de Acceso a la Información Pública (AAIP)', 'If the company has not acted within five business days, or answered insufficiently, file a "Denuncia por incumplimiento Ley de Protección de Datos Personales" with the AAIP, free of charge: online through Trámites a Distancia with an AFIP clave fiscal of level 2 or higher, or on paper with a copy of your DNI. Attach your request showing that the company received it, and anything it sent back: https://www.argentina.gob.ar/denunciar-incumplimientos-de-la-ley-de-proteccion-de-datos-personales . You can also go to court with a habeas data action (Article 16, paragraph 3).'),
    'ley_1581': ('the Superintendencia de Industria y Comercio (SIC)', 'Article 16 of Law 1581 lets you complain to the SIC once the company has had your claim; your letter is that claim, and the SIC says to complain when the answer is negative or has not come within fifteen business days. Email the complaint to contactenos@sic.gov.co with the subject "Queja por Protección de Datos Personales Ley Estatutaria 1581 de 2012": say what happened and what you want, cite Law 1581 of 2012, and attach your request and any reply. You can also file it on paper at Carrera 13 No 27-00, piso 1, Bogotá, or at any SIC service point.'),
    'lopdp_ec': ('the Superintendencia de Protección de Datos Personales (SPDP)', 'If the company does not answer, or refuses, Article 64 lets you file an administrative claim with the SPDP. Use its complaint form, signed with an electronic signature that FirmaEC can verify, or file it on paper at its offices: https://servicios.spdp.gob.ec/denuncia . Identify the company, say what you are complaining about, and attach your request and any reply. Filing does not by itself start a sanction procedure.'),
    'ley_29733': ('the Autoridad Nacional de Protección de Datos Personales (ANPD)', 'If the company does not act within ten business days, or refuses, Article 24 of the Law lets you file a claim with the ANPD, with a copy of your request and of any answer: https://www.gob.pe/9269-iniciar-procedimiento-para-el-ejercicio-de-derechos-de-acceso-rectificacion-cancelacion-y-oposicion . It can also be filed at the Ministry of Justice front desk, Scipión Llona 350, Miraflores. For a claim about suppression, the Regulation asks that the request carried a copy of your DNI or a digital signature (Article 63), and the letter does not include one. The courts also take a habeas data action (Article 24).'),
    'ley_18331': ('the Unidad Reguladora y de Control de Datos Personales (URCDP)', 'File a complaint online with a gub.uy account or another digital identity, or in person after booking an appointment: https://www.gub.uy/tramites/denuncias-unidad-reguladora-control-datos-personales-urcdp . Give your name and postal address, the company and its address, and what happened, and attach your request and any reply. If the company has not acted within five business days, Article 15 also opens a habeas data action in court (Article 37).'),
    'us_other': ('your state attorney general', 'Most US state privacy laws are enforced by the state attorney general. Search for your state attorney general\'s consumer complaint form.'),
    'policy': ('', 'No privacy law backs this request, so there is no regulator to complain to. The broker was asked nicely and said no. Classy.'),
}

NOTICE_DAYS = 7

# ---------------------------------------------------------------- storage


PROFILE_DIRECTORY = ContextVar('profile_directory', default=None)


@contextmanager
def profile_at(directory):
    token = PROFILE_DIRECTORY.set(directory)
    try:
        yield
    finally:
        PROFILE_DIRECTORY.reset(token)


def home():
    path = Path(PROFILE_DIRECTORY.get() or os.environ.get('FDB_HOME') or Path.home() / '.fuck_data_brokers')
    path.mkdir(parents=True, exist_ok=True)
    return path


@contextmanager
def profile_lock():
    with (home() / '.state.lock').open('a+b') as lock:
        try:
            if os.name == 'nt':
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as problem:
            raise Oops('This profile is busy in another operation. Try again when it finishes.') from problem
        yield  # closing the file also releases the lock after an error or process exit


def load():
    file = home() / 'state.json'
    if not file.exists():
        return {'profile': None, 'brokers': {}, 'requests': {}}
    state = json.loads(file.read_text(encoding='utf-8'))
    # Older files used a reminder timestamp even while the reminder form was pending.
    for request in state['requests'].values():
        if form_waiting(request) and request.get('reminded') and 'form_reminder' not in request:
            request['form_reminder'] = True
            request.pop('reminded')
    if 'mail' in state:
        state['mail'] = [item for item in state['mail'] if followup_waiting(state, item)]
    return state


def save(state):
    file = home() / 'state.json'
    temp = file.with_suffix('.tmp')
    temp.write_text(json.dumps(state, indent=1, ensure_ascii=False), encoding='utf-8')
    os.replace(temp, file)
    try:
        os.chmod(file, 0o600)
    except OSError:
        pass
    refresh_pages(state)


def refresh_pages(state):
    """A page that was written once is written again whenever what it shows changes, so it never offers a letter
    that already went out, or one with details you have since changed."""
    if state.get('profile'):
        for name, write in (('send.html', write_send_page), ('forms.html', write_forms_page)):
            if (home() / 'outbox' / name).exists():
                write(state)


def now():
    return int(time.time())


def day(stamp):
    return time.strftime('%Y-%m-%d', time.gmtime(stamp))


class Oops(Exception):
    """Something you can fix. Shown as a plain message."""


# ---------------------------------------------------------------- you


def set_profile(state, name, email, city, region, country, place, email2=''):
    name, email, email2 = ' '.join(str(name).split()), str(email).strip(), str(email2 or '').strip()
    checks = [(len(name.split()) >= 2, 'Use your full legal name, first and last. Brokers file you under it.'), (all(re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', address) for address in (email, email2 or email)), 'That does not look like an email address.'),
              (email2.lower() != email.lower(), 'The other email has to be different from the first one.'), (place in PLACES, 'Where you live must be one of: ' + ', '.join(PLACES))]
    if not all(fine for fine, _ in checks):
        raise Oops(next(why for fine, why in checks if not fine))
    state['profile'] = {'name': name, 'email': email, **({'email2': email2} if email2 else {}), 'city': str(city).strip(), 'region': str(region).strip(), 'country': str(country).strip(), 'place': place}
    return state['profile']


def own_emails(profile):
    return [address for address in (profile.get('email'), profile.get('email2')) if address]


DROP_TIP = ('You live in California, so use the state\'s own free service as well: DROP, at https://privacy.ca.gov/drop/ . One request there reaches every data broker '
            'registered in California, and they have to check it again at least every 45 days. It asks for your name, date of birth and ZIP code. '
            'This tool still covers brokers registered elsewhere, and it reads and answers what brokers write back.')


MORE = [(('california',), DROP_TIP),  # more than brokers: each step is free, and each line was read on the official page it links to
        (('california',), 'Turn on Global Privacy Control in your browser; Brave, DuckDuckGo and Firefox have it built in. California says covered businesses must honour it as your request not to sell or share your data. https://oag.ca.gov/privacy/ccpa/gpc'),
        (('california', 'us_other'), 'Stop sales calls: the National Do Not Call Registry is free and never expires. Register online, or by phone from the number you want listed. It does not stop scammers. https://consumer.ftc.gov/articles/national-do-not-call-registry-faqs'),
        (('california', 'us_other'), 'Freeze your credit: free at Equifax, Experian and TransUnion, each one separately. Nobody can open a new credit account in your name until you lift it. https://consumer.ftc.gov/articles/credit-freezes-and-fraud-alerts'),
        (('california', 'us_other'), 'Identity stolen? Report it to the FTC and get a free recovery plan with the letters already filled in. https://consumer.ftc.gov/articles/what-know-about-identity-theft'),
        (('quebec', 'canada_other'), 'Stop sales calls: the National Do Not Call List is free and your number stays on it permanently. Telemarketers get 31 days to comply; charities, political parties and pollsters are exempt. https://lnnte-dncl.gc.ca/en'),
        (('quebec', 'canada_other'), 'See what the credit bureaus hold on you: the report is free from both Equifax and TransUnion. https://www.canada.ca/en/financial-consumer-agency/services/credit-reports-score/order-credit-report.html'),
        (('uk',), 'Stop sales calls: register your landline or mobile with the Telephone Preference Service, free of charge. https://ico.org.uk/for-the-public/nuisance-calls/'),
        (('uk',), 'Stop addressed marketing mail: the Mailing Preference Service is free and takes up to three months to work fully. It does not cover mail to "The Occupier". https://www.mpsonline.org.uk/'),
        (('australia',), 'Stop telemarketing calls: register your personal phone, mobile or fax number on the Do Not Call Register. It is free, and telemarketers have 30 days to stop. Registered charities may still call, and it does not stop scams or SMS marketing. https://www.donotcall.gov.au/consumers/faqs-for-consumers/'),
        (('australia',), 'See what the credit reporting bodies hold on you: each must give you your credit report free once every 3 months. https://www.oaic.gov.au/privacy/your-privacy-rights/credit-reporting/access-your-credit-report'),
        (('australia',), 'Victim of fraud, or likely to be? Ask a credit reporting body to ban your credit report. The ban lasts 21 days and can be extended. https://www.oaic.gov.au/privacy/your-privacy-rights/credit-reporting/fraud-and-your-credit-report'),
        (('australia',), 'Identity stolen? IDCARE, the national identity and cyber support service, helps individuals free of charge. https://www.idcare.org/'),
        (('eu',), 'Any organisation, not only a broker, has one month to answer a deletion request (two more for a complex one) and cannot charge for an ordinary one. No answer? Complain to your data protection authority: https://www.edpb.europa.eu/about-edpb/about-edpb/members_en')]


def more(state):
    return [text for places, text in MORE if need_profile(state)['place'] in places]


def need_profile(state):
    if not state.get('profile'):
        raise Oops('Tell me who you are first: run "setup".')
    return state['profile']


def law_of(state):
    return PLACES[need_profile(state)['place']][1]


# ---------------------------------------------------------------- the brokers


def clean_email(value):
    found = re.search(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}', str(value or ''))
    return found.group(0).lower() if found else ''


def email_domain(address):
    found = clean_email(address)
    return found.rsplit('@', 1)[1] if '@' in found else ''


def rows_of(text):
    """Split a registry CSV into its rows and a way to find a column by its heading."""
    rows = list(csv.reader(io.StringIO(text.lstrip('\ufeff'))))
    if not rows:
        raise Oops('The registry file is empty.')
    header = [' '.join(h.lower().split()) for h in rows[0]]

    def column(test):
        for index, title in enumerate(header):
            if test(title):
                return index
        raise Oops('The registry changed its columns. Nothing was imported.')

    return rows[1:], column


def cell(row, index):
    return row[index].strip() if index < len(row) else ''


def reader(prefix, source, good, columns, rights_of):
    """One reader for every registry. Nothing is invented: a row without a proper number and a name is skipped.
    `columns` finds the number, name, email, website and rights headings, in that order."""
    def read(text):
        rows, column = rows_of(text)
        at, brokers = [column(test) for test in columns], {}
        for row in rows:
            number, name, mail, site, rights = (cell(row, index) for index in at)
            if good(number) and name.split():
                brokers[prefix + number.lower()] = {'name': ' '.join(name.split())[:200], 'email': clean_email(mail), 'website': site[:300], 'rights_url': rights_of(rights, site[:300]), 'source': source}
        return brokers
    return read


def page_or_site(rights, site):
    return rights[:300] if web_address(rights[:300]) else site


read_registry = reader('ca-', 'california registry', str.isdigit, [lambda h: h.startswith('broker id'), lambda h: h.startswith('data broker name'), lambda h: 'primary contact email' in h,
                       lambda h: h.startswith('data broker primary website') and 'exercise' not in h, lambda h: 'how consumers can exercise' in h], lambda rights, site: rights.split()[0][:300] if rights else '')
read_oregon = reader('or-', 'oregon registry', re.compile(r'[A-Za-z]+-\d+').fullmatch, ['license no.'.__eq__, 'facility name'.__eq__, 'opt out email'.__eq__, 'opt out website'.__eq__, 'opt out other methods'.__eq__], page_or_site)
read_texas = reader('tx-', 'texas registry', str.isdigit, ['registration number'.__eq__, 'full legal name'.__eq__, 'data broker email address'.__eq__, 'website'.__eq__, 'consumer rights link'.__eq__], page_or_site)


# Every place the list comes from. Each is an official public registry: a company is on this list because a
# government record says it is a data broker, never because a program guessed. Earlier sources win when the same
# company is registered in more than one place. To add a registry, add a reader above and one line here.
#
# "url" is set only where the registry's website allows programs to fetch the file. Oregon's website asks
# programs not to fetch from it, and Texas offers its list only as a download from a web page, so a person
# downloads those two from the official page and runs:  update-list --from or=file.csv --from tx=file.csv
SOURCES = [
    {'key': 'ca', 'name': 'California Privacy Protection Agency data broker registry', 'page': 'https://cppa.ca.gov/data_broker_registry/', 'url': REGISTRY_URL, 'read': read_registry, 'least': 100},
    {'key': 'or', 'name': 'Oregon Division of Financial Regulation data broker registry', 'page': 'https://dfr.oregon.gov/business/licensing/data-broker-registry', 'url': '', 'read': read_oregon, 'least': 50},
    {'key': 'tx', 'name': 'Texas Secretary of State data broker registry', 'page': 'https://www.sos.state.tx.us/statdoc/data-brokers.shtml', 'url': '', 'read': read_texas, 'least': 50},
]
REGISTRY_CREDIT = 'Broker list: ' + '; '.join(source['name'] for source in SOURCES) + '.'
BUNDLED_LIST = Path(__file__).resolve().parent / 'brokers.json'
MORE_LIST, APPS_LIST = Path(__file__).resolve().parent / 'more_brokers.json', Path(__file__).resolve().parent / 'platforms.json'


def name_key(name):
    """A company name boiled down, so "Acme Data, Inc." and "ACME DATA LLC" are seen as the same company."""
    text = re.sub(r'\bd/?b/?a\b.*$', '', str(name).lower())
    text = re.sub(r'[^a-z0-9 ]', ' ', text)
    text = re.sub(r'\b(?:inc|incorporated|llc|corp|corporation|co|company|ltd|limited|lp|llp|plc|gmbh|bv|the)\b', ' ', text)
    return ' '.join(text.split())


def fetch(url, known=None):
    """Download a registry politely: say who is asking, and tell the server what we already have so an
    unchanged file costs it nothing. Returns (None, known) when the file has not changed."""
    headers = {'Accept': 'text/csv,*/*', 'User-Agent': 'fuck_data_brokers/' + VERSION + ' (public registry list updater)'}
    for field, header in (('etag', 'If-None-Match'), ('last_modified', 'If-Modified-Since')):
        if known and known.get(field):
            headers[header] = known[field]
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as response:  # nosec B310
            text = response.read(16 * 1024 * 1024).decode('utf-8', 'replace')
            return text, {'etag': response.headers.get('ETag') or '', 'last_modified': response.headers.get('Last-Modified') or ''}
    except urllib.error.HTTPError as problem:
        if problem.code == 304:
            return None, known
        raise


def read_more():
    """Companies on no registry. A reported broker needs a name, a way to reach it, and evidence. A platform (its key
    starts with "app-") is a company you may hold an account with; what is listed was read on its own pages, linked as evidence. One that holds people of one place says so in "only"; nobody living elsewhere writes to it."""
    brokers = {}
    for file, group, prefix, source in ((MORE_LIST, 'brokers', 'more-', 'reported, with evidence'), (APPS_LIST, 'platforms', 'app-', 'platform, read on its own pages')):
        for entry in json.loads(file.read_text(encoding='utf-8')).get(group, []) if file.exists() else []:
            name, email = ' '.join(str(entry.get('name', '')).split()), clean_email(entry.get('email'))
            if name_key(name) and (email or web_address(entry.get('rights_url')) or web_address(entry.get('website'))) and web_address(entry.get('evidence')):
                brokers[prefix + name_key(name).replace(' ', '-')] = {'name': name[:200], 'email': email, 'website': str(entry.get('website') or '')[:300], 'rights_url': str(entry.get('rights_url') or '')[:300], 'source': source,
                                                                    **{k: web_address(entry.get(k)) for k in ('delete_url', 'export_url') if web_address(entry.get(k))}, **({'only': sorted(set(entry['only']) & set(PLACES))} if entry.get('only') else {})}
    return brokers


def gather(old=None, fetcher=None, conditional=True, files=None):
    """Build the list from every source. A source that fails, or comes back nearly empty, keeps what it had
    last time, so one broken registry never empties the list. `files` gives a downloaded file for a source
    that is refreshed by hand. Returns the list and what went wrong."""
    old, fetcher, files = old or {}, fetcher or fetch, files or {}
    old_brokers, old_sources = old.get('brokers') or {}, old.get('sources') or {}
    brokers, sources, problems = {}, {}, []
    for source in SOURCES:
        key = source['key']
        kept = {k: dict(v) for k, v in old_brokers.items() if k.startswith(key + '-')}
        known = old_sources.get(key) or {}
        seen, captured = known, known.get('captured', '')
        try:
            if key in files:
                found, captured = source['read'](Path(files[key]).read_text(encoding='utf-8-sig', errors='replace')), day(now())
            elif source['url']:
                text, seen = fetcher(source['url'], known if conditional and kept else None)
                found = kept if text is None else source['read'](text)
            else:
                found = kept  # refreshed by hand; nothing is fetched
            if found is not kept and len(found) < source['least']:
                raise Oops('it returned only ' + str(len(found)) + ' brokers')
        except Exception as problem:
            problems.append(source['name'] + ': ' + (str(problem) or type(problem).__name__)[:160])
            found, seen, captured = kept, known, known.get('captured', '')
        brokers.update(found)
        sources[key] = {'name': source['name'], 'page': source['page'], 'url': source['url'], 'brokers': len(found),
                        'etag': (seen or {}).get('etag', ''), 'last_modified': (seen or {}).get('last_modified', ''), 'captured': captured}
    brokers.update(read_more())
    # The same company registered in two places is written to once. The first source to list it keeps it.
    order, first, aliases = [source['key'] for source in SOURCES] + ['more'], {}, corrections().get('same', {})
    for key in sorted(brokers, key=lambda k: (order.index(k.split('-')[0]) if k.split('-')[0] in order else len(order), k)):
        broker = brokers[key]
        broker.pop('same_as', None)
        name = name_key(broker['name']) or key
        same = first.setdefault(name, key)
        # A registry's typo can hide the same company from the name match; "same" in more_brokers.json says so by hand.
        alias = str((aliases.get(key) or {}).get('as', ''))
        if alias in brokers and alias != key and not brokers[alias].get('same_as'):
            same = alias
            first[name] = alias if first[name] == key else first[name]  # later entries with this name point at the company, not at this copy
        if same != key:
            broker['same_as'] = same
    return {'brokers': brokers, 'sources': sources}, problems


def corrections():
    """What people found when a registry was wrong, kept in more_brokers.json: "dead", "found" and "same"."""
    return json.loads(MORE_LIST.read_text(encoding='utf-8')) if MORE_LIST.exists() else {}


def usable(brokers):
    """One entry per company. An address in "dead" (more_brokers.json) cannot receive mail, or answers that it is not read
    for privacy requests: the company keeps the address another registry lists for it, or none, and then its form is the way in.
    A company left with no address takes the one in "found", read on its own pages; a registry address that works always wins.
    A "found" with a page and no address is a company that takes requests only there: its form is the way in.
    A registrant in "left_out" is not written to: it has closed, or its own pages show a business that does not trade people's data."""
    fixes = corrections()
    dead, found = {a.lower() for a in fixes.get('dead', {})}, fixes.get('found', {})
    alive = lambda key: next((b['email'] for b in brokers.values() if b.get('same_as') == key and b.get('email', '').lower() not in dead), '')
    out = {key: {k: alive(key) if k == 'email' and str(v).lower() in dead else v for k, v in broker.items() if k != 'same_as'} for key, broker in brokers.items() if not broker.get('same_as') and key not in fixes.get('left_out', {})}
    for key, fix in found.items():
        email, page = clean_email(fix.get('email')), web_address(fix.get('rights_url'))
        if key in out and not out[key].get('email') and (email or page) and email not in dead:
            out[key].update(**({'email': email} if email else {}), **({'rights_url': page} if page else {}))
    return out


def write_list(file, files=None):
    """Used by the scheduled GitHub Action: rebuild brokers.json from every source and say what changed."""
    target = Path(file)
    old = json.loads(target.read_text(encoding='utf-8')) if target.exists() else {}
    new, problems = gather(old, files=files)
    if not new['brokers']:
        raise Oops('No source could be reached and there is no earlier list. Nothing was written.')
    before, after = usable(old.get('brokers') or {}), usable(new['brokers'])
    added, gone = (sorted(b[key]['name'] + ' (a platform, not a broker)' * key.startswith('app-') for key in b if key not in a) for a, b in ((before, after), (after, before)))
    with open(target, 'w', encoding='utf-8', newline='\n') as out:  # the same bytes on every system, so the file only changes when a registry does
        out.write(json.dumps({'credit': REGISTRY_CREDIT, **new}, indent=1, ensure_ascii=False, sort_keys=True) + '\n')
    line = 'Broker list: ' + str(len(after)) + ' brokers'
    if added or gone:
        line += ', ' + str(len(added)) + ' new, ' + str(len(gone)) + ' gone'
    return {'brokers': len(after), 'with_email': sum(1 for b in after.values() if b['email']), 'listed_twice': len(new['brokers']) - len(after),
            'new': added, 'gone': gone, 'problems': problems, 'line': line}


def import_registry(state, text=None):
    """With text: read one California registry file (used by the tests). Without: fetch every source."""
    if text is None:
        return load_brokers(state)
    found = read_registry(text)
    if len(found) < 20:
        raise Oops('The registry returned almost nothing, so nothing was imported.')
    return take(state, found)


def take(state, found):
    added = sum(1 for key in found if key not in state['brokers'])
    for key, broker in found.items():
        state['brokers'][key] = {**state['brokers'].get(key, {}), **broker}
    # A company the list now reaches only through its own page gets each first letter still waiting for it as a form sheet,
    # so no letter is left addressed to nobody.
    for request in state['requests'].values():
        broker = found.get(request['broker'])
        if broker and not broker['email'] and form_url(broker) and request['state'] == 'draft' and request.get('via') != 'form':
            request.pop('draft', None)
            request.update(via='form', form_reminder=False, subject=LAW_NAME[request['law']] + ' [' + request['ref'] + ']', body=form_text(need_profile(state), request['law'], request['ref']))
            log(request, 'The list now gives only their form: written as a form sheet.')
    return {'in_registry': len(found), 'new': added, 'with_email': sum(1 for b in found.values() if b['email'])}


def load_brokers(state):
    """Get the broker list: live from every registry, with the copy shipped with this tool standing in for any
    registry that cannot be reached."""
    shipped = json.loads(BUNDLED_LIST.read_text(encoding='utf-8')) if BUNDLED_LIST.exists() else {}
    data, problems = gather(shipped, conditional=False)
    found = usable(data['brokers'])
    if not found:
        raise Oops('Could not reach any registry and there is no bundled list. Check your connection and try again.')
    live = [source for source in SOURCES if source['url']]
    where = 'the live registry and the list shipped with this tool' if len(problems) < len(live) else 'the list shipped with this tool'
    taken = take(state, found)
    gone = {key: broker.get('same_as', '') for key, broker in data['brokers'].items() if broker.get('same_as')}
    gone.update({key: '' for key in corrections().get('left_out', {}) if key not in gone})
    return {**taken, 'dropped': forget(state, gone), 'from': where}


def forget(state, gone):
    """A company found to be one already listed, or left out on purpose, after your copy of the list was made leaves
    your copy too, so it is not written to twice. A letter for it not yet sent is thrown away. One that already went out
    keeps the broker's record, for its replies, and marks the company it is one with as asked."""
    dropped = 0
    for key, same in sorted(gone.items()):
        if key not in state['brokers']:
            continue
        for ref in [ref for ref, r in state['requests'].items() if r['broker'] == key and r['state'] == 'draft' and not r['sent_at']]:
            del state['requests'][ref]
        if any(r['broker'] == key for r in state['requests'].values()):
            if same:
                state['brokers'][key]['same_as'] = same
        else:
            del state['brokers'][key]
            dropped += 1
    return dropped


def add_broker(state, name, email, website=''):
    name, email = ' '.join(str(name).split()), clean_email(email)
    if not name or not email:
        raise Oops('A broker needs a name and a privacy email address.')
    key = 'me-' + secrets.token_hex(4)
    state['brokers'][key] = {'name': name, 'email': email, 'website': str(website).strip(), 'rights_url': '', 'source': 'added by you'}
    return key


PILOT_LIMIT = 5


def pilot_destination(broker, channel):
    return form_url(broker) if channel == 'form' else broker.get('email', '').lower()


def pilot_allows(state, key, channel=None):
    if 'pilot' not in state:
        return True
    approved = state['pilot'].get(key)
    if approved is None or key in state.get('skip', []):
        return False
    broker = state['brokers'].get(key)
    if not broker or (state.get('profile') and state['profile']['place'] not in broker.get('only', PLACES)):
        return False
    if channel is None:
        return True
    destination = pilot_destination(broker, channel)
    return bool(destination) and destination == approved[channel]


def configure_pilot(state, keys):
    keys = list(dict.fromkeys(keys))
    if len(keys) > PILOT_LIMIT:
        raise Oops('Select at most ' + str(PILOT_LIMIT) + ' brokers for the pilot.')
    selected = {}
    profile = state.get('profile')
    for key in keys:
        broker = state['brokers'].get(key)
        if not broker or key.startswith('app-') or broker.get('same_as'):
            raise Oops('Choose a broker ID from "find": ' + key)
        if key in state.get('skip', []) or (profile and profile['place'] not in broker.get('only', PLACES)):
            raise Oops('This broker is skipped or unavailable for your location: ' + key)
        contact = {channel: pilot_destination(broker, channel) for channel in ('email', 'form')}
        if not any(contact.values()):
            raise Oops('The broker has no privacy contact to approve: ' + key)
        selected[key] = contact
    state['pilot'] = selected


def pilot_report(state):
    selected = state.get('pilot', {})
    return {'active': 'pilot' in state, 'brokers': [
        {'id': key, 'name': state['brokers'].get(key, {}).get('name', key), 'approved': contact,
         'current': {channel: pilot_destination(state['brokers'].get(key, {}), channel) for channel in ('email', 'form')},
         'requests': [{'ref': request['ref'], 'state': request['state']} for request in state['requests'].values() if request['broker'] == key]}
        for key, contact in selected.items()],
        'email_queue': [{key: item[key] for key in ('ref', 'to', 'subject', 'label')} for item in unsent(state)] if 'pilot' in state else []}


# ---------------------------------------------------------------- the letters


def details(profile):
    return ['  Full legal name: ' + profile['name'], '  Email address: ' + profile['email']] + ['  Other email address: ' + profile.get('email2', '')] * ('email2' in profile) + ['  City and region (no street address): ' + where(profile)] * bool(where(profile))


def where(profile):
    return ', '.join(part for part in (profile['city'], profile['region'], profile['country']) if part)


BROKER_ASK = 'I am not pointing to one listing. Please locate only records matching me and the details below; do not affect people who share my name. Delete matching personal information, opt me out of its sale or sharing, and keep only the minimum suppression record needed to prevent re-listing. If you hold no matching record, please confirm that.'
# A platform is not a broker: you probably hold an account there. By default the letter leaves the account alone.
APP_KEEP = 'I am limiting this request. I hold or may hold an account with you, and I am not asking you to close it or to delete what I keep in it. Please apply the request above to the personal information you hold about me outside that account, such as information obtained from other companies, from other websites and apps, or from other people, and to any sale, sharing or use of my personal information for targeted advertising. If you hold nothing of that kind, please confirm that.'
APP_ALL = 'This request covers everything: any account registered to the email address below, everything in it, and any other personal information you hold about me. I understand that this closes the account and cannot be undone. If you need me to confirm it from inside the account, tell me how.'


def first_letter(profile, broker, law, ref, everything=None):
    subject = LAW_NAME[law] + ' from ' + profile['name'] + ' [' + ref + ']'
    body = '\n\n'.join([
        'To the privacy contact at ' + broker['name'] + ',',
        'I am ' + profile['name'] + '. This is my own request about my own personal information.',
        LAW_TEXT[law],
        BROKER_ASK if everything is None else APP_ALL if everything else APP_KEEP,
        'Details, provided only so that you can locate my records:\n' + '\n'.join(details(profile)),
        'Please reply to this address with confirmation of the action taken and the date it was completed, or the specific reason any part of this request is declined. Please do not use these details for any purpose other than processing this request.',
        'Reference ' + ref + '.',
        profile['name'],
    ])
    return subject, body


def reminder_letter(profile, broker, law, request):
    return 'Re: ' + request['subject'], '\n\n'.join([
        'To the privacy contact at ' + broker['name'] + ',',
        'I sent you a privacy request on ' + day(request['sent_at']) + ' (reference ' + request['ref'] + '). That was ' + str(max(1, (now() - request['sent_at']) // DAY)) + ' days ago' + (' and I have no answer.' if request['state'] == 'sent' else ', and you have not confirmed that it was carried out.'),
        'Please act on it now and confirm the action taken and the date, or state the specific reason any part is declined. If you hold no record matching the details in that request, a reply saying so settles it.',
        profile['name'],
    ])


ANSWERS = {
    'use_form': 'You have directed this request to your web form or portal. I made it in writing to this address, which you publish for privacy matters. Please act on it using the details in my original request and the information you hold. If you will not accept a request by email, reply stating the legal requirement you rely on.',
    'wants_id': 'You have asked for an identity document. I do not agree to send one. Please verify this request from the details already provided and the information you hold. At the least, act on it as a request to stop publishing, selling and sharing the personal information that matches those details; that part discloses nothing to the requester. If you will not act without a document, reply stating the specific legal requirement you rely on.',
    'wants_details': 'You have asked for more details. The details in my original request are the ones I am providing. Please act on them, or reply stating which single further detail is strictly necessary and why.',
    'refused': 'You have declined this request. Please act on it at least as a request to stop publishing, selling and sharing the personal information that matches the details I provided. If you will not, reply stating the specific legal requirement you rely on.',
}
CCPA_OPT_OUT = 'California\'s regulations (11 CCR section 7026) do not allow a business to require a verifiable consumer request for an opt-out of sale or sharing.'


def answer_letter(profile, broker, law, request, kind):
    parts = ['To the privacy contact at ' + broker['name'] + ',', '', 'This concerns my privacy request ' + request['ref'] + ' of ' + day(request['sent_at']) + '.', '', ANSWERS[kind]]
    if law == 'ccpa' and kind in ('wants_id', 'refused'):
        parts += ['', CCPA_OPT_OUT]
    return 'Re: ' + request['subject'], '\n'.join(parts + ['', profile['name']])


def final_notice(profile, broker, law, request):
    regulator = REGULATOR[law][0]
    if not regulator:
        raise Oops('No privacy law backs this request, so there is nobody to complain to. Skip this one.')
    deadline = day(now() + NOTICE_DAYS * DAY)
    return 'Re: ' + request['subject'], '\n\n'.join([
        'To the privacy contact at ' + broker['name'] + ',',
        'This concerns my privacy request ' + request['ref'] + ' of ' + day(request['sent_at']) + '. You have declined it again.',
        'I would like to settle this with you directly. Please act on the request, or reply with a way to verify it that I can complete by email, by ' + deadline + '.',
        'If the request is still refused after that date, I will file a complaint about this refusal with ' + regulator + ' and will include this request and your replies.',
        'If you hold no record matching the details I provided, a reply saying so settles this request.',
        profile['name'],
    ])


# ---------------------------------------------------------------- sending

# You do not need to pay for an email service. A free mailbox sends these letters fine.
# These are the sending servers of the common free providers; the tool picks one from your address.
FREE_MAIL = {'gmail.com': 'smtp.gmail.com', 'googlemail.com': 'smtp.gmail.com', 'outlook.com': 'smtp-mail.outlook.com', 'hotmail.com': 'smtp-mail.outlook.com',
             'live.com': 'smtp-mail.outlook.com', 'yahoo.com': 'smtp.mail.yahoo.com', 'icloud.com': 'smtp.mail.me.com', 'me.com': 'smtp.mail.me.com'}
SMTP_HELP = ('Sending from here uses your own free mailbox. Create an "app password" in your email account\'s security settings '
             '(the provider needs two-step sign-in turned on first), then run "send" and paste it when asked. It is never saved. '
             'For a provider it does not know, "send" asks for the sending server too (FDB_SMTP_HOST skips that question; add FDB_SMTP_PORT=465 if the server only takes encrypted connections there). No app password? Use the send page instead; it needs nothing.')


def smtp_host(profile):
    return os.environ.get('FDB_SMTP_HOST') or FREE_MAIL.get(email_domain(profile['email']), '')


def mail_port(protocol, default):
    setting = 'FDB_' + protocol + '_PORT'
    try:
        port = int(os.environ.get(setting) or default)
    except ValueError:
        port = 0
    if not 1 <= port <= 65535:
        raise Oops(setting + ' must be a port number from 1 to 65535.')
    return port


@dataclass(frozen=True)
class MailEndpoint:
    host: str
    port: int
    tls: str
    user: str
    cafile: str


def mail_tls_context(protocol, endpoint=None):
    setting = 'FDB_' + protocol + '_CA_FILE'
    cafile = (endpoint.cafile if endpoint else os.environ.get(setting)) or None
    try:
        return ssl.create_default_context(cafile=cafile)
    except (OSError, ValueError) as problem:
        if cafile:
            label = 'the mail settings' if endpoint else setting
            raise Oops('Could not load the certificate configured in ' + label + ': ' + str(problem))
        raise


# The copy buttons. Browsers differ: the modern clipboard can be missing or refused, so there is an older method
# behind it, and if both fail the button says so and the letter is right there to select by hand.
COPY_SCRIPT = ('<script>document.addEventListener("click",function(e){var b=e.target,v=b.getAttribute&&b.getAttribute("data-copy");if(v===null||v===undefined)return;'
               'function done(){b.textContent="Copied"}'
               'function old(){var t=document.createElement("textarea");t.value=v;t.setAttribute("readonly","");t.style.position="fixed";t.style.top="0";t.style.opacity="0";'
               'document.body.appendChild(t);t.select();var ok=false;try{ok=document.execCommand("copy")}catch(x){}document.body.removeChild(t);'
               'if(ok)done();else b.textContent="Could not copy. Select the text below."}'
               'if(navigator.clipboard&&navigator.clipboard.writeText)navigator.clipboard.writeText(v).then(done,old);else old();});</script>')


def gmail_link(to, subject, body):
    return 'https://mail.google.com/mail/?view=cm&fs=1&to=' + urllib.parse.quote(to) + '&su=' + urllib.parse.quote(subject) + '&body=' + urllib.parse.quote(body)


def unsent(state):
    """Every email waiting to go (first letters, then follow-ups), each to the address the broker list has now: a dead one is never used again."""
    items = [{'ref': r['ref'], 'label': 'request', 'subject': r['subject'], 'body': r['body']} for r in state['requests'].values() if r['state'] == 'draft' and r.get('via') != 'form']
    items.extend(item for item in state.get('mail', []) if followup_waiting(state, item))
    pending = []
    for item in items:
        key = state['requests'][item['ref']]['broker']
        broker = state['brokers'][key]
        if broker.get('email') and pilot_allows(state, key, 'email'):
            pending.append(dict(item, to=broker['email'], broker=broker['name']))
    return pending


def followup_waiting(state, item):
    request = state['requests'].get(item['ref'])
    return (request is not None and request['state'] not in ('done', 'no_record', 'bounced', 'id_wall')
            and (request['state'] != 'refused' or item['label'] != 'reminder'))


def mail_label(label):
    return label.replace('-', ' ').replace('_', ' ')


def write_send_page(state):
    """One page with every unsent email: a button that opens it in your mail program, and copy buttons if that fails.
    Free, works with any mailbox, needs no password and no setup."""
    cards, e = [], html.escape
    for item in unsent(state):
        to, subject, body = item['to'], item['subject'], item['body']
        link, paste = mail_link(to, subject, body)
        kind = '' if item['label'] == 'request' else ' <small>' + e(mail_label(item['label'])) + '</small>'
        cards.append('<section><h2>' + e(item['broker']) + ' <small>' + e(item['ref']) + '</small>' + kind + '</h2>'
                     '<p><a class="go" href="' + e(link) + '">Open in my mail app</a> '
                     '<a class="go" href="' + e(gmail_link(to, subject, body)) + '" target="_blank" rel="noopener">Open in Gmail</a></p>'
                     + ('<p><strong>This letter is too long for some mail apps to open in one go.</strong> If it opens empty, press Copy letter and paste it in.</p>' if paste else '') +
                     '<p>Or copy and paste: <button data-copy="' + e(to) + '">Copy address</button> <button data-copy="' + e(subject) + '">Copy subject</button> '
                     '<button data-copy="' + e(body) + '">Copy letter</button></p><pre>' + e(body) + '</pre></section>')
    return write_page('send.html', 'Letters to send', 'letters to send', 'Each button opens a ready letter in your own email. Press send, then come back for the next one. '
                      'When you are done, run <code>sent all</code> so the clock starts.', cards)


PAGE = ('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>%s</title>'
        '<style>html{background:#fff;color-scheme:light}body{background:#fff;color:#000;font:16px/1.5 system-ui,sans-serif;max-width:46rem;margin:2rem auto;padding:0 1rem}section{border-top:2px solid #000;padding:1rem 0}'
        'pre{white-space:pre-wrap;background:#f4f4f4;padding:1rem}small{font-weight:400;color:#555}.go,button{display:inline-block;margin:.2rem .3rem .2rem 0;padding:.5rem .8rem;'
        'border:2px solid #000;background:#fff;color:#000;text-decoration:none;font:inherit;cursor:pointer}.go{background:#000;color:#fff}</style><h1>%d %s</h1><p>%s</p>%s')


def outbox(name):
    (home() / 'outbox').mkdir(exist_ok=True)
    return home() / 'outbox' / name


def write_page(name, title, heading, intro, cards):
    outbox(name).write_text(PAGE % (title, len(cards), heading, intro, ''.join(cards)) + COPY_SCRIPT, encoding='utf-8')
    return str(outbox(name))


def make_email(profile, to, subject, body):
    message = EmailMessage()
    message['From'], message['To'], message['Subject'] = profile['email'], to, subject
    message.set_content(body)
    return message


def write_draft(profile, to, subject, body, ref, label):
    outbox(ref + '-' + label + '.eml').write_bytes(bytes(make_email(profile, to, subject, body)))
    return str(outbox(ref + '-' + label + '.eml'))


def mailto(to, subject, body):
    return 'mailto:' + urllib.parse.quote(to) + '?subject=' + urllib.parse.quote(subject) + '&body=' + urllib.parse.quote(body)


MAILTO_LIMIT = 1900  # some mail programs cut a longer link short, and a letter cut in half is worse than none


def mail_link(to, subject, body):
    """The link behind "Open in my mail app". Returns it and whether the letter has to be pasted in by hand."""
    full = mailto(to, subject, body)
    if len(full) <= MAILTO_LIMIT:
        return full, False
    return 'mailto:' + urllib.parse.quote(to) + '?subject=' + urllib.parse.quote(subject), True


@contextmanager
def smtp_session(profile, password=None, endpoint=None):
    host = endpoint.host if endpoint else smtp_host(profile)
    if not host:
        raise Oops('This tool does not know the sending server for ' + (email_domain(profile['email']) or 'your address') + '. Your provider\'s help pages list it (search its name and "SMTP server"). '
                   'Type it when "send" asks, or set FDB_SMTP_HOST to it. No server or app password? Use the send page instead; it needs nothing.')
    port = endpoint.port if endpoint else mail_port('SMTP', 587)
    implicit = endpoint.tls == 'ssl' if endpoint else port == 465 or os.environ.get('FDB_SMTP_SSL') == '1'
    context = mail_tls_context('SMTP', endpoint)
    user = endpoint.user if endpoint else os.environ.get('FDB_SMTP_USER') or profile['email']
    with (smtplib.SMTP_SSL(host, port, local_hostname='localhost', timeout=60, context=context) if implicit
          else smtplib.SMTP(host, port, local_hostname='localhost', timeout=60)) as server:  # your computer's name is never given; outlook.com also refuses some names
        if not implicit:
            server.starttls(context=context)
        server.login(user, password or ('' if endpoint else os.environ.get('FDB_SMTP_PASS') or ''))
        yield server


def smtp_send(profile, items, password=None, sent=lambda item, bounced=False: None, *, endpoint=None):
    """Record each SMTP acceptance or recipient refusal as soon as the server reports it."""
    with smtp_session(profile, password, endpoint) as server:
        for number, item in enumerate(items):
            if number:
                time.sleep(2)  # no need to look like the spammers we are writing to
            message = make_email(profile, item['to'], item['subject'], item['body'])
            # A mail app adds these to a draft; sent from here they are ours to add. Without them mail is spam or refused.
            # The Message-ID uses the sender's own domain, so the computer's name is never given.
            message['Date'], message['Message-ID'] = email.utils.formatdate(), email.utils.make_msgid(domain=profile['email'].rsplit('@', 1)[-1])
            item['message_id'] = str(message['Message-ID'])
            try:
                server.send_message(message)
                sent(item)
            except smtplib.SMTPRecipientsRefused:
                sent(item, bounced=True)


# ---------------------------------------------------------------- the work


def new_ref():
    return 'req-' + secrets.token_hex(4)


def log(request, text):
    request.setdefault('log', []).append(day(now()) + '  ' + text)


def utc_date(stamp):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(stamp)) if stamp else None


def add_evidence(request, stamp, **fields):
    history = request.setdefault('evidence', [])
    history.append({'at': utc_date(stamp), **fields})
    return len(history)


def apps(state, text=''):
    """Social media, shops and big tech. Nothing is ever written to one of these unless you name it: letters --match NAME.
    That letter leaves your account alone. With --everything it asks for all of it, account included; download your data first."""
    return [{'name': b['name'], 'letter': 'letters --match "' + b['name'] + '"' if b.get('email') else 'they publish no privacy email; use their page', 'their_privacy_page': form_url(b),
             'download_your_data_first': b.get('export_url', ''), 'close_your_account_yourself': b.get('delete_url', '')}
            for key, b in sorted(state['brokers'].items(), key=lambda item: item[1]['name'].lower()) if key.startswith('app-') and str(text).strip().lower() in b['name'].lower()]


def find_brokers(state, text='', limit=50):
    """Look through the list by name, so you can see who is on it before you write to anyone."""
    asked, skipped, want = {r['broker'] for r in state['requests'].values()}, set(state.get('skip', [])), str(text).strip().lower()
    found = [{'id': key, 'name': b['name'], 'email': b.get('email', ''), 'website': b.get('website', ''), 'from': b.get('source', ''),
              'status': 'skipped by you' if key in skipped else 'already asked' if key in asked else 'not asked yet'}
             for key, b in sorted(state['brokers'].items(), key=lambda item: item[1]['name'].lower()) if want in b['name'].lower()]
    return {'matching': len(found), 'brokers': found[:limit]}


def skip_brokers(state, text, undo=False):
    """Leave brokers out. You decide who gets a letter: a broker you skip is never written to, and a letter
    already written for it but not yet sent is thrown away."""
    want = str(text).strip().lower()
    if not want:
        raise Oops('Say which brokers: a word from their name.')
    keys = [key for key, b in state['brokers'].items() if want in b['name'].lower()]
    skipped = set(state.get('skip', []))
    skipped = skipped - set(keys) if undo else skipped | set(keys)
    state['skip'] = sorted(skipped)
    if not undo:
        for ref in [ref for ref, r in state['requests'].items() if r['broker'] in keys and r['state'] == 'draft' and not r['sent_at']]:
            del state['requests'][ref]
    return {'brokers': sorted(state['brokers'][key]['name'] for key in keys), 'skipped_now': not undo}


def prepare(state, limit=20, match='', forms=False, everything=False):
    """Write first letters for brokers that have an email address and no request yet. `match` keeps it to
    brokers whose name contains that text. With `forms`, it is the brokers with no email address instead."""
    profile, law = need_profile(state), law_of(state)
    # A broker that said "done" or "nothing here" is asked again after AGAIN_DAYS: they buy the same data again. No law sets the number.
    asked = {r['broker'] for r in state['requests'].values() if forms or 'pilot' in state or r['state'] not in ('done', 'no_record') or r['sent_at'] > now() - AGAIN_DAYS * DAY}
    asked |= {state['brokers'][key].get('same_as') for key in asked if key in state['brokers']} - {None}  # a letter to one copy of a company asks the company
    skipped, want, made = set(state.get('skip', [])), str(match or '').strip().lower(), []
    for key, broker in sorted(state['brokers'].items(), key=lambda item: item[1]['name'].lower()):
        if len(made) >= limit:
            break
        if not pilot_allows(state, key, 'form' if forms else 'email'):
            continue
        if key in asked or key in skipped or want not in broker['name'].lower() or key.startswith('app-') and not want or profile['place'] not in broker.get('only', PLACES) or (broker.get('email') or not form_url(broker) if forms else not broker.get('email')):
            continue
        ref = new_ref()
        subject, body = (LAW_NAME[law] + ' [' + ref + ']', form_text(profile, law, ref)) if forms else first_letter(profile, broker, law, ref, everything if key.startswith('app-') else None)
        request = {'ref': ref, 'broker': key, 'law': law, 'state': 'draft', 'subject': subject, 'body': body, 'sent_at': 0, 'due_at': 0, 'answers': []}
        request.update({'via': 'form'} if forms else {'draft': write_draft(profile, broker['email'], subject, body, ref, 'request')})
        log(request, 'Form sheet written.' if forms else 'Letter written.')
        state['requests'][ref] = request
        made.append(request)
    return made


def web_address(value):
    """A plain web address, or nothing. Brokers often register theirs as "www.example.com" with no https:// in front."""
    url = str(value or '').strip().rstrip(';,.')
    if url and not re.match(r'https?://', url, re.IGNORECASE) and re.match(r'[A-Za-z0-9][A-Za-z0-9.-]*\.[A-Za-z]{2,}(?:[/?#][^\s"<>]*)?$', url):
        url = 'https://' + url
    return url if re.match(r'https?://[^\s"<>]+$', url, re.IGNORECASE) else ''


def form_url(broker):
    """Where the broker takes privacy requests: its registered privacy page, or failing that its website."""
    return web_address(broker.get('rights_url')) or web_address(broker.get('website'))


def form_text(profile, law, ref):
    return LAW_TEXT[law] + ' Please locate only records matching me; do not affect people who share my name. Reference ' + ref + '. ' + profile['name']


def form_waiting(request):
    return request['state'] == 'form' or request['state'] == 'draft' and request.get('via') == 'form'


def available_forms(state):
    return [request for request in state['requests'].values()
            if form_waiting(request) and pilot_allows(state, request['broker'], 'form')]


def prepare_forms(state, limit=10, match=''):
    """For brokers with no email address: the form you fill in yourself, with everything ready to paste.
    You are the person, so you press submit and you do any CAPTCHA. Nothing is bypassed and nothing is submitted for you."""
    return prepare(state, limit, match, forms=True)


def write_forms_page(state):
    profile, cards, e = need_profile(state), [], html.escape
    for request in available_forms(state):
        broker = state['brokers'][request['broker']]
        kind = ' <small>reminder</small>' if request.get('form_reminder') else ''
        cards.append('<section><h2>' + e(broker['name']) + ' <small>' + e(request['ref']) + '</small>' + kind + '</h2>'
                     '<p><a class="go" href="' + e(form_url(broker)) + '" target="_blank" rel="noopener noreferrer">Open their form</a></p>'
                     '<p>Paste as needed: <button data-copy="' + e(profile['name']) + '">Copy name</button> <button data-copy="' + e(profile['email']) + '">Copy email</button> '
                     + ('<button data-copy="' + e(profile['email2']) + '">Copy other email</button> ' if profile.get('email2') else '')
                     + ('<button data-copy="' + e(where(profile)) + '">Copy city</button> ' if where(profile) else '') + '<button data-copy="' + e(request['body']) + '">Copy request text</button></p>'
                     '<pre>' + e(request['body']) + '</pre></section>')
    return write_page('forms.html', 'Forms to fill in', 'brokers that hide behind a form', 'These ones will not act on an email, so you fill in their form. Open it, pick "delete" and "do not sell or share", '
                      'paste your details, do their CAPTCHA, submit. Give them only what is on this page. If a form demands a photo of your ID, close the tab '
                      'and run <code>noid</code> with that reference: the request carries on without the form. '
                      'When you are done, run <code>sent</code> with the references you submitted.', cards)


def queue(state, profile, broker, ref, label, subject, body):
    """Put a follow-up email in the queue and write it as a draft file too."""
    state.setdefault('mail', []).append({'ref': ref, 'label': label, 'subject': subject, 'body': body})
    return write_draft(profile, broker['email'], subject, body, ref, label)


def clear_mail(state, match, source='manual'):
    done, kept = [], []
    for item in state.get('mail', []):
        if not followup_waiting(state, item):
            continue
        request = state['requests'][item['ref']]
        if match(item) and pilot_allows(state, request['broker'], 'email'):
            stamp = now()
            if item['label'] == 'reminder':
                request['reminded'] = stamp
            elif item['label'] == 'final-notice':
                request['notice_due'] = stamp + NOTICE_DAYS * DAY
            if source == 'manual':
                add_evidence(request, stamp, event='sent', source='manual', kind=item['label'],
                             to=state['brokers'][request['broker']].get('email', ''), subject=item['subject'])
            log(request, mail_label(item['label']).capitalize() + ' sent.')
            done.append(item['ref'] + ' (' + item['label'] + ')')
        else:
            kept.append(item)
    state['mail'] = kept
    return done


def mark_request_sent(state, request, source='manual'):
    if not request or request['state'] not in ('draft', 'form'):
        return False
    reminder, stamp = request.pop('form_reminder', False), now()
    via_form = form_waiting(request)
    words = ('Reminder form' if reminder else 'Form') + ' submitted' if via_form else 'Sent'
    days = SILENCE_DAYS if reminder else DEADLINE_DAYS[request['law']]
    request.update(state='sent', sent_at=request['sent_at'] or stamp, due_at=stamp + days * DAY)
    if reminder:
        request['reminded'] = stamp
    if source == 'manual':
        broker = state['brokers'][request['broker']]
        add_evidence(request, stamp, event='sent', source='form' if via_form else source, kind='reminder' if reminder else 'request',
                     to=form_url(broker) if via_form else broker.get('email', ''), subject='' if via_form else request['subject'])
    log(request, words + '. They have until ' + day(request['due_at']) + '.')
    return True


def mark_sent(state, refs):
    done = []
    for ref in refs:
        request = state['requests'].get(ref)
        if request and pilot_allows(state, request['broker'], 'form' if form_waiting(request) else 'email') and mark_request_sent(state, request):
            done.append(ref)
    return done + clear_mail(state, lambda item: item['ref'] in refs)


def mail_batch(state, limit=20):
    return sorted(unsent(state), key=lambda item: item['label'] == 'request')[:max(0, limit)]


def send_all(state, limit=20, password=None, *, endpoint=None):
    """Send what is waiting: follow-ups first, then first letters, up to the total limit.
    Save each message as soon as the mail server accepts it.
    An address the server refuses is a bounce, as if they had written back, and never holds up the rest."""
    profile = need_profile(state)
    items, done = mail_batch(state, limit), []
    if not items:
        return done

    def accepted(item, bounced=False):
        request = state['requests'][item['ref']]
        add_evidence(request, now(), event='delivery_failed' if bounced else 'sent', source='smtp',
                     kind=item['label'], to=item['to'], subject=item['subject'], message_id=item.get('message_id', ''))
        if bounced:  # as a bounce reply: their form if they have one, otherwise the address is dead
            state['mail'] = [m for m in state.get('mail', []) if m['ref'] != item['ref']]
            if form_url(state['brokers'][request['broker']]):
                reminder = item['label'] == 'reminder'
                body = item['body'] if reminder else form_text(profile, request['law'], item['ref'])
                request.update(state='form', via='form', body=body, form_reminder=reminder)
            else:
                request['state'] = 'bounced'
            log(request, 'Bounced: ' + item['to'] + ' does not exist.')
            done.append(item['ref'] + ' (bounced: ' + item['to'] + ' does not exist)')
        elif item['label'] == 'request':
            mark_request_sent(state, request, source='smtp')
            done.append(item['ref'])
        else:
            done.extend(clear_mail(state, lambda m: m['ref'] == item['ref'] and m['label'] == item['label'], source='smtp'))
        save(state)

    try:
        smtp_send(profile, items, password, accepted, **({'endpoint': endpoint} if endpoint else {}))
    except (OSError, smtplib.SMTPException) as problem:
        if done:
            raise Oops(str(len(done)) + ' sent and recorded or rejected, then it stopped: ' + explain(problem) + ' Check Sent before retrying the pending messages.')
        raise
    return done


# What a broker's reply usually means. Checked in this order; the first match wins.
REPLY_RULES = [
    ('bounced', r'\b(?:undeliverable|delivery (?:status notification|has failed|failed|incomplete)|could ?n[o\']t be delivered|address (?:not found|couldn\'?t be found)|mailbox (?:unavailable|not found|is full)|user unknown|no such (?:user|recipient|address)|recipient address rejected|mailer-daemon)\b'),
    ('done', r'\b(?:has|have) been (?:deleted|removed|erased)\b|\b(?:we have|we\'ve) (?:deleted|removed|erased)\b|\bsuccessfully (?:deleted|removed|erased)\b'),
    ('click_link', r'\b(?:click|follow|open|use) (?:on )?(?:the|this) (?:link|button)\b|\bverification (?:link|code)\b|\b(?:verify|confirm) your e-?mail\b'),
    ('wants_id', r'\b(?:government[- ]issued|photo id|driver\'?s licen[cs]e|passport|identity document|proof of identity|copy of (?:your )?id|notari[sz]ed|power of attorney)\b'),
    ('wants_details', r'\b(?:additional|more|further) (?:information|details|identifiers)\b|\b(?:insufficient|not (?:have )?(?:sufficient|enough)|(?:do|does) not have (?:sufficient|enough)) information\b|\bplease (?:provide|reply with|send)\b[^.!?]{0,80}\b(?:date of birth|address|phone|full name)\b'),
    ('no_record', r'\b(?:found no|did not (?:locate|find)|(?:were|are) unable to (?:locate|find)|could not (?:find|locate)|no records? (?:matching|found|were found|was found))\b[^.!?]{0,120}\b(?:records?|information|data|match)|\b(?:have|has|hold|holds) no (?:personal )?(?:records?|data|information)\b|\b(?:provided|returned|produced) no (?:results|matches)\b|\b(?:do|does) not (?:have|hold) (?:any )?(?:records?|data|(?:personal )?information)\b[^.!?]{0,60}\b(?:about|on|for|matching|associated)\b'),
    ('moved', r'\b(?:instead|no longer (?:monitored|used|in use|active)|not monitored|new (?:e-?mail )?address|(?:send|direct|forward|submit|resubmit) (?:your|this|the|all|any|such)\b[^.!?]{0,60}\bto)\b[^!?]{0,260}?[\w.+-]+@[\w-]+\.\w'),
    ('use_form', r'\b(?:web ?form|online form|our form|privacy (?:portal|center|request page)|opt[- ]?out (?:form|page|portal)|submit (?:your|the|a) request (?:through|via|using|at|on)|complete (?:the|our) (?:form|portal)|(?:do|does) not (?:accept|process)[^.!?]{0,60}(?:by|via|through|over) e-?mail|(?:sent|submitted|received) (?:by|via|through) e-?mail (?:are|is) not (?:processed|accepted)|not intended for privacy[- ]related requests|not monitored)\b|\b(?:please|you (?:must|need to|will need to|have to))\b[^.!?]{0,80}\b(?:use|complete|submit|fill (?:in|out))\b[^.!?]{0,60}\b(?<!contact )(?:form|portal|privacy (?:choices|cent(?:er|re)))\b|\b(?:to|can|may) (?:opt[- ]?out|submit (?:a|your) request|exercise your (?:privacy )?rights)\b[^.!?]{0,80}\b(?:visit|go to|use|using)\b|\bplease visit\b[^.!?]{0,80}\b(?:opt[- ]?out|privacy|request)'),
    ('refused', r'\b(?:unable to (?:process|verify|honou?r|complete|fulfil)|cannot (?:process|verify|honou?r|complete|fulfil)|can\'?t (?:process|verify)|(?:is|has been|are) (?:denied|declined|rejected)|we (?:deny|decline)|not (?:subject to|covered by|applicable)|does not apply|exempt)\b|\b(?:have|has) not (?:been )?(?:deleted|removed|erased|processed)\b|\bcannot be (?:deleted|removed|erased|processed|completed|honou?red)\b'),
    ('received', r'\b(?:received|receipt of|acknowledge|thank you for (?:contacting|your)|ticket|case (?:number|id)|(?:will|\'ll) (?:respond|review|process|get back|delete|remove|erase)|will be (?:deleted|removed|erased|processed|completed)|(?:aim|try|strive) to (?:respond|reply|get back)|request has been (?:successfully )?(?:submitted|logged|created))\b'
                 r'|\b(?:not (?:been )?(?:completed|processed|finished) yet|(?:stays?|remains?) open|on file|in progress|being processed|will (?:email|contact|notify|update) you|will be in touch)\b'),
]

MEANING = {
    'done': 'They say it is done. A broker saying so is a claim, not proof, but it is the answer you wanted.',
    'no_record': 'They say they hold nothing on you. Fine. One down.',
    'click_link': 'They want you to click a link to confirm. This tool never clicks links for you. Look at where the link goes: if it is on the broker\'s own website, click it yourself. If it goes anywhere else, ignore it.',
    'wants_id': 'They want your ID. A company that sells personal data wants more personal data. No.',
    'use_form': 'They want you to use their web form. You already asked in writing; they just prefer a form with a CAPTCHA.',
    'wants_details': 'They want more details about you before they will delete the details they have about you.',
    'refused': 'They refused. Answer once; if they refuse again, send the final notice.',
    'received': 'An automatic "we got it". Means nothing yet. The clock keeps running.',
    'bounced': 'Your letter bounced: that address is dead and nothing reached them. Look on their own website for a privacy address or a form.',
    'moved': 'They want the request sent to a different address. I only believe an address on the broker\'s own domain; check any other one on their website before you use it.',
    'unclear': 'I cannot tell what this means. Read it yourself; if they ask for a link click or an ID, do not.',
}


# Words that mention something without saying it happened or is wanted. Each runs to the next comma or the end of the
# sentence, and is removed before the rules named for it are checked.
# "You do not need to fill in the opt-out form" is not a demand to use the form (checked for every rule).
NOT_NEEDED = r'\b(?:(?:do|does|did) not|don\'?t|doesn\'?t|no) need to\b[^.!?;]*'
# "We will write once all actions have been completed" is not done; "after review, it has been deleted" still is.
NOT_YET = r'\b(?:once|when|after|until|as soon as|if)\b[^,.!?;]*'
# "We will be in touch if we need any additional information" is not a request for more details,
# and nor is "if you require further details ... please visit our privacy policy": that offers details and points to a page.
IF_WE_NEED = r'\bif (?:we|they|our team) (?:need|require)s?\b[^,.!?;]*|\b(?:if you (?:need|require|want)|for) (?:any )?(?:additional|more|further) (?:information|details)\b[^.!?;]*?\b(?:see|visit|refer|consult|click|go to)\b'
# "We have processed your request and were unable to find any data" is not a deletion: nothing was held.
NOTHING_FOUND = r'\b(?:processed|completed?)\b(?:(?!delet|remov|eras|suppress)[^!?]){0,80}?\b(?:(?:unable to|did not|could not|cannot) (?:find|locate)|found no)\b'
SET_ASIDE = {'done': NOT_YET + '|' + NOTHING_FOUND, 'wants_details': IF_WE_NEED}


# The tool rewrites its own rules. A reply it cannot read costs you one line: a few words from it and what they meant.
# From then on it reads that reply by itself. learned.json holds the rules people sent in, so everyone's copy gets smarter.
LEARNED = json.loads(Path(__file__).with_name('learned.json').read_text(encoding='utf-8')) if Path(__file__).with_name('learned.json').exists() else []


def teach(state, kind, phrase):
    phrase = ' '.join(str(phrase).lower().split())
    if kind not in MEANING or kind == 'unclear':
        raise Oops('What it meant must be one of: ' + ', '.join(k for k in MEANING if k != 'unclear') + '.')
    if not 2 <= len(phrase.split()) <= 12:
        raise Oops('Give 2 to 12 words from the reply; that was ' + str(len(phrase.split())) + '. A short piece that carries the meaning is enough.')
    if re.search(r'[\d@/]', phrase):
        raise Oops('Leave out numbers, addresses and links: a rule is meant to be shared, so it carries nothing about anyone.')
    state['learned'] = [rule for rule in state.get('learned', []) if rule[1] != phrase] + [[kind, phrase]]
    return {'rules_you_taught': len(state['learned']), 'share': share(state)}


def share(state):  # what you taught it, with nothing about you in it; post it as an issue and every copy learns it
    return [kind + ': ' + phrase for kind, phrase in state.get('learned', [])]


def classify(text, learned=()):
    return classify_excerpt(text, learned)[0]


def classify_excerpt(text, learned=()):
    flat = re.sub(NOT_NEEDED, ' ', ' '.join(str(text).lower().split()))
    for kind, phrase in list(learned) + LEARNED:
        if kind in MEANING and phrase in flat:
            start = max(0, flat.index(phrase) - 80)
            return kind, flat[start:start + 420].strip()
    for kind, pattern in REPLY_RULES:
        candidate = re.sub(SET_ASIDE[kind], ' ', flat) if kind in SET_ASIDE else flat
        match = re.search(pattern, candidate)
        if match:
            start = max(0, match.start() - 80)
            return kind, candidate[start:start + 420].strip()
    return 'unclear', flat[:420].strip()


def find_ref(state, text):
    """Replies quote the subject line, and the subject line carries the reference."""
    for ref in re.findall(r'req-[0-9a-f]{8}', str(text).lower()):
        if ref in state['requests']:
            return ref
    return ''


# Replies quote the letter they answer, and our letters name the very outcomes the rules look for: "the specific reason
# any part of this request is declined", "if you hold no record matching the details", "you have asked for an identity
# document". Read as the broker's words, a quoted reminder closes a request that is still open and a quoted answer counts
# as a second refusal. So every sentence the tool writes on a request is taken out of the reply before it is read.
def our_letters(state, request):
    """Everything this tool writes on a request, in its current words, the way a broker would quote it back."""
    profile, broker, law, ref = state['profile'], state['brokers'][request['broker']], request['law'], request['ref']
    letters = [request['subject'], request['body'], form_text(profile, law, ref), ID_WALL]
    letters += [first_letter(profile, broker, law, ref, everything)[1] for everything in (None, True, False)]
    if request.get('sent_at'):
        letters += [reminder_letter(profile, broker, law, request)[1]] + [answer_letter(profile, broker, law, request, kind)[1] for kind in ANSWERS]
        letters += [final_notice(profile, broker, law, request)[1]] if REGULATOR[law][0] else []
    return letters


def without_our_words(text, letters):
    """The reply with our sentences taken out, wherever they are quoted and however they are marked (>) or rewrapped."""
    def flat(words):
        return ' '.join(str(words).lower().replace('’', "'").split())
    reply = flat(re.sub(r'(?m)^[ \t]*(?:>[ \t]?)+', ' ', str(text)))
    for letter in letters:
        for sentence in {flat(part) for line in str(letter).splitlines() for part in re.split(r'(?<=[.!?])\s+', line)}:
            if len(sentence.split()) >= 3:  # whole sentences only, never a stray word that could be part of theirs
                reply = re.sub(r'(?<!\w)' + re.escape(sentence) + r'(?!\w)', ' ', reply)
    return reply


PARTIAL_DELETION = re.compile(
    r"\b(?:partially (?:completed|processed|fulfilled)|(?:some|a portion of) (?:of )?(?:your |the )?(?:personal )?(?:data|records|information) "
    r"(?:was |were |has been |have been )?(?:deleted|erased|removed|retained)|"
    r"(?:cannot|could not|couldn't|were unable to) (?:delete|erase|remove) (?:all|some|certain|the remaining)\b)"
)


def read_reply(state, ref, text, *, metadata=None, hold=None):
    """Record a broker's reply and say what to do. Returns the answer to send, if there is one."""
    profile = need_profile(state)
    if not str(text).strip() and metadata is None:
        raise Oops('That reply is empty. Paste what the broker wrote.')
    ref = str(ref or '').strip() or find_ref(state, text)
    if not ref:
        raise Oops('I cannot tell which request this reply is about. Give the reference: it is in the subject line and looks like req-1a2b3c4d.')
    request = request_details(state, ref)
    if request['state'] == 'draft' and metadata is None:
        raise Oops('That letter has not been sent yet.')
    broker = state['brokers'][request['broker']]
    cleaned = without_our_words(text, our_letters(state, request))
    kind, excerpt = classify_excerpt(cleaned, state.get('learned', ()))
    partial = PARTIAL_DELETION.search(cleaned) if kind in ('done', 'no_record', 'unclear') else None
    if partial:
        kind = 'partial'
        start = max(0, partial.start() - 80)
        excerpt = cleaned[start:start + 420].strip()
    fields = {'source': 'manual'} if metadata is None else metadata
    reason = hold[0] if hold else 'resend_pending' if request['state'] == 'draft' else kind if kind in ('unclear', 'partial') else ''
    number = add_evidence(request, now(), event='reply', kind=kind, excerpt=excerpt, **fields,
                          **({'review': 'pending', 'reason': reason} if reason else {}))
    if reason:
        meaning = hold[1] if hold else 'This reply needs review before changing the request.'
        if reason == 'unclear':
            meaning = MEANING[kind] + ' If you recognise the wording, use "teach" and review the reply again.'
        return {'ref': ref, 'broker': broker['name'], 'kind': reason, 'reads_as': kind, 'meaning': meaning,
                'answer': None, 'review': number}
    result = {'ref': ref, 'broker': broker['name'], 'kind': kind, 'meaning': MEANING[kind], 'answer': None}
    log(request, 'Reply: ' + kind + '.')
    broker_domain = email_domain(broker.get('email'))
    moved = next((a for a in re.findall(r'[\w.+-]+@[\w-]+(?:\.[\w-]+)+', str(text).lower()) if kind == 'moved' and a != broker.get('email', '').lower() and broker_domain and email_domain(a) == broker_domain), '')
    if moved:  # only an address on the broker's own domain is believed; anything else could be anyone
        broker['email'] = moved
        request.update(state='draft', draft=write_draft(profile, moved, request['subject'], request['body'], ref, 'request'))
        result['meaning'] += ' The letter now goes to ' + moved + '. It is on your send page.'
    elif kind in ('use_form', 'bounced') and form_url(broker):
        # You are right here, so filling their form beats arguing about it by email.
        if not request.get('form_reminder'):
            request.update(state='form', via='form', body=form_text(profile, request['law'], ref), form_reminder=False)
        result['form'] = form_url(broker)
        result['meaning'] += ' It is on your forms page now: run "forms".'
    elif kind in ('done', 'no_record', 'bounced'):
        request['state'] = kind
        request.pop('form_reminder', None)
        state['mail'] = [item for item in state.get('mail', []) if item['ref'] != ref]
    elif kind == 'received':
        request['state'] = 'acknowledged' if request['state'] == 'sent' else request['state']
    elif kind in ANSWERS:
        if kind in request['answers'] or 'final_notice' in request['answers']:
            # They said it twice. One final notice, then the regulator.
            request['state'] = 'refused'
            if 'final_notice' in request['answers']:
                result['meaning'] += ' The final notice is already drafted or sent. See "chase" for where to complain once its deadline passes.'
            elif REGULATOR[request['law']][0]:
                subject, body = final_notice(profile, broker, request['law'], request)
                request['answers'].append('final_notice')
                result['answer'] = {'to': broker['email'], 'subject': subject, 'body': body, 'draft': queue(state, profile, broker, ref, 'final-notice', subject, body), 'kind': 'final_notice'}
                log(request, 'Final notice written. The deadline starts when it is sent.')
            else:
                result['meaning'] += ' No law backs this request, so it ends here.'
        else:
            subject, body = answer_letter(profile, broker, request['law'], request, kind)
            request['answers'].append(kind)
            request['state'] = 'answered'
            result['answer'] = {'to': broker['email'], 'subject': subject, 'body': body, 'draft': queue(state, profile, broker, ref, 'answer-' + kind, subject, body), 'kind': kind}
            log(request, 'Answer written (' + kind + ').')
    return result


def imap_host(profile):  # the reading server is the sending server's twin: smtp.example.com, imap.example.com
    host = os.environ.get('FDB_IMAP_HOST') or smtp_host(profile).replace('smtp', 'imap', 1)
    if not host:
        raise Oops('I do not know your provider\'s mail server. Set FDB_IMAP_HOST, or paste replies with "reply".')
    return host


def imap_password():
    return os.environ.get('FDB_IMAP_PASS') or os.environ.get('FDB_SMTP_PASS')


@contextmanager
def open_imap(host, ssl_context, endpoint=None):
    mode = endpoint.tls if endpoint else (os.environ.get('FDB_IMAP_TLS') or 'ssl').strip().lower()
    options = {'timeout': 15} if endpoint and sys.version_info >= (3, 9) else {}
    if mode == 'ssl':
        port = endpoint.port if endpoint else mail_port('IMAP', 993)
        with imaplib.IMAP4_SSL(host, port, ssl_context=ssl_context, **options) as box:
            yield box
    elif mode == 'starttls':
        port = endpoint.port if endpoint else mail_port('IMAP', 143)
        with imaplib.IMAP4(host, port, **options) as box:
            box.starttls(ssl_context=ssl_context)
            yield box
    else:
        raise Oops('FDB_IMAP_TLS must be ssl or starttls.')


@contextmanager
def imap_session(profile, password=None, connect=open_imap, *, endpoint=None):
    host = endpoint.host if endpoint else imap_host(profile)
    user = endpoint.user if endpoint else os.environ.get('FDB_IMAP_USER') or os.environ.get('FDB_SMTP_USER') or profile['email']
    options = {'endpoint': endpoint} if endpoint else {}
    with connect(host, ssl_context=mail_tls_context('IMAP', endpoint), **options) as box:
        box.login(user, password or ('' if endpoint else imap_password() or ''))
        box.select('INBOX', readonly=True)
        yield box


def imap_day(stamp):
    """The day before a moment, as a mail server's search wants it, such as 28-Nov-2026, whatever language the computer
    speaks. A server searches by its own date for a message, in its own timezone (RFC 3501, 6.4.4), so a bounce that came
    minutes after an evening letter can carry an earlier date than the letter's. Starting a day early misses nothing."""
    moment = time.gmtime(stamp - DAY)
    return '%02d-%s-%d' % (moment.tm_mday, 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split()[moment.tm_mon - 1], moment.tm_year)


# Mail domains anyone can sign up at: a reply from one says nothing about which broker sent it.
SHARED_MAIL = {'gmail.com', 'googlemail.com', 'yahoo.com', 'outlook.com', 'hotmail.com', 'live.com', 'icloud.com', 'me.com', 'aol.com', 'proton.me', 'protonmail.com', 'gmx.com', 'gmx.net', 'mail.com', 'zoho.com', 'yandex.com'}
CLOSED = ('done', 'no_record', 'refused', 'bounced')


def authentication_clauses(header):
    """Split Authentication-Results on semicolons outside comments and quoted values."""
    clauses, depth = [''], 0
    for token in re.split(r'("(?:\\.|[^"\\])*"|\\.|[();])', str(header)):
        if token == '(':
            if not depth:
                clauses[-1] += ' '
            depth += 1
        elif token == ')':
            depth -= 1
            if depth < 0:
                return []
        elif not depth:
            if token == ';':
                clauses.append('')
            else:
                clauses[-1] += token
    return [clause.strip().lower() for clause in clauses] if not depth else []


def trusted_dmarc(message, sender, authserv_id):
    """Use only the configured receiving service, which must strip forged copies at its boundary."""
    domain, fields = email_domain(sender), message.get_all('From', [])
    if not authserv_id or not domain or len(fields) != 1 or fields[0].defects:
        return False
    addresses = fields[0].addresses
    if len(addresses) != 1 or addresses[0].addr_spec.lower() != sender:
        return False
    headers = [authentication_clauses(header) for header in message.get_all('Authentication-Results', [])]
    trusted = [header for header in headers if header and header[0] in (authserv_id, authserv_id + ' 1')]
    if len(trusted) != 1:
        return False
    results = [clause for clause in trusted[0][1:] if re.match(r'dmarc(?:/\d+)?\s*=', clause)]
    if len(results) != 1:
        return False
    match = re.fullmatch(r'dmarc(?:/1)?\s*=\s*pass\s+header\.from\s*=\s*([\w.-]+|"[\w.-]+")', results[0])
    return bool(match and match[1].strip('"') == domain)


def inbox(state, password=None, connect=open_imap, *, endpoint=None):
    """Read the brokers' replies straight from your own mailbox, the way a mail app does: this computer to your
    provider, nobody in between. It only looks, it changes nothing there, and it asks only for mail about your requests:
    mail whose subject carries one of your references, bounces, whose copy of your letter carries one, and mail from the
    domain of a broker with an open request, when no other open request shares that domain, since many brokers write
    back without the reference; all of it from the day the letter went out. It asks the server once for the list and
    once for the senders and subjects, and downloads only the messages it reads. An automated action requires a reply
    linked to the request and a DMARC pass reported by the configured receiving service. A delivery failure must also
    quote an outgoing Message-ID. Messages that need manual review are recorded with an excerpt."""
    profile, out, seen = need_profile(state), [], set(state.get('read', []))
    mine = {address.lower() for address in own_emails(profile)}
    authserv_id = os.environ.get('FDB_IMAP_AUTHSERV_ID', '').strip().lower()
    sent = {ref: r for ref, r in state['requests'].items() if r['sent_at'] and r['state'] != 'draft' and pilot_allows(state, r['broker'])}
    domains = {}
    for ref, request in sent.items():
        domain = state['brokers'][request['broker']].get('email', '').split('@')[-1]
        if domain and request['state'] not in CLOSED and domain not in SHARED_MAIL | {a.split('@')[-1] for a in mine}:
            domains.setdefault(domain, []).append(ref)
    try:
        with imap_session(profile, password, connect, endpoint=endpoint) as box:
            # One search for everything since the first letter went out, and three header lines of each; the matching is
            # done here. Two requests to the server however many letters are out, and a message read before is not
            # downloaded again. Nothing that came before a letter is an answer to it.
            first = min((r['sent_at'] for r in sent.values()), default=0)
            numbers = (box.search(None, 'SINCE', imap_day(first))[1][0] or b'').split() if sent else []
            wanted = []
            for start in range(0, len(numbers), 500):
                for item in box.fetch(b','.join(numbers[start:start + 500]), '(INTERNALDATE BODY.PEEK[HEADER.FIELDS (FROM SUBJECT MESSAGE-ID)])')[1]:
                    if not isinstance(item, tuple):  # a server may slip another message's flag change in
                        continue
                    head, arrived = email.message_from_bytes(item[1], policy=email.policy.default), imaplib.Internaldate2tuple(item[0])
                    sender, number = clean_email(head['From']), item[0].split()[0]
                    if (head['Message-ID'] or '').strip() in seen or sender in mine:
                        continue
                    # Most precise first: a reference in the subject, then a bounce, whose copy of the letter carries one,
                    # then the domain of a broker with an open request that no other open request shares, since many
                    # brokers write back without the reference, from the day before its letter went out.
                    named = re.findall(r'req-[0-9a-f]{8}', str(head['Subject']).lower())
                    ref = next((r for r in named if r in sent), None)
                    if not ref and any(r in state['requests'] for r in named):
                        continue
                    refs = [r for r in domains.get(sender.split('@')[-1], []) if not arrived or time.mktime(arrived) >= sent[r]['sent_at'] - DAY]
                    if ref or sender.split('@')[0] in ('mailer-daemon', 'postmaster') or len(refs) == 1:
                        matched, how = (ref, 'subject') if ref else (refs[0], 'domain') if refs else (None, 'bounce')
                        wanted.append((matched, number, how, arrived))
            for ref, number, how, arrived in wanted:
                raw = next((item[1] for item in box.fetch(number, '(BODY.PEEK[])')[1] if isinstance(item, tuple)), None)
                if raw is None:  # a server may send no body: try again next time
                    continue
                message = email.message_from_bytes(raw, policy=email.policy.default)
                sender, part = clean_email(message['From']), message.get_body(('plain', 'html'))
                body = part.get_content() if part else ''
                stable = '\0'.join(str(v or '') for v in (message['From'], message['Date'], message['Subject'], body))
                ident = (message['Message-ID'] or '').strip() or ('sha256:' + hashlib.sha256(stable.encode('utf-8') if stable.strip('\0') else raw).hexdigest())
                full = (raw.decode('utf-8', 'replace') + ' '.join(str(piece.get_content()) for piece in message.walk() if piece.get_content_maintype() == 'text')).lower()  # decoded, so no line break splits an address
                bounce = how == 'bounce' or sender.split('@')[0] in ('mailer-daemon', 'postmaster') or any(piece.get_content_type() == 'message/delivery-status' for piece in message.walk())
                if ref is None:  # a bounce carries a copy of the letter's headers, and so its reference, in a part of its own
                    ref = next((r for r in re.findall(r'req-[0-9a-f]{8}', full) if r in sent), '')
                if ident in seen or sender in mine:
                    continue
                seen.add(ident)  # downloaded once, read once: a bounce of other mail, or of an old address, is not fetched again
                if not ref:
                    continue
                broker = state['brokers'][sent[ref]['broker']]
                # A bounce counts only if it names the address the letter goes to now, wherever it was found: a letter sent
                # again to a corrected address has not bounced. A server still trying ("Action: delayed") has not given up.
                if bounce and (broker.get('email') or '\0').lower() not in full:
                    continue
                text = str(message['Subject'] or '') + '\n' + (html.unescape(re.sub(r'<[^>]+>', ' ', body)) if part and part.get_content_subtype() == 'html' else body)
                authenticated = trusted_dmarc(message, sender, authserv_id)
                metadata = {'source': 'imap', 'from': sender, 'subject': str(message['Subject'] or '')[:420], 'message_id': ident,
                            'authentication': 'dmarc_pass' if authenticated else 'unverified'}
                if arrived:
                    metadata['received_at'] = utc_date(time.mktime(arrived))
                actions = re.findall(r'^action:\s*([a-z]+)', full, re.M)
                if bounce and actions and 'failed' not in actions:
                    add_evidence(sent[ref], now(), event='reply', kind='delayed', excerpt=' '.join(body.split())[:420], **metadata)
                    out.append({'ref': ref, 'broker': broker['name'], 'kind': 'delayed', 'answer': None, 'meaning': 'Your mail server has not delivered the letter yet and is still trying. Nothing changed; if it gives up, that bounce will be read.'})
                    continue
                hold = None
                sender_domain = email_domain(sender)
                if bounce:
                    linked = any(e['event'] == 'sent' and e.get('to', '').lower() == broker['email'].lower()
                                 and e.get('message_id') and e['message_id'].lower() in full for e in sent[ref].get('evidence', []))
                    if not authenticated or not linked:
                        hold = ('unconfirmed_delivery', 'Check this delivery failure against the message you sent.')
                elif how == 'domain' and ref not in full:
                    hold = ('unconfirmed', 'Mail from ' + sender + ' does not name the request. Check whether it belongs to this request.')
                elif not sender_domain or sender_domain != email_domain(broker.get('email')) or (sender_domain in SHARED_MAIL and sender != broker['email'].lower()):
                    hold = ('stranger', 'Check whether the reply from ' + (sender or 'an unknown address') + ' belongs to this request.')
                elif not authenticated:
                    hold = ('unauthenticated', 'The mailbox did not supply a trusted DMARC pass for this reply. Verify the sender before using it.')
                out.append(read_reply(state, ref, text, metadata=metadata, hold=hold))
    except imaplib.IMAP4.error as problem:
        raise Oops('Your mailbox said no (' + str(problem)[:120] + '). It wants an app password, and mail-app access (IMAP) switched on in your email settings.')
    finally:
        state['read'] = sorted(seen)
    return out


ID_WALL = 'Your web form will not accept this request without a government identity document, which I do not agree to provide. This letter is my request, made in writing to the address you publish for privacy matters.'
WALL_WHY = 'takes requests only through a form that demands an identity document'


def form_demands_id(state, ref):
    """Their form wants a photo of your ID. Closing the tab is right, and it is not the end: the request goes on
    in writing, and if they still refuse it goes to the regulator. Refusing to hand over ID is not giving up."""
    profile = need_profile(state)
    request = state['requests'].get(str(ref or '').strip())
    if not request:
        raise Oops('No request with reference ' + str(ref) + '.')
    if not (form_waiting(request) or request.get('via') == 'form'):
        raise Oops('That request is not waiting on a form.')
    broker = state['brokers'][request['broker']]
    log(request, 'Their form demands an identity document.')
    if request['sent_at'] and broker.get('email'):
        # They already have the request by email and sent you to the form: answer the demand as any ID demand.
        return read_reply(state, request['ref'], 'Your form requires a government-issued photo ID.', metadata={'source': 'form'})
    result = {'ref': request['ref'], 'broker': broker['name'], 'kind': 'wants_id', 'answer': None}
    if broker.get('email'):
        subject, body = first_letter(profile, broker, request['law'], request['ref'])
        body = body.replace('\n\nReference ' + request['ref'] + '.', '\n\n' + ID_WALL + '\n\nReference ' + request['ref'] + '.')
        request.pop('via', None)
        request.pop('form_reminder', None)
        request.update(state='draft', subject=subject, body=body, draft=write_draft(profile, broker['email'], subject, body, request['ref'], 'request'))
        result['meaning'] = 'You did the right thing. Your request now goes to them by email instead, and says why. It is on your send page.'
        return result
    request['state'] = 'id_wall'
    regulator, how = REGULATOR[request['law']]
    result['meaning'] = ('This broker publishes no email address and its only form demands your ID. ' +
                         ('That is a refusal. Complain to ' + regulator + '. ' + how if regulator else 'No privacy law backs this request, so it ends here.'))
    return result


SILENCE_DAYS, AGAIN_DAYS = 14, 180


def chase(state):
    """Reminders for brokers that went quiet, and where to complain about the ones that refused twice or never answered."""
    profile, out = need_profile(state), {'reminders': [], 'complaints': []}
    pending = {(item['ref'], item['label']) for item in state.get('mail', [])}
    stamp = now()
    for request in state['requests'].values():
        ref = request['ref']
        if not pilot_allows(state, request['broker']):
            continue
        broker, waiting = state['brokers'][request['broker']], request['state'] in ('sent', 'acknowledged', 'answered')
        reminder_pending = (ref, 'reminder') in pending
        if waiting and request['due_at'] and request['due_at'] <= stamp and not request.get('reminded') and not reminder_pending:
            subject, body = reminder_letter(profile, broker, request['law'], request)
            if broker.get('email') and pilot_allows(state, request['broker'], 'email'):
                log(request, 'Reminder written.')
                out['reminders'].append({'ref': request['ref'], 'broker': broker['name'], 'to': broker['email'], 'subject': subject, 'body': body,
                                         'draft': queue(state, profile, broker, request['ref'], 'reminder', subject, body)})
            elif form_url(broker) and pilot_allows(state, request['broker'], 'form'):
                request.update(state='form', via='form', body=body, form_reminder=True)
                log(request, 'Reminder placed on your forms page.')
                out['reminders'].append({'ref': request['ref'], 'broker': broker['name'], 'form': form_url(broker), 'body': body})
            continue
        regulator, how = REGULATOR[request['law']]
        notice_due = request.get('notice_due')
        why = ('refused twice and ignored the final notice' if request['state'] == 'refused' and notice_due and notice_due <= stamp and (ref, 'final-notice') not in pending else
               ('never answered' if request['state'] == 'sent' else 'did not carry it out') + ', even after a reminder' if waiting and not reminder_pending and request.get('reminded') and request['reminded'] + SILENCE_DAYS * DAY <= stamp else WALL_WHY if request['state'] == 'id_wall' else '')
        if why and regulator:
            out['complaints'].append({'ref': request['ref'], 'broker': broker['name'], 'why': why, 'regulator': regulator, 'how': how,
                                      'include': 'A screenshot of the form demanding the document, and the address of that page.' if why == WALL_WHY else
                                      'Your original request (' + day(request['sent_at']) + '), anything the broker wrote back, and your reminder or final notice.'})
    return out


def routine(state, limit=20, send=False, read=False, verify=False):
    """Everything that needs no decision from you, in one go: refresh the broker list, write the next letters,
    write reminders for brokers that are late, rebuild your pages, and send if you asked for that. Safe to run
    as often as you like and built to be put on a schedule; it never writes to the same broker twice."""
    need_profile(state)
    done = {'new_brokers': 0, 'letters_written': 0, 'forms_waiting': 0, 'reminders_written': 0, 'complaints_ready': 0, 'sent': [], 'notes': []}
    if 'pilot' not in state:
        try:
            done['new_brokers'] = load_brokers(state)['new']
        except Exception as problem:  # the list you already have is still good
            done['notes'].append('The broker list was not refreshed: ' + (str(problem) or type(problem).__name__)[:120])
    done['letters_written'] = len(prepare(state, limit))
    prepare_forms(state, limit)
    if read:
        try:
            replies = inbox(state)
            done['notes'].append(str(len(replies)) + ' new replies read from your mailbox.')
            waiting = sum('review' in reply for reply in replies)
            if waiting:
                done['notes'].append(str(waiting) + ' replies need review. Use "status" to find their requests.')
        except (Oops, OSError) as problem:
            done['notes'].append('Your mailbox was not read: ' + str(problem)[:200])
    if verify:
        done['listing_checks'] = verify_listings(state, scheduled=True)
    chased = chase(state)
    done['forms_waiting'] = len(available_forms(state))
    done['reminders_written'], done['complaints_ready'] = len(chased['reminders']), len(chased['complaints'])
    done['waiting_to_send'], done['send_page'], done['forms_page'] = len(unsent(state)), write_send_page(state), write_forms_page(state)
    if send:
        if not os.environ.get('FDB_SMTP_PASS'):
            done['notes'].append('Nothing was sent: set FDB_SMTP_PASS to your app password to send on a schedule, or open the send page.')
        else:
            done['sent'] = send_all(state, limit)
            done['waiting_to_send'] = len(unsent(state))
    return done


STATE_WORDS = {'id_wall': 'their only form demands ID', 'form': 'they want their form filled in', 'draft': 'letter written, not sent', 'sent': 'sent, waiting', 'acknowledged': 'they said "received"', 'answered': 'you answered their excuse',
               'refused': 'refused twice', 'bounced': 'their address is dead', 'done': 'they say deleted', 'no_record': 'they say they found no records'}


def request_details(state, ref):
    request = state['requests'].get(ref)
    if not request:
        raise Oops('No request with reference ' + ref + '.')
    return request


def request_history(state, ref):
    request = request_details(state, ref)
    return {'ref': ref, 'broker': state['brokers'][request['broker']]['name'], 'state': request['state'],
            'meaning': STATE_WORDS[request['state']], 'sent_at': utc_date(request.get('sent_at')), 'due_at': utc_date(request.get('due_at')),
            'listings': request.get('listings', []),
            'evidence': [{'number': i, **event} for i, event in enumerate(request.get('evidence', []), 1)],
            'log': request.get('log', [])}


LISTING_PAGE_LIMIT = 1024 * 1024
LISTING_RUN_LIMIT = 5
LISTING_CHALLENGE = re.compile(
    r'\b(?:verify (?:that )?you are human|prove you are human|checking your browser|'
    r'(?:solve|complete) (?:the |a )?captcha|access denied|enable javascript and cookies to continue)\b'
)


def listing_url(url):
    try:
        parts = urllib.parse.urlsplit(url)
        host, port = parts.hostname or '', parts.port
    except ValueError:
        raise Oops('Use the exact public HTTPS address of the listing.')
    if (parts.scheme != 'https' or port not in (None, 443) or parts.username is not None
            or '#' in url or re.search(r'[^!-~]|\\', url)
            or not re.fullmatch(r'(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*', host)):
        raise Oops('Use the exact public HTTPS address, with no login credentials or fragment.')
    return urllib.parse.urlunsplit(('https', host, parts.path or '/', parts.query, ''))


def listing_text(text):
    return ' '.join(text.casefold().split())


def register_listing(state, ref, url, markers, absent=''):
    request = request_details(state, ref)
    url = listing_url(url)
    markers = sorted({listing_text(marker) for marker in markers})
    absent = listing_text(absent)
    if not markers or '' in markers or absent in markers:
        raise Oops('Give distinctive text from the listing and, optionally, different text from its not-found page.')
    listings = request.setdefault('listings', [])
    for existing in listings:
        if existing['url'] == url and existing['markers'] == markers and existing['absent'] == absent:
            return existing
    listing = {'id': secrets.token_hex(8), 'url': url, 'markers': markers, 'absent': absent}
    request['listings'] = [existing for existing in listings if existing['url'] != url] + [listing]
    return listing


def remove_listing(state, ref, url):
    request, url = request_details(state, ref), listing_url(url)
    listings = request.get('listings', [])
    request['listings'] = [listing for listing in listings if listing['url'] != url]
    return {'url': url, 'removed': len(request['listings']) < len(listings)}


class PublicListingConnection(http.client.HTTPSConnection):
    def connect(self):
        # Connect to the checked address, keeping the hostname for TLS and the HTTP Host header.
        addresses = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
        public = list(dict.fromkeys(address[0] for _, _, _, _, address in addresses
                                   if ipaddress.ip_address(address[0]).is_global and not ipaddress.ip_address(address[0]).is_multicast))
        if not public:
            raise OSError('The listing host has no public address.')
        context = ssl.create_default_context()
        for address in public[:3]:
            try:
                raw_socket = socket.create_connection((address, self.port), timeout=self.timeout)
            except OSError:
                continue
            try:
                self.sock = context.wrap_socket(raw_socket, server_hostname=self.host)
            except OSError:
                raw_socket.close()
                raise
            return
        raise OSError('The public listing host could not be reached.')


class ListingPage(HTMLParser):
    VOID = frozenset('area base br col embed hr img input link meta param source track wbr'.split())
    SKIP = frozenset('head script style noscript template svg'.split())
    BREAK = frozenset('article br div h1 h2 h3 h4 h5 h6 li main p section td'.split())

    def __init__(self):
        super().__init__()
        self.skipped = []
        self.text = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        hidden = ('hidden' in attrs or attrs.get('aria-hidden') == 'true'
                  or re.search(r'(?:display\s*:\s*none|visibility\s*:\s*hidden)\b', attrs.get('style') or '', re.I))
        if tag not in self.VOID and (self.skipped or hidden or tag in self.SKIP):
            self.skipped.append(tag)
        elif tag in self.BREAK and not self.skipped:
            self.text.append(' ')

    def handle_endtag(self, tag):
        if tag in self.skipped:
            while self.skipped.pop() != tag:
                pass
        elif tag in self.BREAK and not self.skipped:
            self.text.append(' ')

    def handle_data(self, data):
        if not self.skipped:
            self.text.append(data)


def fetch_listing(url):
    parts = urllib.parse.urlsplit(url)
    connection = PublicListingConnection(parts.hostname, timeout=8)
    response = None
    try:
        path = urllib.parse.urlunsplit(('', '', parts.path, parts.query, ''))
        connection.request('GET', path, headers={'User-Agent': 'f-ck_data_brokers listing verification',
                                                  'Accept': 'text/html, text/plain;q=0.9', 'Cache-Control': 'no-cache'})
        response = connection.getresponse()
        status = response.status
        if response.headers.get('cf-mitigated', '').strip().lower() == 'challenge':
            return status, '', 'The server returned a challenge page.'
        if status not in (200, 404, 410):
            return status, '', 'HTTP ' + str(status) + ' prevents direct verification at this address.'
        media_type = response.headers.get_content_type()
        encoding = response.headers.get('Content-Encoding', 'identity').strip().lower()
        if media_type not in ('text/html', 'application/xhtml+xml', 'text/plain') or encoding != 'identity':
            return status, '', 'The response format could not be inspected.'
        body = response.read(LISTING_PAGE_LIMIT + 1)
        if len(body) > LISTING_PAGE_LIMIT:
            return status, '', 'The page exceeded the inspection size limit.'
        try:
            content = body.decode(response.headers.get_content_charset() or 'utf-8')
        except (UnicodeError, LookupError):
            return status, '', 'The response text could not be decoded.'
    finally:
        if response is not None:
            response.close()
        connection.close()
    title = ''
    if media_type == 'text/plain':
        text = listing_text(content)
    else:
        page = ListingPage()
        page.feed(content)
        page.close()
        text = listing_text(''.join(page.text))
        title_match = re.search(r'<title\b[^>]*>(.*?)</title\s*>', content, re.I | re.S)
        title = listing_text(html.unescape(title_match[1])) if title_match else ''
    if LISTING_CHALLENGE.search(text) or LISTING_CHALLENGE.search(title) or title.startswith('just a moment'):
        return status, '', 'The page asks for an access or CAPTCHA check.'
    return status, text, ''


def observe_listing(listing, seen_visible):
    try:
        status, text, reason = fetch_listing(listing['url'])
    except (OSError, http.client.HTTPException):
        return None, 'inconclusive', 'Could not retrieve the page over public HTTPS.'
    if reason:
        return status, 'inconclusive', reason
    matches = [bool(re.search(r'(?<!\w)' + re.escape(marker) + r'(?!\w)', text)) for marker in listing['markers']]
    absent_found = bool(listing['absent']) and listing['absent'] in text
    if status == 200 and all(matches) and not absent_found:
        return status, 'visible', 'All configured listing markers were found in the page text.'
    if not any(matches) and (status in (404, 410) or absent_found):
        if seen_visible:
            return status, 'not_visible', 'The URL returned HTTP ' + str(status) + '.' if status in (404, 410) else 'The configured absence message was found.'
        return status, 'inconclusive', 'The listing has no earlier visible observation for these markers.'
    return status, 'inconclusive', 'The response did not establish whether the recorded listing was visible.'


def verify_listings(state, ref=None, *, scheduled=False):
    requests = [request_details(state, ref)] if ref else state['requests'].values()
    if ref and not requests[0].get('listings'):
        raise Oops('This request has no public listing. Add an exact URL with "listing".')
    candidates = []
    yesterday = utc_date(now() - DAY)
    for request in requests:
        if scheduled and not pilot_allows(state, request['broker']):
            continue
        checks, claim = {}, None
        declared = request['state'] in ('done', 'no_record')
        for number, event in enumerate(request.get('evidence', []), 1):
            if event['event'] == 'listing_check':
                checks.setdefault(event['listing_id'], []).append(event)
            elif declared and event['event'] == 'reply' and event['kind'] == request['state'] and not event.get('review'):
                claim = number
        for listing in request.get('listings', []):
            history = checks.get(listing['id'], [])
            visible = any(event['result'] == 'visible' for event in history)
            previous = history[-1] if history else None
            if scheduled and previous:
                new_claim = declared and (previous['request_state'] != request['state'] or previous.get('claim') != claim)
                retry = previous['at'] <= yesterday and (previous['result'] == 'inconclusive'
                                                          or declared and previous['result'] == 'visible')
                if not (new_claim or retry):
                    continue
            candidates.append((previous['at'] if previous else '', request, listing, visible, claim))
    if scheduled:
        candidates = sorted(candidates, key=lambda candidate: candidate[0])[:LISTING_RUN_LIMIT]
    observations = []
    for _, request, listing, visible, claim in candidates:
        status, result, detail = observe_listing(listing, visible)
        number = add_evidence(request, now(), event='listing_check', listing_id=listing['id'], url=listing['url'],
                              request_state=request['state'], claim=claim, http_status=status, result=result, detail=detail)
        observations.append({'ref': request['ref'], 'number': number, **request['evidence'][-1]})
    return observations


def review_reply(state, ref, number, text=None):
    request = request_details(state, ref)
    evidence = request.get('evidence', [])
    if not 1 <= number <= len(evidence) or evidence[number - 1].get('review') != 'pending':
        raise Oops('No pending review with that number. Use "request ' + ref + '" to see the pending entries.')
    event = evidence[number - 1]
    if text is None:
        event['review'] = 'dismissed'
        log(request, 'Review dismissed for evidence entry ' + str(number) + '.')
        return None
    result = read_reply(state, ref, text)
    event.update(review='reviewed', reviewed_as=len(evidence))
    return result


def status(state):
    counts = {}
    for request in state['requests'].values():
        counts[request['state']] = counts.get(request['state'], 0) + 1
    brokers = state['brokers']
    review = {ref: [i for i, event in enumerate(request.get('evidence', []), 1) if event.get('review') == 'pending']
              for ref, request in state['requests'].items()}
    return {'you': (state['profile'] or {}).get('name', ''), 'brokers_known': len(brokers), 'brokers_with_email': sum(1 for b in brokers.values() if b.get('email')),
            'requests': len(state['requests']), 'by_state': {STATE_WORDS[k]: v for k, v in sorted(counts.items())},
            'review_pending': {ref: entries for ref, entries in review.items() if entries},
            'overdue': sum(1 for r in state['requests'].values() if r['state'] in ('sent', 'acknowledged', 'answered') and r['due_at'] and r['due_at'] < now()),
            'note': 'A sent letter is not a deletion. "Done" means the broker said so.'}


# ---------------------------------------------------------------- MCP, so an AI can do the boring part

TOOLS = [
    ('fdb_status', 'Where things stand: who the person is, how many brokers are known, how many letters are out and what came back.', {}, []),
    ('fdb_setup', 'Save who the person is. Ask them for every value; never guess a name, email or place. place is one of: ' + ', '.join(PLACES) + '.',
     {'name': 'Full legal name', 'email': 'Their own email address; brokers reply here, and letters are sent from it', 'email2': 'Optional second email brokers may also hold; leave out if none', 'city': 'City', 'region': 'State or province', 'country': 'Country', 'place': 'Which law applies'},
     ['name', 'email', 'place']),
    ('fdb_import_brokers', 'Download California\'s public data broker registry (several hundred brokers with privacy contacts).', {}, []),
    ('fdb_add_broker', 'Add one broker by hand. Use only a privacy email address published on the broker\'s own site.', {'name': 'Broker name', 'email': 'Privacy email address', 'website': 'Website'}, ['name', 'email']),
    ('fdb_find_brokers', 'Look through the broker list by name. Use it to show the person who is on the list before any letter is written.', {'text': 'Part of a broker name; leave out to see the first 50'}, []),
    ('fdb_skip_brokers', 'Leave out every broker whose name contains the text, so it is never written to. The person decides who gets a letter. Set undo to "yes" to put them back.', {'text': 'Part of a broker name', 'undo': '"yes" to stop skipping them'}, ['text']),
    ('fdb_write_letters', 'Write deletion and opt-out letters for brokers not yet asked. Returns each letter and its draft file. Sends nothing. Each letter gives the broker the person\'s name, email address and city, and nothing else.', {'limit': 'How many (default 20)', 'match': 'Only brokers whose name contains this text'}, []),
    ('fdb_forms', 'For brokers that answered "use our form", or publish no email address: returns each broker\'s own form page and the exact values to enter. If you have a browser tool you may open the page and fill the fields while the person watches; the person completes any CAPTCHA and presses submit themselves. Enter only the values given. Never upload an identity document. Afterwards call fdb_mark_sent.', {'limit': 'How many (default 10)', 'match': 'Only brokers whose name contains this text'}, []),
    ('fdb_form_demands_id', 'Call this when a broker\'s form will not go through without a photo of the person\'s identity document. Never upload one. The request carries on by email, or the tool says where to complain.', {'ref': 'Request reference'}, ['ref']),
    ('fdb_send', 'Send the written letters through the person\'s own free mailbox. Needs FDB_SMTP_PASS set to an app password. Ask the person before sending. Without it, give them the send page from fdb_write_letters.', {'limit': 'How many (default 20)'}, []),
    ('fdb_mark_sent', 'Record that the person sent these letters themselves.', {'refs': 'Comma-separated references, or "all"'}, ['refs']),
    ('fdb_check_inbox', 'Read the brokers\' replies from the person\'s own mailbox, the way a mail app does. It only looks: the inbox is opened read-only, messages are not marked as read, '
     'and messages are matched to the person\'s requests. Replies from the broker domain can be processed automatically when the receiving service supplies trusted authentication results. Replies that need review are listed with a request reference and evidence number for the local CLI. Any answer is written as a draft. Needs FDB_IMAP_PASS or FDB_SMTP_PASS. Never click links in a reply and never send an identity document.', {}, []),
    ('fdb_read_reply', 'Give it a broker\'s reply text. It says what the reply means and writes the answer to send, if one is needed. Never click links in a reply and never send an identity document.', {'ref': 'Request reference, like req-1a2b3c4d. Leave out if the reply text contains it.', 'text': 'The reply text, including its subject line'}, ['text']),
    ('fdb_routine', 'Do everything that needs no decision in one call: refresh the broker list, write the next letters, write reminders for late brokers and rebuild the pages. Sends nothing. Good for a regular check-in.',
     {'limit': 'How many new letters (default 20)', 'read_inbox': '"yes" to read replies from the mailbox first, as fdb_check_inbox does (needs FDB_IMAP_PASS or FDB_SMTP_PASS)'}, []),
    ('fdb_teach', 'When fdb_read_reply says "unclear" and you can see what the reply means, teach the tool so it reads the next one itself. Give the meaning and 2 to 12 plain words copied from the reply that carry it. Never include a name, number, address or link. Then read the reply again.', {'kind': 'One of: ' + ', '.join(k for k in MEANING if k != 'unclear'), 'phrase': 'A few words from the reply'}, ['kind', 'phrase']),
    ('fdb_more', 'Free official steps beyond data brokers for where the person lives: do-not-call lists, credit freezes and the like. Each was read on the official page it links to. Tell the person about them; do none of them yourself.', {}, []),
    ('fdb_apps', 'Social media, shops and big tech, with each company\'s own privacy, data download and account deletion pages. These are never written to unless the person names one: then call fdb_write_letters with match. That letter leaves the person\'s account alone. You cannot ask for an account to be deleted; only the person can.', {'text': 'Part of a company name; leave out for all'}, []),
    ('fdb_chase', 'Write reminders for brokers past their deadline, and list where to complain about the ones that refused twice.', {}, []),
]


def record_sent(state, refs):
    if refs == ['all']:
        drafts = [r['ref'] for r in state['requests'].values() if r['state'] == 'draft' and r.get('via') != 'form']
        return mark_sent(state, drafts) + clear_mail(state, lambda item: True)
    return mark_sent(state, refs)


def call_tool(name, args):
    with profile_lock():
        return call_tool_locked(name, args)


def call_tool_locked(name, args):
    state = load()
    simple = {
        'fdb_status': lambda: status(state), 'fdb_import_brokers': lambda: {**load_brokers(state), 'credit': REGISTRY_CREDIT},
        'fdb_add_broker': lambda: {'added': add_broker(state, args.get('name', ''), args.get('email', ''), args.get('website', ''))},
        'fdb_find_brokers': lambda: find_brokers(state, args.get('text', '')), 'fdb_form_demands_id': lambda: form_demands_id(state, args.get('ref', '')),
        'fdb_skip_brokers': lambda: skip_brokers(state, args.get('text', ''), str(args.get('undo', '')).strip().lower() in ('yes', 'true', '1')),
        'fdb_mark_sent': lambda: {'marked_sent': record_sent(state, [r.strip() for r in str(args.get('refs', '')).split(',') if r.strip()])},
        'fdb_read_reply': lambda: read_reply(state, str(args.get('ref', '')).strip(), args.get('text', '')),
        'fdb_routine': lambda: routine(state, int(args.get('limit') or 20), read=str(args.get('read_inbox', '')).strip().lower() in ('yes', 'true', '1')),
        'fdb_more': lambda: {'steps': more(state)}, 'fdb_apps': lambda: {'platforms': apps(state, args.get('text', ''))}, 'fdb_teach': lambda: teach(state, str(args.get('kind', '')).strip(), args.get('phrase', '')),
    }
    if name in simple:
        out = simple[name]()
    elif name == 'fdb_chase':
        out = chase(state)
        out['send_page'] = write_send_page(state)
        if any(item.get('form') for item in out['reminders']):
            out['forms_page'] = write_forms_page(state)
    elif name == 'fdb_setup':
        out = dict(set_profile(state, args.get('name', ''), args.get('email', ''), args.get('city', ''), args.get('region', ''), args.get('country', ''), args.get('place', ''), args.get('email2', '')))
        if out['place'] == 'california':
            out['tell_the_person'] = DROP_TIP
    elif name == 'fdb_write_letters':
        made = prepare(state, int(args.get('limit') or 20), args.get('match', ''))
        out = {'written': len(made), 'letters': [{'ref': r['ref'], 'to': state['brokers'][r['broker']]['email'], 'broker': state['brokers'][r['broker']]['name'], 'subject': r['subject'], 'draft': r['draft']} for r in made],
               'send_page': write_send_page(state),
               'next': 'The person opens send_page in a browser and clicks one button per letter (free, no setup), then you call fdb_mark_sent. Or use fdb_send if an app password is set.'}
    elif name == 'fdb_forms':
        prepare_forms(state, int(args.get('limit') or 10), args.get('match', ''))
        profile = need_profile(state)
        out = {'forms': [{'ref': r['ref'], 'broker': state['brokers'][r['broker']]['name'], 'form_page': form_url(state['brokers'][r['broker']]),
                          'enter': {**{key: profile[key] for key in ('name', 'email', 'email2', 'city', 'region', 'country') if key in profile}, 'request_text': r['body']}}
                         for r in available_forms(state)],
               'page_for_the_person': write_forms_page(state)}
    elif name == 'fdb_check_inbox':
        if not imap_password():
            raise Oops('Reading the mailbox from here needs FDB_IMAP_PASS or FDB_SMTP_PASS set to an app password, which only the person can create. Without it, ask them to paste each reply and use fdb_read_reply.')
        found = inbox(state)
        out = {'new_replies': len(found), 'replies': found}
        if any(item['answer'] for item in found):
            out.update(send_page=write_send_page(state), next='Answers are written, not sent. Show them to the person and ask before fdb_send.')
    elif name == 'fdb_send':
        if not os.environ.get('FDB_SMTP_PASS'):
            raise Oops('Sending from here needs FDB_SMTP_PASS set to an app password, which only the person can create. Without it, give them the send page: ' + write_send_page(state))
        out = {'sent': send_all(state, int(args.get('limit') or 20))}
    else:
        raise Oops('Unknown tool: ' + name)
    save(state)
    return out


def mcp_reply(message):
    """Answer one MCP (JSON-RPC) message. Returns None for notifications."""
    method, ident = message.get('method'), message.get('id')
    if ident is None:
        return None
    if method == 'initialize':
        asked = (message.get('params') or {}).get('protocolVersion')
        result = {'protocolVersion': asked if asked in ('2025-06-18', '2025-03-26', '2024-11-05') else '2024-11-05', 'capabilities': {'tools': {}},
                  'serverInfo': {'name': 'fuck_data_brokers', 'version': VERSION},
                  'instructions': 'Helps one person make data brokers delete their information. Start with fdb_status. Ask the person for their details; never invent them. Ask before sending email. Never send identity documents or follow links from broker replies.'}
    elif method == 'ping':
        result = {}
    elif method == 'tools/list':
        result = {'tools': [{'name': name, 'description': text, 'inputSchema': {'type': 'object', 'properties': {k: {'type': 'string', 'description': v} for k, v in fields.items()}, 'required': required}} for name, text, fields, required in TOOLS]}
    elif method == 'tools/call':
        params = message.get('params') or {}
        try:
            result = {'content': [{'type': 'text', 'text': json.dumps(call_tool(params.get('name'), params.get('arguments') or {}), indent=1, ensure_ascii=False)}], 'isError': False}
        except Exception as problem:  # the AI gets the reason, the server stays up
            result = {'content': [{'type': 'text', 'text': ('' if isinstance(problem, Oops) else 'It failed: ') + str(problem)}], 'isError': True}
    else:
        return {'jsonrpc': '2.0', 'id': ident, 'error': {'code': -32601, 'message': 'Unknown method: ' + str(method)}}
    return {'jsonrpc': '2.0', 'id': ident, 'result': result}


def mcp_serve():
    for line in filter(None, map(str.strip, sys.stdin)):
        try:
            answer = mcp_reply(json.loads(line))
        except json.JSONDecodeError:
            answer = {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'That was not JSON.'}}
        if answer is not None:
            print(json.dumps(answer), flush=True)


# ---------------------------------------------------------------- manual mode, for humans

BANNER = '''
  f*ck_data_brokers
  Because "we value your privacy" is the funniest thing a data broker ever wrote.
'''


def ask(prompt, default=''):
    answer = input(prompt + (' [' + default + ']' if default else '') + ': ').strip()
    return answer or default


def show(value):
    print(json.dumps(value, indent=1, ensure_ascii=False))


def pick_place(default):
    keys = list(PLACES)
    print('Where do you live? It decides which law your letters quote. One letter can only quote one law.')
    for number, key in enumerate(keys, 1):
        print('   ' + str(number) + '. ' + PLACES[key][0])
    while True:
        answer = ask('Pick a number', str(keys.index(default) + 1 if default in keys else len(keys))).lower()
        if answer.isdigit() and 1 <= int(answer) <= len(keys):
            return keys[int(answer) - 1]
        for key in keys:
            if answer in (key, PLACES[key][0].lower()):
                return key
        print('Pick one number from the list. If you move around, pick where you live most of the year. Not sure? Pick ' + str(len(keys)) + '.')


def do_setup(state):
    old = dict(state.get('profile') or {})
    print('\nWho are we deleting? This stays on your computer.')
    while True:
        old['name'] = ask('Your full legal name', old.get('name', ''))
        old['email'] = ask('Your email address (brokers reply here; letters are sent from this one)', old.get('email', ''))
        old['email2'] = ask('Another email brokers may have (optional; - to clear)', old.get('email2', ''))
        old['city'], old['region'], old['country'] = ask('City', old.get('city', '')), ask('State or province', old.get('region', '')), ask('Country', old.get('country', ''))
        old['place'] = pick_place(old.get('place', ''))
        try:
            set_profile(state, old['name'], old['email'], old['city'], old['region'], old['country'], old['place'], '' if old['email2'].strip() == '-' else old['email2'])
            break
        except Oops as problem:
            print('\n' + str(problem) + ' Try again; press Enter to keep an answer.\n')
    print('Saved. No street address, no birthday, no ID. They get the minimum.' + '\nLetters will list both email addresses so brokers can find either one.' * ('email2' in state['profile']))
    if old['place'] == 'california':
        print('\n' + DROP_TIP)


def do_import(state):
    print('\nFetching the list of companies that registered, in writing, as sellers of people...')
    print(json.dumps(load_brokers(state), indent=1))
    print(REGISTRY_CREDIT)


def do_letters(state, limit=20, match=None, everything=False):
    if match is None:
        match = ask('\nWrite to every broker, or only names containing a word? (Enter for every broker)')
    made = prepare(state, limit, match, everything=everything)
    if everything and made:
        print('\nYou asked for everything. A platform that gets one of these letters is asked to close your account and delete all of it. Download your data first: run "apps".')
    if not made:
        print('\nNo new letters to write. Everyone ' + ('matching "' + match + '" ' if match else '') + 'has been asked, publishes no email address (see "forms", or "apps" for a platform), or you have no brokers yet (run "brokers").')
        return
    print('\nEach letter gives the broker your name, your email address' + ('es' if need_profile(state).get('email2') else '') + ' and your city. Nothing else.')
    print('\nWrote ' + str(len(made)) + ' letters. Drafts are in ' + str(home() / 'outbox') + '\n')
    for request in made[:5]:
        broker = state['brokers'][request['broker']]
        print('  ' + request['ref'] + '  ' + broker['name'] + '  <' + broker['email'] + '>')
    if len(made) > 5:
        print('  ... and ' + str(len(made) - 5) + ' more.')
    print('\nSending costs nothing. Use the free mailbox you already have. Two ways:')
    print('  1. Open this page and click one button per letter, then run "sent all":')
    print('       ' + write_send_page(state))
    print('  2. Or run "send" and let this tool send them all. ' + SMTP_HELP)
    print('\nTip: a separate free address just for this keeps their replies out of your real inbox.')


def do_forms(state, limit=10, match=''):
    prepare_forms(state, limit, match)
    waiting = available_forms(state)
    if not waiting:
        print('\nNo form-only brokers' + (' matching "' + match + '"' if match else '') + ' waiting. Either you did them all, or run "brokers" first.')
        return
    print('\n' + str(len(waiting)) + ' brokers insist on their own form. Of course they do.')
    print('Open this page. It has each form and your details ready to paste:\n  ' + write_forms_page(state))
    print('You press submit and you do the CAPTCHA. Then run "sent" with the references you finished.')
    print('If a form demands a photo of your ID, close the tab and run "noid" with its reference. The request carries on without it.')


def do_send(state, limit=20):
    profile = need_profile(state)
    if limit <= 0 or not unsent(state):
        print('No emails selected for sending.')
        return
    if not smtp_host(profile):  # a provider it does not know (issue #44): ask, the way it asks for the password
        host = ask('Sending (SMTP) server for ' + email_domain(profile['email']) + ', from your provider\'s help pages (Enter if you do not know it)')
        if host:  # never guessed; kept for this run only, so "inbox" in the same session finds it too
            os.environ['FDB_SMTP_HOST'] = host
    user = os.environ.get('FDB_SMTP_USER') or profile['email']
    password = None if os.environ.get('FDB_SMTP_PASS') or not smtp_host(profile) else getpass.getpass('App password for ' + user + ' (not saved): ')
    done = send_all(state, limit, password)
    print(('Sent: ' + ', '.join(done) + '\nThe clock is running. They hate that.') if done else 'Nothing is waiting to be sent.')


def reply_text(file=None):
    if file:
        return Path(file).read_text(encoding='utf-8', errors='replace')
    print('Paste the reply. Finish with a line containing only a dot.')
    return ''.join(iter(lambda: (lambda line: '' if line.strip() == '.' else line)(sys.stdin.readline()), ''))


def show_reply(state, result):
    print('\n' + result['broker'] + ': ' + result['meaning'])
    if 'review' in result:
        print('Review entry ' + str(result['review']) + '. Run "request ' + result['ref'] + '" to see the evidence.')
    if result['answer']:
        answer = result['answer']
        print('\nYour answer is written. Reply to their email with this text. It is also on your send page:\n  ' + write_send_page(state) + '\n\n' + answer['body'])


def do_reply(state, ref=None, file=None):
    if ref and not file and not re.fullmatch(r'req-[0-9a-f]{8}', ref) and Path(ref).is_file():
        ref, file = None, ref  # they gave the file and left the reference to be found in it
    text = reply_text(file)
    if not ref and not find_ref(state, text) and text.strip():
        ref = ask('Which request is this about (the req-... reference in the subject line)')
    show_reply(state, read_reply(state, ref, text))


def do_review(state, ref, number, file=None, dismiss=False):
    if dismiss and file:
        raise Oops('Choose --dismiss or --file.')
    result = review_reply(state, ref, number, None if dismiss else reply_text(file))
    if result is None:
        print('Review entry ' + str(number) + ' dismissed.')
    else:
        show_reply(state, result)


def do_listing(state, ref, url, markers, absent, remove):
    if remove:
        if markers or absent:
            raise Oops('Use --remove by itself.')
        show(remove_listing(state, ref, url))
    else:
        show(register_listing(state, ref, url, markers, absent))


def do_chase(state):
    out = chase(state)
    if not out['reminders'] and not out['complaints']:
        print('\nNobody to chase today. Come back when they are late. They will be late.')
    print(''.join('\nReminder for ' + item['broker'] + (' placed on your forms page.\n' if item.get('form') else ' written.\n') for item in out['reminders']), end='')
    if any(item.get('to') for item in out['reminders']):
        print('\nSend the reminders from your send page, or run "send":\n  ' + write_send_page(state))
    if any(item.get('form') for item in out['reminders']):
        print('\nSubmit the form reminders from your forms page, then run "sent" with their references:\n  ' + write_forms_page(state))
    for item in out['complaints']:
        print('\n' + item['broker'] + ' ' + item['why'] + '.\nComplain to ' + item['regulator'] + '. ' + item['how'] + '\nInclude: ' + item['include'])


def do_inbox(state):
    profile = need_profile(state)
    imap_host(profile)
    user = os.environ.get('FDB_IMAP_USER') or os.environ.get('FDB_SMTP_USER') or profile['email']
    password = None if imap_password() else getpass.getpass('App password for ' + user + ' (not saved): ')
    found = inbox(state, password)
    print('\n\n'.join(item['broker'] + ': ' + item['meaning'] +
                       (' Review entry ' + str(item['review']) + ' of ' + item['ref'] + '.' if 'review' in item else '')
                       for item in found) or 'No new replies.')
    if any(item['answer'] for item in found):
        print('\nYour answers are written. Send them from your send page, or run "send":\n  ' + write_send_page(state))


def do_more(state):
    print('\n' + ('\n\n'.join(more(state)) or 'Nothing checked for where you live yet. The letters are still yours to send.'))


MENU = [('setup', 'Tell it who you are', do_setup), ('brokers', 'Get the list of data brokers', do_import), ('letters', 'Write the deletion letters', do_letters),
        ('send', 'Send them from here (optional)', do_send), ('forms', 'Brokers with only a web form', do_forms), ('reply', 'A broker answered. What now?', do_reply), ('chase', 'Chase the quiet ones, complain about the rest', do_chase),
        ('status', 'Where things stand', lambda state: show(status(state))), ('more', 'More you can do for free', do_more), ('inbox', 'Read their replies from my mailbox', do_inbox), ('apps', 'Social media, shops and big tech', lambda state: show(apps(state)))]


def explain(problem):
    return 'Your email provider refused that password. It wants an app password, not your normal one. ' + SMTP_HELP if isinstance(problem, smtplib.SMTPAuthenticationError) else 'That did not work: ' + str(problem)


def attempt(action, gap=''):
    try:
        return action() and 0 or 0  # whatever a command returns, working is 0
    except Oops as problem:
        print(gap + str(problem))
    except (EOFError, KeyboardInterrupt):
        print('\nStopped. Nothing was lost.')
        return 130
    except (OSError, smtplib.SMTPException) as problem:
        print(gap + explain(problem))
    return 1


def menu():
    print(BANNER)
    while True:
        print('\n' + ''.join('  ' + str(number) + '. ' + label + '\n' for number, (_, label, _) in enumerate(MENU, 1)) + '  0. Quit')
        try:
            choice = input('\nPick a number: ').strip()
        except (EOFError, KeyboardInterrupt):
            choice = '0'
            print()
        if choice in ('0', 'q', ''):
            print('Go outside. They cannot track that as well.')
            return
        if not choice.isdigit() or not 1 <= int(choice) <= len(MENU):
            continue
        try:
            with profile_lock():
                state = load()
                attempt(lambda: MENU[int(choice) - 1][2](state), '\n')
                save(state)
        except Oops as problem:
            print(str(problem))


# Every command: its name, what it does, and what it takes.
COMMANDS = [
    ('setup', 'tell it who you are', []), ('brokers', 'download the public list of data brokers', []),
    ('add', 'add one broker by hand', [('name', {}), ('email', {}), ('website', dict(nargs='?', default=''))]),
    ('letters', 'write deletion letters as drafts', [('--limit', dict(type=int, default=20)), ('--match', dict(default='', help='only brokers whose name contains this text')), ('--everything', dict(action='store_true', help='for a platform you name with --match: ask for all of it, your account included'))]),
    ('apps', 'social media, shops and big tech: their pages, and how to write to one', [('text', dict(nargs='?', default=''))]),
    ('find', 'look through the broker list by name', [('text', dict(nargs='?', default=''))]),
    ('pilot', 'review or approve up to five exact broker IDs for this profile', [('ids', dict(nargs='*', help='IDs from find, replaces the current selection')), ('--pause', dict(action='store_true', help='empty the selection while keeping the profile restricted'))]),
    ('skip', 'never write to brokers whose name contains this text', [('text', {}), ('--undo', dict(action='store_true', help='stop skipping them'))]),
    ('noid', 'a form demanded your ID: carry the request on without it', [('ref', {})]),
    ('send', 'send the drafts from your own mailbox', [('--limit', dict(type=int, default=20, help='maximum total emails, including follow-ups (default 20)'))]),
    ('forms', 'brokers with no email: their form and your details, ready to paste', [('--limit', dict(type=int, default=10)), ('--match', dict(default='', help='only brokers whose name contains this text'))]),
    ('update-list', '(maintainers) write the bundled brokers.json', [('file', dict(nargs='?', default=str(BUNDLED_LIST))), ('--from', dict(dest='files', action='append', default=[], metavar='KEY=FILE', help='a registry file downloaded by hand, for example or=oregon.csv'))]),
    ('sent', 'record that you sent drafts yourself', [('refs', dict(nargs='+', help='references, or "all"'))]),
    ('reply', 'read a broker reply and get your answer', [('ref', dict(nargs='?', help='the req-... reference; leave out if the reply contains it')), ('file', dict(nargs='?', help='file with the reply text; otherwise paste it'))]),
    ('request', 'show the local evidence and review entries for a request', [('ref', {})]),
    ('review', 'classify a pending reply after checking it, or dismiss it', [('ref', {}), ('number', dict(type=int)), ('--file', dict(help='file with the full verified reply; otherwise paste it')), ('--dismiss', dict(action='store_true', help='dismiss the entry without changing the request outcome'))]),
    ('listing', 'register or remove an exact public listing URL for this request', [('ref', {}), ('url', {}), ('--match', dict(action='append', default=[], help='distinctive visible text, repeat for more than one required marker')), ('--absent', dict(default='', help='exact text that the site shows when this listing is gone')), ('--remove', dict(action='store_true', help='stop checking this URL and keep its evidence'))]),
    ('verify', 'check the registered public listing URLs and save the result', [('ref', {})]),
    ('chase', 'reminders and complaint routes', []), ('share', 'print what you taught it, with nothing about you in it, to post as an issue', []),
    ('teach', 'it misread a reply: tell it what a few words meant, and it reads the next one itself', [('kind', {}), ('phrase', {})]),
    ('auto', 'the whole routine in one command; put it on a schedule', [('--limit', dict(type=int, default=20, help='maximum new letters and maximum total emails sent per run (default 20)')), ('--send', dict(action='store_true', help='also send, using the app password in FDB_SMTP_PASS')), ('--inbox', dict(action='store_true', help='also read replies, using FDB_IMAP_PASS or FDB_SMTP_PASS')), ('--verify', dict(action='store_true', help='also check registered listing URLs when verification is due'))]),
    ('inbox', 'read the brokers\' replies straight from your own mailbox; it only looks', []),
    ('status', 'where things stand', []), ('more', 'free official steps beyond brokers, for where you live', []), ('mcp', 'run as an MCP server for your AI', []),
]


def do_update_list(args):
    try:
        files = dict(item.split('=', 1) for item in args.files)
        if any(key not in [source['key'] for source in SOURCES] for key in files) or any('=' not in item for item in args.files):
            raise Oops('Use --from KEY=FILE with one of: ' + ', '.join(source['key'] for source in SOURCES))
        report = write_list(args.file, files)
    except (Oops, ValueError) as problem:
        print(str(problem))
        return 1
    print(''.join(label + name + '\n' for label, key in (('new:  ', 'new'), ('gone: ', 'gone'), ('problem: ', 'problems')) for name in report[key]) + report['line'])
    return 0


def do_find(state, text):
    found = find_brokers(state, text)
    print(''.join('  ' + broker['id'] + '  ' + broker['name'] + '  <' + (broker['email'] or 'no email, form only') + '>  ' + broker['status'] + '\n' for broker in found['brokers'])
          + str(found['matching']) + ' brokers match.' + (' Showing the first 50.' if found['matching'] > 50 else ''))


def do_pilot(state, keys, pause=False):
    if pause and keys:
        raise Oops('Use --pause by itself.')
    if pause or keys:
        configure_pilot(state, keys)
    show(pilot_report(state))


def do_skip(state, text, undo):
    names = skip_brokers(state, text, undo)['brokers']
    print(('No longer skipping ' if undo else 'Skipping ') + str(len(names)) + ' brokers' + (': ' + ', '.join(names[:8]) + (' ...' if len(names) > 8 else '') if names else '.'))


def do_noid(state, ref):
    result = form_demands_id(state, ref)
    print('\n' + result['broker'] + ': ' + result['meaning'])
    if result.get('answer'):
        print('\nYour answer is written and on your send page:\n  ' + write_send_page(state) + '\n\n' + result['answer']['body'])


def do_auto(state, limit, send, read, verify=False):
    done = routine(state, limit, send, read, verify)
    for label, value, page in [('Brokers new to the list: ', done['new_brokers'], None), ('Letters written:         ', done['letters_written'], None), ('Reminders written:       ', done['reminders_written'], None),
                               ('Sent:                    ', sum('(bounced' not in s for s in done['sent']), None), ('Waiting for you to send: ', done['waiting_to_send'], 'send_page'), ('Forms waiting for you:   ', done['forms_waiting'], 'forms_page')]:
        print(label + str(value) + ('   ' + done[page] if page and value else ''))
    if done['complaints_ready']:
        print('Brokers to complain about: ' + str(done['complaints_ready']) + '   run "chase" to see where')
    if verify:
        checks = done['listing_checks']
        counts = ', '.join(str(sum(check['result'] == result for check in checks)) + ' ' + label
                           for result, label in [('visible', 'visible'), ('not_visible', 'no longer visible'), ('inconclusive', 'inconclusive')])
        print('Listing checks: ' + counts + '. Run "request" with a reference to see the observations.')
    print('\n'.join(done['notes']), end='\n' if done['notes'] else '')


def main(argv=None):
    parser = argparse.ArgumentParser(prog='fuck_data_brokers', description='Make data brokers delete you. Run with no command for the menu.')
    sub = parser.add_subparsers(dest='command')
    for name, text, takes in COMMANDS:
        command = sub.add_parser(name, help=text)
        for flag, options in takes:
            command.add_argument(flag, **options)
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # a console that cannot print a broker's fancy apostrophe must not crash the tool
        try:
            stream.reconfigure(errors='replace')
        except (AttributeError, ValueError):
            pass
    if args.command in (None, 'mcp', 'update-list'):
        return menu() if not args.command else mcp_serve() if args.command == 'mcp' else do_update_list(args)
    if args.command == 'request':
        return attempt(lambda: show(request_history(load(), args.ref)))
    try:
        with profile_lock():
            return run_command(args, load())
    except (Oops, OSError) as problem:
        print(str(problem) if isinstance(problem, Oops) else explain(problem))
        return 1


def run_command(args, state):
    run = {
        'setup': lambda: do_setup(state), 'brokers': lambda: do_import(state), 'chase': lambda: do_chase(state), 'status': lambda: show(status(state)), 'more': lambda: do_more(state),
        'pilot': lambda: do_pilot(state, args.ids, args.pause),
        'add': lambda: print('Added ' + add_broker(state, args.name, args.email, args.website)),
        'letters': lambda: do_letters(state, args.limit, args.match, args.everything), 'apps': lambda: show(apps(state, args.text)), 'find': lambda: do_find(state, args.text), 'skip': lambda: do_skip(state, args.text, args.undo),
        'noid': lambda: do_noid(state, args.ref), 'send': lambda: do_send(state, args.limit), 'forms': lambda: do_forms(state, args.limit, args.match),
        'sent': lambda: print('Marked as sent: ' + (', '.join(record_sent(state, args.refs)) or 'nothing')), 'reply': lambda: do_reply(state, args.ref, args.file), 'auto': lambda: do_auto(state, args.limit, args.send, args.inbox, args.verify), 'inbox': lambda: do_inbox(state),
        'review': lambda: do_review(state, args.ref, args.number, args.file, args.dismiss),
        'listing': lambda: do_listing(state, args.ref, args.url, args.match, args.absent, args.remove),
        'verify': lambda: show(verify_listings(state, args.ref)),
        'teach': lambda: print('Learned. Rules you taught it: ' + str(teach(state, args.kind, args.phrase)['rules_you_taught']) + '. Run "share" to give them to everyone.'),
        'share': lambda: print('\n'.join(share(state)) or 'Nothing taught yet.'),
    }
    outcome = attempt(run[args.command])
    save(state)
    return outcome


if __name__ == '__main__':
    sys.exit(main() or 0)
