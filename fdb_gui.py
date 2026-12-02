"""Windows desktop client for a local data removal pilot."""

import argparse
import email.policy
import imaplib
import json
import os
import re
import secrets
import smtplib
import ssl
import sys
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog, ttk
except ImportError:
    tk = None

import fuck_data_brokers as core


@dataclass(frozen=True)
class BridgeSettings:
    user: str = ''
    certificate: str = ''
    smtp_port: int = 1025
    imap_port: int = 1143
    smtp_tls: str = 'starttls'
    imap_tls: str = 'starttls'

    def endpoint(self, protocol, alias):
        user = self.user.strip() or alias
        certificate = Path(self.certificate).expanduser()
        if not self.certificate.strip() or not certificate.is_file():
            raise core.Oops('Seleciona o certificado público PEM exportado pelo Proton Bridge.')
        port = getattr(self, protocol + '_port')
        mode = getattr(self, protocol + '_tls')
        if not 1 <= port <= 65535 or mode not in ('starttls', 'ssl'):
            raise core.Oops('Confirma a porta e o modo TLS nas definições do Bridge.')
        return core.MailEndpoint('127.0.0.1', port, mode, user, str(certificate.resolve()))


@dataclass(frozen=True)
class MailTest:
    token: str
    sender: str
    recipient: str


def describe_error(problem, password=''):
    detail = str(problem)
    if detail.startswith('This profile is busy'):
        return 'O perfil está ocupado noutra operação. Tenta novamente quando terminar.'
    if isinstance(problem, smtplib.SMTPAuthenticationError) or (
            isinstance(problem, imaplib.IMAP4.error) and 'STARTTLS' not in detail.upper()) or (
            detail.startswith('Your mailbox said no') and ('no such user' in detail.lower() or 'authentication' in detail.lower())):
        return 'O Bridge recusou o acesso. Confirma o utilizador e a palavra-passe nos detalhes da caixa.'
    if isinstance(problem, ssl.SSLCertVerificationError):
        return 'O certificado apresentado pelo Bridge não pôde ser validado. Confirma o ficheiro PEM exportado e o modo TLS.'
    if isinstance(problem, (ConnectionError, TimeoutError)):
        return 'A ligação ao Bridge falhou ou expirou. Confirma que está aberto e que as portas e o modo TLS estão corretos.'
    if isinstance(problem, json.JSONDecodeError):
        return 'Um ficheiro do perfil tem JSON inválido. Confirma se escolheste a pasta certa.'
    if password:
        detail = detail.replace(password, '[oculto]')
    return detail or 'A operação falhou.'


class PilotController:
    def __init__(self, directory):
        self.directory = Path(directory).expanduser().resolve()

    def state(self):
        with core.profile_at(self.directory):
            return core.load()

    def settings(self):
        path = self.directory / 'gui_settings.json'
        if not path.exists():
            return BridgeSettings()
        return BridgeSettings(**json.loads(path.read_text(encoding='utf-8')))

    def update(self, action):
        with core.profile_at(self.directory), core.profile_lock():
            state = core.load()
            result = action(state)
            core.save(state)
            return result

    def save_setup(self, profile, settings):
        def action(state):
            core.set_profile(state, **profile)
            smtp = settings.endpoint('smtp', profile['email'])
            settings.endpoint('imap', profile['email'])
            path = self.directory / 'gui_settings.json'
            temporary = path.with_suffix('.tmp')
            values = dict(asdict(settings), certificate=smtp.cafile)
            temporary.write_text(json.dumps(values, ensure_ascii=False, indent=2), encoding='utf-8')
            os.replace(temporary, path)
        self.update(action)


    @staticmethod
    def check_connections(alias, settings, password):
        profile = {'email': alias}
        results = {}
        for protocol, session in [('smtp', core.smtp_session), ('imap', core.imap_session)]:
            try:
                with session(profile, password, endpoint=settings.endpoint(protocol, alias)):
                    pass
                results[protocol] = 'Ligação segura e autenticação confirmadas.'
            except (OSError, smtplib.SMTPException, imaplib.IMAP4.error, core.Oops) as problem:
                results[protocol] = describe_error(problem, password)
        return results

    @staticmethod
    def send_test(alias, recipient, settings, password):
        alias, recipient = alias.strip().lower(), recipient.strip().lower()
        if not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', recipient) or recipient == alias:
            raise core.Oops('Indica outra caixa de e-mail que controlas.')
        test = MailTest('FDB-TEST-' + secrets.token_hex(8), alias, recipient)
        profile = {'email': alias}
        item = {'to': recipient, 'subject': 'Teste Proton Bridge [' + test.token + ']',
                'body': 'Este é um teste de ligação ao Proton Bridge. Responde mantendo o assunto para confirmar a receção.'}
        accepted = []
        core.smtp_send(profile, [item], password, lambda _, bounced=False: accepted.append(not bounced),
                       endpoint=settings.endpoint('smtp', alias))
        if accepted != [True]:
            raise core.Oops('O SMTP recusou o destinatário de teste.')
        return test

    @staticmethod
    def find_test(test, settings, password):
        alias = test.sender
        with core.imap_session({'email': alias}, password, endpoint=settings.endpoint('imap', alias)) as box:
            code, data = box.uid('SEARCH', None, 'HEADER', 'Subject', '"' + test.token + '"')
            if code != 'OK':
                raise core.Oops('A pesquisa na Caixa de entrada foi recusada pelo IMAP.')
            ids = [uid for uid in (data[0] or b'').split() if uid.isdigit()] if data else []
            if not ids:
                return False
            code, messages = box.uid('FETCH', b','.join(ids), '(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])')
            if code != 'OK':
                raise core.Oops('O IMAP recusou a leitura dos cabeçalhos da resposta de teste.')
            for entry in messages:
                if isinstance(entry, tuple):
                    headers = email.message_from_bytes(entry[1], policy=email.policy.default)
                    sender = headers['From']
                    addresses = getattr(sender, 'addresses', ())
                    if (len(addresses) == 1 and addresses[0].addr_spec.lower() == test.recipient
                            and '[' + test.token + ']' in str(headers['Subject'] or '')):
                        return True
        return False

    @staticmethod
    def contacts(state, keys):
        contacts = []
        for key in keys:
            broker = state['brokers'].get(key)
            if broker is None:
                raise core.Oops('Um broker deixou de estar disponível no catálogo.')
            contacts.append((key, broker['name'], core.pilot_destination(broker, 'email'), core.form_url(broker)))
        return contacts

    def approve(self, contacts):
        def action(state):
            core.need_profile(state)
            keys = [contact[0] for contact in contacts]
            if self.contacts(state, keys) != contacts:
                raise core.Oops('Os contactos mudaram. Revê a seleção e confirma novamente.')
            core.configure_pilot(state, keys)
        self.update(action)

    def prepare(self):
        def action(state):
            if not state.get('pilot'):
                raise core.Oops('Aprova pelo menos um broker no piloto.')
            return len(core.prepare(state, core.PILOT_LIMIT)) + len(core.prepare_forms(state, core.PILOT_LIMIT))
        return self.update(action)

    @staticmethod
    def preview(state):
        if not state.get('pilot'):
            return []
        sender = core.need_profile(state)['email']
        return [dict(item, sender=sender) for item in core.mail_batch(state, core.PILOT_LIMIT)]

    def send(self, preview, settings, password):
        with core.profile_at(self.directory), core.profile_lock():
            state = core.load()
            if not preview or preview != self.preview(state):
                raise core.Oops('A fila mudou. Revê o lote atualizado antes de voltar a confirmar.')
            alias = core.need_profile(state)['email']
            return core.send_all(state, core.PILOT_LIMIT, password, endpoint=settings.endpoint('smtp', alias))

    def inbox(self, settings, password):
        with core.profile_at(self.directory), core.profile_lock():
            state = core.load()
            if not state.get('pilot'):
                raise core.Oops('Aprova pelo menos um broker antes de ler as respostas do piloto.')
            alias = core.need_profile(state)['email']
            try:
                return core.inbox(state, password, endpoint=settings.endpoint('imap', alias))
            finally:
                core.save(state)

    def form(self, ref):
        state = self.state()
        request = next((request for request in core.available_forms(state)
                        if request['ref'] == ref and state.get('pilot')), None)
        if not request:
            raise core.Oops('O formulário deixou de estar pendente ou aprovado.')
        return core.form_url(state['brokers'][request['broker']]), request['body'], core.need_profile(state)

    def record_form(self, ref, expected_url):
        def action(state):
            request = core.request_details(state, ref)
            key = request['broker']
            if (not state.get('pilot') or not core.form_waiting(request) or not core.pilot_allows(state, key, 'form')
                    or core.form_url(state['brokers'][key]) != expected_url):
                raise core.Oops('O formulário deixou de estar pendente ou aprovado. Abre-o novamente para rever o destino.')
            core.mark_request_sent(state, request)
        self.update(action)


STATE_LABELS = {
    'draft': 'Rascunho', 'sent': 'A aguardar resposta', 'acknowledged': 'Receção confirmada',
    'answered': 'Resposta preparada', 'form': 'Formulário pendente', 'refused': 'Recusado',
    'id_wall': 'Formulário exige identificação', 'bounced': 'Falha de entrega',
    'done': 'Apagamento declarado', 'no_record': 'Ausência de registos declarada',
}
OBSERVATION_LABELS = {'visible': 'Visível', 'not_visible': 'Já não visível', 'inconclusive': 'Inconclusiva'}


class PilotWindow:
    def __init__(self, root, controller):
        self.root, self.controller = root, controller
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.busy = False
        self.test = None
        self.password = tk.StringVar()
        self.status = tk.StringVar(value='Pronto')
        self.test_status = tk.StringVar(value='A aguardar um envio de teste.')
        self.selection = []
        self.fields = {}
        self.snapshot = {'profile': None, 'brokers': {}, 'requests': {}}
        root.title('Pedidos de privacidade')
        root.geometry('1100x790')
        root.minsize(890, 685)
        root.protocol('WM_DELETE_WINDOW', self.close)
        self.configure_style()
        container = ttk.Frame(root, padding=(24, 18))
        container.pack(fill='both', expand=True)
        ttk.Label(container, text='Pedidos de privacidade', style='Title.TLabel').pack(anchor='w')
        ttk.Label(container, text=str(controller.directory), style='Muted.TLabel').pack(anchor='w', pady=(2, 14))
        notebook = ttk.Notebook(container)
        notebook.pack(fill='both', expand=True)
        for title, build in [('Configuração', self.setup_tab), ('Teste de correio', self.test_tab),
                             ('Piloto', self.pilot_tab), ('Acompanhamento', self.history_tab)]:
            tab = ttk.Frame(notebook, padding=16)
            notebook.add(tab, text=title)
            build(tab)
        ttk.Label(container, textvariable=self.status, style='Muted.TLabel', wraplength=800).pack(anchor='w', pady=(10, 0))
        self.refresh()
        self.load_fields()

    def configure_style(self):
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('.', font=('Segoe UI', 10), background='#eef3f6', foreground='#162b38')
        style.configure('Title.TLabel', font=('Segoe UI Semibold', 24), foreground='#11374a')
        style.configure('Muted.TLabel', foreground='#435d6b')
        style.configure('TNotebook.Tab', padding=(15, 8))
        style.map('TNotebook.Tab', background=[('selected', '#ffffff')], foreground=[('selected', '#0b4e60')])
        style.configure('TEntry', fieldbackground='#ffffff', padding=4)
        style.configure('TCombobox', fieldbackground='#ffffff', padding=4)
        style.configure('TButton', padding=(10, 6))
        style.configure('Primary.TButton', background='#176171', foreground='#ffffff')
        style.map('Primary.TButton', background=[('active', '#0d4c5c')], foreground=[('active', '#ffffff')])
        style.configure('Treeview', background='#ffffff', fieldbackground='#ffffff', rowheight=27, borderwidth=0)
        style.map('Treeview', background=[('selected', '#c4e7ed')], foreground=[('selected', '#122e3d')])

    def field(self, parent, row, key, label, values=None, column=0):
        ttk.Label(parent, text=label).grid(row=row, column=column, sticky='w', padx=(0, 8), pady=3)
        variable = self.fields[key] = tk.StringVar()
        widget = (ttk.Entry(parent, textvariable=variable) if values is None else
                  ttk.Combobox(parent, textvariable=variable, values=values, state='readonly'))
        widget.grid(row=row, column=column + 1, sticky='ew', pady=3, padx=(0, 12))

    @staticmethod
    def button(parent, label, action, primary=False):
        style = 'Primary.TButton' if primary else 'TButton'
        return ttk.Button(parent, text=label, command=action, style=style)

    def setup_tab(self, tab):
        tab.columnconfigure((1, 3), weight=1)
        ttk.Label(tab, text='Perfil do piloto', font=('Segoe UI Semibold', 13)).grid(row=0, columnspan=4, sticky='w')
        self.field(tab, 1, 'name', 'Nome completo')
        self.field(tab, 1, 'email', 'Endereço Proton adicional', column=2)
        self.field(tab, 2, 'city', 'Cidade')
        self.field(tab, 2, 'country', 'País', column=2)
        self.field(tab, 3, 'region', 'Região')
        self.field(tab, 3, 'email2', 'Segundo e-mail (opcional)', column=2)
        self.place_keys = {('Portugal / Espaço Económico Europeu' if code == 'eu' else label): code
                           for code, (label, _) in core.PLACES.items()}
        self.field(tab, 4, 'place', 'Jurisdição', tuple(self.place_keys))

        ttk.Separator(tab).grid(row=5, columnspan=4, sticky='ew', pady=12)
        ttk.Label(tab, text='Proton Mail Bridge', font=('Segoe UI Semibold', 13)).grid(row=6, columnspan=4, sticky='w')
        self.field(tab, 7, 'user', 'Utilizador do Bridge')
        self.field(tab, 7, 'certificate', 'Certificado público', column=2)
        self.button(tab, 'Selecionar cert.pem', self.choose_certificate).grid(row=8, column=3, sticky='w', pady=(0, 4))
        self.field(tab, 9, 'smtp_port', 'Porta SMTP')
        self.field(tab, 9, 'smtp_tls', 'Modo SMTP', ('starttls', 'ssl'), column=2)
        self.field(tab, 10, 'imap_port', 'Porta IMAP')
        self.field(tab, 10, 'imap_tls', 'Modo IMAP', ('starttls', 'ssl'), column=2)
        ttk.Label(tab, text='Palavra-passe da sessão').grid(row=11, column=0, sticky='w', pady=3)
        ttk.Entry(tab, textvariable=self.password, show='•').grid(row=11, column=1, sticky='ew', padx=(0, 12))
        self.button(tab, 'Esquecer palavra-passe', lambda: self.password.set('')).grid(row=11, column=2, sticky='w')
        actions = ttk.Frame(tab)
        actions.grid(row=12, columnspan=4, sticky='w', pady=10)
        self.button(actions, 'Guardar configuração', self.save_setup, True).pack(side='left', padx=(0, 8))
        self.button(actions, 'Testar ligações', self.check_connections).pack(side='left')
        self.connection_status = tk.StringVar(value='')
        ttk.Label(tab, textvariable=self.connection_status, wraplength=810, justify='left').grid(row=13, columnspan=4, sticky='w')

    def test_tab(self, tab):
        ttk.Label(tab, text='Teste de envio e receção', font=('Segoe UI Semibold', 13)).pack(anchor='w')
        ttk.Label(tab, text='Envia para outra caixa que controlas. Confirma o remetente nessa caixa e responde mantendo a referência no assunto.',
                  wraplength=780, style='Muted.TLabel').pack(anchor='w', pady=(5, 14))
        self.test_recipient = tk.StringVar()
        ttk.Label(tab, text='Endereço da segunda caixa').pack(anchor='w')
        ttk.Entry(tab, textvariable=self.test_recipient, width=48).pack(anchor='w', pady=(4, 12))
        actions = ttk.Frame(tab)
        actions.pack(anchor='w')
        self.button(actions, 'Enviar mensagem de teste', self.send_test, True).pack(side='left', padx=(0, 8))
        self.button(actions, 'Procurar resposta', self.find_test).pack(side='left')
        ttk.Label(tab, textvariable=self.test_status, wraplength=790, justify='left').pack(anchor='w', pady=18)

    @staticmethod
    def table(parent, columns, selectmode='browse', height=7):
        wrapper = ttk.Frame(parent)
        tree = ttk.Treeview(wrapper, columns=tuple(columns), show='headings', selectmode=selectmode, height=height)
        for code, (label, width) in columns.items():
            tree.heading(code, text=label)
            tree.column(code, width=width, minwidth=65)
        scrollbar = ttk.Scrollbar(wrapper, orient='vertical', command=tree.yview)
        tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side='right', fill='y')
        tree.pack(side='left', fill='both', expand=True)
        return wrapper, tree

    @staticmethod
    def text_area(parent, height=8):
        wrapper = ttk.Frame(parent)
        widget = tk.Text(wrapper, font=('Segoe UI', 10), wrap='word', height=height, padx=8, pady=6,
                         background='#ffffff', foreground='#162b38', relief='flat')
        scrollbar = ttk.Scrollbar(wrapper, orient='vertical', command=widget.yview)
        widget.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side='right', fill='y')
        widget.pack(side='left', fill='both', expand=True)
        return wrapper, widget

    @staticmethod
    def show_text(widget, text):
        widget.configure(state='normal')
        widget.delete('1.0', 'end')
        widget.insert('1.0', text)
        widget.configure(state='disabled')

    def pilot_tab(self, tab):
        controls = ttk.Frame(tab)
        controls.pack(fill='x')
        self.query = tk.StringVar()
        search = ttk.Entry(controls, textvariable=self.query)
        search.pack(side='left', fill='x', expand=True)
        search.bind('<Return>', lambda _: self.refresh_catalog())
        self.button(controls, 'Pesquisar', self.refresh_catalog).pack(side='left', padx=6)
        self.button(controls, 'Atualizar catálogo', self.update_catalog).pack(side='left')
        columns = {'name': ('Broker', 240), 'contact': ('E-mail ou formulário', 470), 'status': ('Estado', 150)}
        wrap, self.catalog = self.table(tab, columns, 'extended', height=6)
        wrap.pack(fill='both', expand=True, pady=(8, 4))
        self.catalog_summary = tk.StringVar()
        ttk.Label(tab, textvariable=self.catalog_summary, style='Muted.TLabel').pack(anchor='w')
        self.button(tab, 'Adicionar à seleção', self.add_selection).pack(anchor='w', pady=5)

        ttk.Label(tab, text='Seleção do piloto', font=('Segoe UI Semibold', 12)).pack(anchor='w')
        wrap, self.approved = self.table(tab, columns, 'extended', height=4)
        wrap.pack(fill='x', pady=(5, 5))
        controls = ttk.Frame(tab)
        controls.pack(fill='x')
        self.button(controls, 'Remover da seleção', self.remove_selection).pack(side='left', padx=(0, 5))
        self.button(controls, 'Aprovar contactos', self.approve, True).pack(side='left', padx=(0, 5))
        self.button(controls, 'Pausar piloto', self.pause).pack(side='left')
        ttk.Separator(tab).pack(fill='x', pady=9)
        actions = ttk.Frame(tab)
        actions.pack(fill='x')
        self.button(actions, 'Preparar rascunhos', self.prepare).pack(side='left', padx=(0, 5))
        self.button(actions, 'Rever lote de e-mails', self.preview).pack(side='left', padx=(0, 5))
        self.button(actions, 'Ver formulários', self.show_forms).pack(side='left')

    def history_tab(self, tab):
        controls = ttk.Frame(tab)
        controls.pack(fill='x')
        self.button(controls, 'Ler respostas', self.read_inbox, True).pack(side='left', padx=(0, 5))
        self.button(controls, 'Preparar seguimentos', self.chase).pack(side='left')
        wrap, self.requests = self.table(tab, {'broker': ('Broker', 250), 'state': ('Estado do pedido', 240),
                                              'due': ('Prazo (UTC)', 170), 'review': ('Por rever', 90)}, height=7)
        wrap.pack(fill='x', pady=8)
        self.requests.bind('<<TreeviewSelect>>', lambda _: self.show_history())
        wrap, self.history = self.text_area(tab, height=10)
        wrap.pack(fill='both', expand=True)
        controls = ttk.Frame(tab)
        controls.pack(fill='x', pady=(8, 0))
        for text, action in [('Rever resposta', self.review), ('Registar ficha pública', self.register_listing),
                             ('Verificar fichas', self.verify), ('Remover ficha', self.remove_listing)]:
            self.button(controls, text, action).pack(side='left', padx=(0, 5))

    def run(self, label, action, on_result=None, password='', refresh=True):
        if self.busy:
            self.status.set('Já há uma operação em curso.')
            return
        self.busy = True
        self.status.set(label)
        future = self.worker.submit(action)

        def finish():
            if not future.done():
                self.root.after(70, finish)
                return
            self.busy = False
            try:
                result = future.result()
                if refresh:
                    self.refresh()
                self.status.set('Concluído')
                if on_result:
                    on_result(result)
            except Exception as problem:
                if refresh:
                    self.refresh()
                self.status.set('A operação terminou com um erro.')
                messagebox.showerror('Pedidos de privacidade', describe_error(problem, password), parent=self.root)
        self.root.after(70, finish)

    def close(self):
        if self.busy:
            self.status.set('Aguarda que a operação em curso termine para fechar.')
            return
        self.password.set('')
        self.worker.shutdown(wait=False)
        self.root.destroy()

    def refresh(self):
        try:
            self.snapshot = self.controller.state()
        except (OSError, ValueError) as problem:
            self.status.set(describe_error(problem))
            return
        self.refresh_catalog()
        self.refresh_selection()
        selected = self.selected_request()
        self.requests.delete(*self.requests.get_children())
        pending = core.status(self.snapshot)['review_pending']
        for ref, request in reversed(tuple(self.snapshot['requests'].items())):
            broker = self.snapshot['brokers'][request['broker']]['name']
            state = STATE_LABELS.get(request['state'], request['state'])
            if core.form_waiting(request):
                state = STATE_LABELS['form']
            due = core.utc_date(request.get('due_at'))
            self.requests.insert('', 'end', iid=ref, values=(broker, state, due[:10] if due else '—', len(pending.get(ref, []))))
        if selected and self.requests.exists(selected):
            self.requests.selection_set(selected)
        self.show_history()

    def load_fields(self):
        profile = self.snapshot.get('profile') or {}
        self.selection = list(self.snapshot.get('pilot', {}))
        self.refresh_selection()
        try:
            settings = asdict(self.controller.settings())
        except (TypeError, ValueError, OSError) as problem:
            self.status.set(describe_error(problem))
            settings = asdict(BridgeSettings())
        for key, value in {**settings, **profile}.items():
            if key in self.fields:
                self.fields[key].set(value)
        place = next((label for label, code in self.place_keys.items() if code == profile.get('place', 'eu')), '')
        self.fields['place'].set(place)
        if not settings['user'] and profile.get('email'):
            self.fields['user'].set(profile['email'])

    def choose_certificate(self):
        path = filedialog.askopenfilename(parent=self.root, title='Selecionar certificado público do Bridge',
                                         filetypes=[('Certificado PEM', '*.pem'), ('Todos os ficheiros', '*.*')])
        if path:
            self.fields['certificate'].set(path)

    def setup_values(self):
        profile = {key: self.fields[key].get().strip() for key in ('name', 'email', 'email2', 'city', 'region', 'country')}
        profile['place'] = self.place_keys.get(self.fields['place'].get(), '')
        try:
            settings = BridgeSettings(user=self.fields['user'].get().strip(),
                                      certificate=self.fields['certificate'].get().strip().strip('"'),
                                      smtp_port=int(self.fields['smtp_port'].get()), imap_port=int(self.fields['imap_port'].get()),
                                      smtp_tls=self.fields['smtp_tls'].get(), imap_tls=self.fields['imap_tls'].get())
        except ValueError as problem:
            raise core.Oops('As portas SMTP e IMAP devem ser números.') from problem
        return profile, settings

    def save_setup(self):
        try:
            profile, settings = self.setup_values()
        except core.Oops as problem:
            self.status.set(str(problem))
            return
        self.run('A guardar configuração…', lambda: self.controller.save_setup(profile, settings),
                 lambda _: self.status.set('Configuração guardada.'))

    def session_password(self):
        password = self.password.get()
        if password:
            return password
        password = simpledialog.askstring('Proton Bridge', 'Palavra-passe mostrada no Bridge', show='•', parent=self.root)
        if password:
            self.password.set(password)
        return password

    def check_connections(self):
        try:
            profile, settings = self.setup_values()
            alias = profile['email']
            if not alias:
                raise core.Oops('Indica o endereço Proton adicional.')
        except core.Oops as problem:
            self.connection_status.set(str(problem))
            return
        password = self.session_password()
        if password:
            self.connection_status.set('A testar a ligação e a autenticação…')
            self.run('A testar o Bridge…', lambda: self.controller.check_connections(alias, settings, password),
                     lambda result: self.connection_status.set('SMTP — ' + result['smtp'] + '\nIMAP — ' + result['imap']),
                     password, refresh=False)

    def saved_mail(self):
        profile = self.snapshot.get('profile')
        if not profile:
            self.status.set('Guarda primeiro o perfil no ecrã Configuração.')
            return None
        try:
            settings = self.controller.settings()
            settings.endpoint('smtp', profile['email'])
            settings.endpoint('imap', profile['email'])
        except (core.Oops, OSError, TypeError, ValueError) as problem:
            self.status.set(describe_error(problem))
            return None
        return profile['email'], settings

    def send_test(self):
        mail = self.saved_mail()
        if not mail:
            return
        alias, settings = mail
        recipient = self.test_recipient.get().strip()
        if not recipient:
            self.status.set('Indica o endereço da segunda caixa.')
            return
        if not messagebox.askokcancel('Confirmar teste', 'Remetente  ' + alias + '\nDestinatário  ' + recipient, parent=self.root):
            return
        password = self.session_password()
        if not password:
            return

        def accepted(test):
            self.test = test
            self.test_status.set('Aceite pelo SMTP.\nReferência ' + test.token +
                                 '\nResponde a partir de ' + test.recipient + ' e volta a procurar a resposta.')

        self.run('A enviar o teste…', lambda: self.controller.send_test(alias, recipient, settings, password),
                 accepted, password, refresh=False)

    def find_test(self):
        test = self.test
        if not test:
            self.status.set('Envia primeiro uma mensagem de teste nesta sessão.')
            return
        mail = self.saved_mail()
        if not mail:
            return
        alias, settings = mail
        if alias.lower() != test.sender:
            self.status.set('O endereço mudou. Envia um novo teste com o perfil atual.')
            return
        password = self.session_password()
        if password:
            def result(found):
                message = 'Resposta encontrada na Caixa de entrada.' if found else 'A resposta ainda não apareceu. Confirma a Caixa de entrada do endereço adicional e tenta novamente.'
                self.test_status.set('Aceite pelo SMTP.\nReferência ' + test.token + '\n' + message)
            self.run('A procurar a resposta de teste…', lambda: self.controller.find_test(test, settings, password),
                     result, password, refresh=False)

    def refresh_catalog(self):
        self.catalog.delete(*self.catalog.get_children())
        found = core.find_brokers(self.snapshot, self.query.get(), limit=len(self.snapshot['brokers']))
        brokers = [broker for broker in found['brokers'] if not broker['id'].startswith('app-')
                   and not self.snapshot['brokers'][broker['id']].get('same_as')]
        labels = {'skipped by you': 'Excluído', 'already asked': 'Já tem pedido', 'not asked yet': 'Disponível'}
        for broker in brokers[:100]:
            key = broker['id']
            contact = broker['email'] or core.form_url(self.snapshot['brokers'][key])
            self.catalog.insert('', 'end', iid=key, values=(broker['name'], contact, labels[broker['status']]))
        if brokers:
            self.catalog_summary.set(f'{len(brokers)} resultados. A mostrar até 100.')
        else:
            self.catalog_summary.set('Sem resultados. Atualiza o catálogo ou pesquisa outro nome.')

    def update_catalog(self):
        self.run('A atualizar o catálogo…', lambda: self.controller.update(core.load_brokers),
                 lambda result: self.status.set(f"Catálogo atualizado. {result['new']} novas entradas."))

    def refresh_selection(self):
        self.approved.delete(*self.approved.get_children())
        approval = self.snapshot.get('pilot', {})
        for key in self.selection:
            broker = self.snapshot['brokers'].get(key, {})
            address, form = core.pilot_destination(broker, 'email'), core.form_url(broker)
            current = {'email': address, 'form': form}
            status = 'Por aprovar'
            if key in approval:
                status = 'Aprovado' if approval[key] == current else 'Contacto mudou'
            self.approved.insert('', 'end', iid=key, values=(broker.get('name', key), address or form, status))

    def add_selection(self):
        selected = list(dict.fromkeys(self.selection + list(self.catalog.selection())))
        if len(selected) > core.PILOT_LIMIT:
            self.status.set(f'O piloto admite até {core.PILOT_LIMIT} brokers.')
            return
        self.selection = selected
        self.refresh_selection()

    def remove_selection(self):
        removed = set(self.approved.selection())
        self.selection = [key for key in self.selection if key not in removed]
        self.refresh_selection()
        self.status.set('Aprova a seleção atual para aplicar a alteração.')

    def approve(self):
        if not self.selection:
            self.status.set('Seleciona pelo menos um broker ou usa Pausar piloto.')
            return
        try:
            contacts = self.controller.contacts(self.snapshot, self.selection)
        except core.Oops as problem:
            self.status.set(str(problem))
            return
        details = '\n\n'.join(name + '\n' + '\n'.join(contact for contact in (address, form) if contact)
                              for _, name, address, form in contacts)
        self.detail_dialog('Aprovar contactos', details, 'Aprovar',
                           lambda: self.run('A aprovar contactos…', lambda: self.controller.approve(contacts)))

    def pause(self):
        if not messagebox.askokcancel('Pausar piloto', 'Retirar a aprovação aos contactos atuais e conservar o histórico?', parent=self.root):
            return

        def paused(_):
            self.selection = []
            self.refresh_selection()
            self.status.set('Piloto pausado.')
        self.run('A pausar o piloto…', lambda: self.controller.update(lambda state: core.configure_pilot(state, [])), paused)

    def prepare(self):
        if set(self.selection) != set(self.snapshot.get('pilot', {})):
            self.status.set('Aprova a seleção atual antes de preparar os rascunhos.')
            return
        self.run('A preparar rascunhos…', self.controller.prepare,
                 lambda count: self.status.set(f'{count} novos rascunhos preparados.'))

    def dialog(self, title):
        dialog = tk.Toplevel(self.root)
        dialog.title(title)
        dialog.transient(self.root)
        dialog.geometry('760x510')
        dialog.minsize(530, 380)
        frame = ttk.Frame(dialog, padding=14)
        frame.pack(fill='both', expand=True)
        dialog.grab_set()
        return dialog, frame

    def detail_dialog(self, title, text, action_label=None, action=None):
        dialog, frame = self.dialog(title)
        wrap, content = self.text_area(frame, height=14)
        wrap.pack(fill='both', expand=True)
        self.show_text(content, text)
        controls = ttk.Frame(frame)
        controls.pack(fill='x', pady=(10, 0))
        self.button(controls, 'Fechar', dialog.destroy).pack(side='right')
        if action:
            def confirm():
                dialog.destroy()
                action()
            self.button(controls, action_label, confirm, True).pack(side='right', padx=8)

    def preview(self):
        mail = self.saved_mail()
        if not mail:
            return
        if set(self.selection) != set(self.snapshot.get('pilot', {})):
            self.status.set('Aprova a seleção atual antes de rever o envio.')
            return
        _, settings = mail
        preview = self.controller.preview(self.snapshot)
        if not preview:
            self.status.set('A fila não tem e-mails aprovados para enviar.')
            return
        text = ('\n\n' + '─' * 40 + '\n\n').join(
            'De  ' + item['sender'] + '\nPara  ' + item['to'] + '\nAssunto  ' + item['subject'] + '\n\n' + item['body']
            for item in preview)

        def confirm():
            password = self.session_password()
            if password:
                self.run('A enviar o lote…', lambda: self.controller.send(preview, settings, password),
                         lambda sent: self.status.set(f'{len(sent)} mensagens processadas. Consulta o histórico para ver o resultado.'), password)
        self.detail_dialog('Rever lote de e-mails', text, f'Confirmar envio de {len(preview)}', confirm)

    def show_forms(self):
        requests = core.available_forms(self.snapshot) if self.snapshot.get('pilot') else []
        if not requests:
            self.status.set('Não há formulários aprovados por submeter.')
            return
        dialog, frame = self.dialog('Formulários pendentes')
        wrap, forms = self.table(frame, {'broker': ('Broker', 230), 'url': ('Formulário', 460)}, height=7)
        wrap.pack(fill='both', expand=True)
        for request in requests:
            broker = self.snapshot['brokers'][request['broker']]
            forms.insert('', 'end', iid=request['ref'], values=(broker['name'], core.form_url(broker)))
        forms.selection_set(requests[0]['ref'])
        controls = ttk.Frame(frame)
        controls.pack(fill='x', pady=(10, 0))
        self.button(controls, 'Fechar', dialog.destroy).pack(side='right')

        def details():
            if not forms.selection():
                return
            ref = forms.selection()[0]
            try:
                url, body, profile = self.controller.form(ref)
            except core.Oops as problem:
                messagebox.showerror('Formulário', str(problem), parent=dialog)
                return
            dialog.destroy()
            self.form_details(ref, url, body, profile)

        self.button(controls, 'Ver dados e abrir', details, True).pack(side='right', padx=8)

    def form_details(self, ref, url, body, profile):
        dialog, frame = self.dialog('Submissão manual do formulário')
        ttk.Label(frame, text=url, wraplength=670).pack(anchor='w', pady=(0, 8))
        content, widget = self.text_area(frame, height=14)
        content.pack(fill='both', expand=True)
        values = [('Nome', profile['name']), ('E-mail', profile['email']), ('E-mail adicional', profile.get('email2')),
                  ('Localidade', core.where(profile))]
        self.show_text(widget, '\n'.join(label + '  ' + value for label, value in values if value) + '\n\n' + body)
        controls = ttk.Frame(frame)
        controls.pack(fill='x', pady=(10, 0))
        self.button(controls, 'Fechar', dialog.destroy).pack(side='right')

        def open_form():
            try:
                current, _, _ = self.controller.form(ref)
                if current != url:
                    raise core.Oops('O endereço mudou. Volta a abrir o formulário para o rever.')
                if not webbrowser.open(url):
                    raise core.Oops('Não foi possível abrir o navegador. Podes copiar o endereço acima.')
            except (OSError, core.Oops) as problem:
                messagebox.showerror('Formulário', str(problem), parent=dialog)

        def record():
            if messagebox.askokcancel('Registar submissão', 'Confirmas que submeteste este formulário?', parent=dialog):
                dialog.destroy()
                self.run('A registar a submissão…', lambda: self.controller.record_form(ref, url))

        self.button(controls, 'Abrir formulário', open_form).pack(side='left', padx=(0, 8))
        self.button(controls, 'Registar submissão', record, True).pack(side='left')

    def read_inbox(self):
        mail = self.saved_mail()
        if not mail:
            return
        _, settings = mail
        password = self.session_password()
        if password:
            def result(items):
                reviews = sum('review' in item for item in items)
                self.status.set(f'{len(items)} novas respostas. {reviews} para rever.')
            self.run('A ler respostas…', lambda: self.controller.inbox(settings, password), result, password)

    def chase(self):
        def action(state):
            if not state.get('pilot'):
                raise core.Oops('Aprova pelo menos um broker antes de preparar seguimentos.')
            return core.chase(state)

        def result(value):
            self.status.set(f"{len(value['reminders'])} seguimentos preparados. {len(value['complaints'])} pedidos com via de reclamação.")
            if value['complaints']:
                details = '\n\n'.join(item['broker'] + '\n' + item['regulator'] + '\n' + item['how'] for item in value['complaints'])
                self.detail_dialog('Vias de reclamação', details)
        self.run('A preparar seguimentos…', lambda: self.controller.update(action), result)

    def selected_request(self):
        return next(iter(self.requests.selection()), None)

    def require_request(self):
        ref = self.selected_request()
        if not ref:
            self.status.set('Seleciona um pedido no acompanhamento.')
        return ref

    def show_history(self):
        ref = self.selected_request()
        if not ref:
            self.show_text(self.history, 'Seleciona um pedido para ver o histórico.')
            return
        history = core.request_history(self.snapshot, ref)
        details = [history['broker'] + '  ·  ' + ref]
        if history['listings']:
            details.extend(['', 'Fichas registadas'] + [listing['url'] for listing in history['listings']])
        labels = {'sent': 'Envio registado', 'reply': 'Resposta', 'listing_check': 'Verificação pública', 'delivery_failed': 'Falha de entrega'}
        for event in history['evidence']:
            kind = event['event']
            line = f"{event['number']}. {event['at']}  ·  {labels.get(kind, kind)}"
            if kind == 'listing_check':
                line += '\n' + OBSERVATION_LABELS.get(event['result'], event['result']) + '  ·  ' + event['url']
            if kind == 'reply':
                outcomes = {**STATE_LABELS, 'received': 'Receção confirmada', 'partial': 'Resposta parcial', 'unclear': 'Resposta ambígua'}
                line += '\n' + outcomes.get(event.get('kind'), event.get('kind', ''))
                review = {'pending': 'Por rever', 'dismissed': 'Dispensada', 'reviewed': 'Revista'}.get(event.get('review'))
                if review:
                    line += '  ·  ' + review
            for key, label in [('from', 'De'), ('to', 'Para'), ('subject', 'Assunto'), ('message_id', 'Referência da mensagem')]:
                if event.get(key):
                    line += '\n' + label + '  ' + event[key]
            detail = event.get('excerpt') or event.get('detail')
            details.extend(['', line, detail] if detail else ['', line])
        if history['log']:
            details.extend(['', 'Registo do pedido', *history['log']])
        self.show_text(self.history, '\n'.join(details))

    def review(self):
        ref = self.require_request()
        if not ref:
            return
        pending = [event for event in core.request_history(self.snapshot, ref)['evidence'] if event.get('review') == 'pending']
        if not pending:
            self.status.set('Este pedido não tem respostas por rever.')
            return
        dialog, frame = self.dialog('Rever resposta')
        by_number = {str(event['number']): event for event in pending}
        number = tk.StringVar(value=next(iter(by_number)))
        ttk.Label(frame, text='Entrada do histórico').pack(anchor='w')
        choices = ttk.Combobox(frame, textvariable=number, values=tuple(by_number), state='readonly', width=12)
        choices.pack(anchor='w', pady=(3, 5))
        summary = tk.StringVar()
        ttk.Label(frame, textvariable=summary, wraplength=650, justify='left').pack(anchor='w', pady=(0, 10))

        def show_entry(_=None):
            event = by_number[number.get()]
            summary.set('\n'.join(value for value in (event.get('from'), event.get('subject'), event.get('excerpt')) if value))
        show_entry()
        choices.bind('<<ComboboxSelected>>', show_entry)
        ttk.Label(frame, text='Depois de verificar a mensagem original, cola aqui a resposta completa.').pack(anchor='w')
        wrap, reply = self.text_area(frame, height=8)
        wrap.pack(fill='both', expand=True, pady=5)
        controls = ttk.Frame(frame)
        controls.pack(fill='x', pady=(8, 0))
        self.button(controls, 'Fechar', dialog.destroy).pack(side='right')

        def apply(dismiss=False):
            text = None if dismiss else reply.get('1.0', 'end-1c').strip()
            if text == '':
                messagebox.showerror('Rever resposta', 'Cola o texto da resposta verificada.', parent=dialog)
                return
            index = int(number.get())
            dialog.destroy()

            def result(value):
                self.status.set('Entrada dispensada.' if value is None else
                                'A resposta ainda precisa de revisão.' if 'review' in value else 'Resposta registada.')
            self.run('A guardar revisão…', lambda: self.controller.update(lambda state: core.review_reply(state, ref, index, text)), result)
        self.button(controls, 'Dispensar entrada', lambda: apply(True)).pack(side='left', padx=(0, 8))
        self.button(controls, 'Registar resposta', apply, True).pack(side='left')

    def register_listing(self):
        ref = self.require_request()
        if not ref:
            return
        dialog, frame = self.dialog('Registar ficha pública')
        url, absent = tk.StringVar(), tk.StringVar()
        ttk.Label(frame, text='URL HTTPS exato da ficha pública').pack(anchor='w')
        ttk.Entry(frame, textvariable=url).pack(fill='x', pady=(4, 8))
        ttk.Label(frame, text='Texto distintivo que aparece na ficha, uma frase por linha').pack(anchor='w')
        wrap, markers = self.text_area(frame, height=6)
        wrap.pack(fill='both', expand=True, pady=(4, 8))
        ttk.Label(frame, text='Texto que o site mostra se a ficha desaparecer (opcional)').pack(anchor='w')
        ttk.Entry(frame, textvariable=absent).pack(fill='x', pady=(4, 8))

        def confirm():
            address, missing = url.get().strip(), absent.get().strip()
            lines = [line.strip() for line in markers.get('1.0', 'end-1c').splitlines() if line.strip()]
            try:
                core.listing_url(address)
                if not lines:
                    raise core.Oops('Indica pelo menos uma frase que identifique a ficha.')
            except core.Oops as problem:
                messagebox.showerror('Registar ficha', str(problem), parent=dialog)
                return
            dialog.destroy()
            self.run('A registar ficha…', lambda: self.controller.update(
                lambda state: core.register_listing(state, ref, address, lines, missing)))
        self.button(frame, 'Guardar ficha', confirm, True).pack(anchor='e')

    def verify(self):
        ref = self.require_request()
        if ref:
            self.run('A verificar as fichas registadas…', lambda: self.controller.update(lambda state: core.verify_listings(state, ref)),
                     lambda result: self.status.set(f'{len(result)} verificações registadas no histórico.'))

    def remove_listing(self):
        ref = self.require_request()
        if not ref:
            return
        listings = core.request_history(self.snapshot, ref)['listings']
        if not listings:
            self.status.set('Este pedido não tem fichas registadas.')
            return
        url = simpledialog.askstring('Remover ficha', 'URL a deixar de acompanhar', initialvalue=listings[0]['url'], parent=self.root)
        if url:
            self.run('A retirar a ficha do acompanhamento…', lambda: self.controller.update(
                lambda state: core.remove_listing(state, ref, url.strip())),
                lambda result: self.status.set('Ficha retirada. O histórico foi conservado.' if result['removed'] else 'URL não encontrado.'))


def main(argv=None):
    parser = argparse.ArgumentParser(description='Interface gráfica para o piloto de remoção de dados.')
    parser.add_argument('--home', type=Path, help='Pasta do perfil local')
    args = parser.parse_args(argv)
    if tk is None:
        print('Esta interface requer uma instalação de Python com Tkinter.', file=sys.stderr)
        return 1
    try:
        root = tk.Tk()
    except tk.TclError as problem:
        print('Não foi possível iniciar a interface gráfica: ' + str(problem), file=sys.stderr)
        return 1
    directory = args.home or os.environ.get('FDB_HOME')
    if not directory:
        root.withdraw()
        initial = Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'DataBrokers'
        directory = filedialog.askdirectory(parent=root, title='Escolher ou criar uma pasta para o perfil do piloto',
                                            initialdir=initial if initial.is_dir() else initial.parent, mustexist=False)
        if not directory:
            root.destroy()
            return 0
        root.deiconify()
    PilotWindow(root, PilotController(directory))
    root.mainloop()
    return 0


if __name__ == '__main__':
    sys.exit(main())
