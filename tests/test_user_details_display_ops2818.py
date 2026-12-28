"""User details display as typed, and the row buttons work for every name (ops #2818).

A name such as O'Brien, an agency such as "Fire & Rescue <North>" or a stream called a<b must
show in the page exactly as it was typed, and Edit, Delete, Save, Approve and Deny must still
receive the same text. The access request form takes a real email address and one-line names of
a sensible length. Rows saved by an earlier version display the same way with no change to them.

Run: python3 -I -m unittest discover -s tests -v   (needs flask, ruamel.yaml, psutil; node for the page tests)
Run against another editor file (the proof that the tests fail without the change):
     MTX_EDITOR_UNDER_TEST=/path/to/old/mediamtx_config_editor.py python3 -I -m unittest tests.test_user_details_display_ops2818

The page tests run the page's own functions in node, not a copy of them.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from html.parser import HTMLParser
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_download_pins  # noqa: E402
from test_download_pins import EditorTestCase  # noqa: E402

if os.environ.get('MTX_EDITOR_UNDER_TEST'):
    test_download_pins.EDITOR = os.environ['MTX_EDITOR_UNDER_TEST']

AGENCY = 'O\'Brien "Fire" & Rescue <North>'
USERS = [
    {'username': "j.o'neil", 'agency': AGENCY, 'email': "o'brien+tak@agency.gov", 'role': 'viewer'},
    {'username': 'maria', 'agency': '<b>Bold</b> County', 'email': 'maria@example.org', 'role': 'admin'},
    {'username': 'admin', 'agency': None, 'email': '', 'role': 'admin'},
    # A row an older version or a hand edit can hold: a number, and no email key at all.
    {'username': 'old row', 'agency': 42, 'role': 'viewer'},
]
PENDING = [
    {'full_name': "Sean O'Neil <Jr>", 'email': "sean.o'neil@agency.gov", 'agency': AGENCY,
     'username': "sean'o", 'reason': 'Mutual aid & <training>', 'requested_at': '2026-12-01T10:00:00'},
    {'full_name': 'Maria Lopez', 'email': 'maria@example.org', 'agency': 'County OES',
     'username': 'mlopez', 'reason': '', 'requested_at': '2026-12-02T10:00:00'},
]
STREAMS = [
    {'name': 'team<1>/cam&"a"', 'readers': 2, 'publisher_group': 'Fire & <Rescue>',
     'publisher_username': "o'neil<i>", 'hls_url': '/hls/team?a=1&b="2"', 'share_mode': 'private',
     'reader_breakdown': {'<u>hls</u>': 2}},
    {'name': 'plain', 'readers': 0, 'hls_url': '/hls/plain', 'share_mode': 'public'},
]

HARNESS = r"""
var els = {};
function el(id) { if (!els[id]) els[id] = {innerHTML: ''}; return els[id]; }
globalThis.document = {getElementById: el, querySelectorAll: function() { return []; }};
globalThis.window = {innerWidth: WIDTH, location: {origin: 'https://console.example'}};
globalThis.fetch = function(url) {
    return Promise.resolve({json: function() { return DATA[url]; }});
};
var userSortField = 'username';
var userSortDir = 1;
"""

BUTTON_RUNNER = r"""
var calls = [];
['editUser', 'deleteUser', 'saveUserEdit', 'loadWebUsers', 'sortUsers', 'approveRegistration',
 'denyRegistration'].forEach(function(name) {
    globalThis[name] = function() { calls.push([name].concat(Array.prototype.slice.call(arguments))); };
});
BUTTONS.forEach(function(b) {
    try { new Function(b.onclick).call({dataset: b.dataset}); }
    catch (e) { calls.push(['error', b.onclick, String(e)]); }
});
console.log(JSON.stringify(calls));
"""


class Page(HTMLParser):
    """What a browser makes of the HTML: the tags, the text and each tag's attributes."""

    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.tags, self.text, self.elements = [], [], []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.elements.append((tag, dict(attrs)))

    def handle_data(self, data):
        if data.strip():
            self.text.append(data.strip())

    def named(self, tag):
        return [a for t, a in self.elements if t == tag]

    def buttons(self):
        """Each button as node sees it on a click: the handler text and the element's dataset."""
        return [{'onclick': a.get('onclick', ''),
                 'dataset': {k[5:]: v for k, v in a.items() if k.startswith('data-')}}
                for a in self.named('button') if a.get('onclick')]


def function_source(text, name):
    m = re.search(r'function %s\(' % name, text)
    if not m:
        raise AssertionError('there is no %s()' % name)
    i = text.index('{', m.start())
    depth = 0
    for j in range(i, len(text)):
        depth += {'{': 1, '}': -1}.get(text[j], 0)
        if depth == 0:
            return text[m.start():j + 1]
    raise AssertionError('unbalanced braces in %s()' % name)


def node(script):
    out = subprocess.run(['node', '-e', script], capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise AssertionError('the page script failed:\n' + out.stderr[-2000:])
    return json.loads(out.stdout)


class PageCase(EditorTestCase):
    def setUp(self):
        super().setUp()
        # The page refuses to render without a MediaMTX config file.
        self.mod.CONFIG_FILE = os.path.join(self._tmp.name, 'mediamtx.yml')
        with open(self.mod.CONFIG_FILE, 'w') as f:
            f.write('hlsVariant: mpegts\n')

    def page_functions(self, *names):
        r = self.client.get('/')
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        return '\n'.join(function_source(html, n) for n in names)

    def run_page(self, names, data, action, width=1024):
        script = '\n'.join([
            'var DATA = %s;' % json.dumps(data),
            HARNESS.replace('WIDTH', str(width)),
            self.page_functions(*names),
            action,
        ])
        return node(script)

    def clicks(self, page):
        return node('var BUTTONS = %s;\n%s' % (json.dumps(page.buttons()), BUTTON_RUNNER))


@unittest.skipUnless(shutil.which('node'), 'node is needed to run the page script')
class WebUsersTable(PageCase):
    NAMES = ('escapeHtml', 'sortArrow', 'makeSortHeader', 'loadWebUsers', 'editUser')

    def render(self):
        edits = [[u['username'], u.get('email') or '', u.get('agency') or '', u['role']] for u in USERS]
        action = """
loadWebUsers();
setTimeout(function() {
    var out = {table: els['users-list-container'].innerHTML, rows: {}};
    %s.forEach(function(a) { editUser.apply(null, a); out.rows[a[0]] = els['user-row-' + a[0]].innerHTML; });
    console.log(JSON.stringify(out));
}, 0);
""" % json.dumps(edits)
        return self.run_page(self.NAMES, {'/api/webeditor/users': {'users': USERS}}, action)

    def test_each_value_shows_as_typed(self):
        page = Page(self.render()['table'])
        self.assertLessEqual(set(page.tags), {'table', 'thead', 'tbody', 'tr', 'th', 'td', 'strong', 'span', 'button'},
                             'a typed value became part of the page layout')
        for typed in ("j.o'neil", AGENCY, "o'brien+tak@agency.gov", '<b>Bold</b> County', 'maria@example.org',
                      'old row', '42'):
            self.assertIn(typed, page.text)

    def test_one_row_for_each_user_with_its_id(self):
        page = Page(self.render()['table'])
        ids = [a['id'] for a in page.named('tr') if a.get('id')]
        self.assertCountEqual(ids, ['user-row-' + u['username'] for u in USERS])

    def test_no_agency_and_no_email_show_a_dash(self):
        page = Page(self.render()['table'])
        self.assertGreaterEqual(page.text.count('—'), 3)  # admin: both; old row: email

    def test_edit_and_delete_get_the_typed_values(self):
        calls = self.clicks(Page(self.render()['table']))
        self.assertEqual([c for c in calls if c[0] == 'error'], [])
        self.assertIn(['editUser', "j.o'neil", "o'brien+tak@agency.gov", AGENCY, 'viewer'], calls)
        self.assertIn(['editUser', 'maria', 'maria@example.org', '<b>Bold</b> County', 'admin'], calls)
        self.assertIn(['editUser', 'old row', '', '42', 'viewer'], calls)
        self.assertIn(['deleteUser', "j.o'neil"], calls)
        self.assertIn(['deleteUser', 'old row'], calls)

    def test_your_own_row_has_no_delete_button(self):
        calls = self.clicks(Page(self.render()['table']))
        self.assertNotIn(['deleteUser', 'admin'], calls)
        self.assertEqual(len([c for c in calls if c[0] == 'deleteUser']), len(USERS) - 1)
        self.assertIn('(you)', Page(self.render()['table']).text)

    def test_the_sort_headers_still_call_sort(self):
        calls = self.clicks(Page(self.render()['table'].replace('<th ', '<button ')))
        for field in ('username', 'agency', 'email', 'role'):
            self.assertIn(['sortUsers', field], calls)

    def test_edit_row_holds_the_typed_values(self):
        rows = self.render()['rows']
        for user in USERS:
            name = user['username']
            with self.subTest(user=name):
                page = Page(rows[name])
                self.assertLessEqual(set(page.tags), {'td', 'strong', 'input', 'select', 'option', 'button'})
                self.assertIn(name, page.text)
                inputs = {a['id']: a.get('value') for a in page.named('input')}
                self.assertEqual(inputs, {'edit-agency-' + name: str(user.get('agency') or ''),
                                          'edit-email-' + name: user.get('email') or ''})
                self.assertEqual([a['id'] for a in page.named('select')], ['edit-role-' + name])
                selected = [a['value'] for a in page.named('option') if 'selected' in a]
                self.assertEqual(selected, [user['role']])
                calls = self.clicks(page)
                self.assertEqual(calls, [['saveUserEdit', name], ['loadWebUsers']])


@unittest.skipUnless(shutil.which('node'), 'node is needed to run the page script')
class PendingList(PageCase):
    def render(self, pending):
        action = """
loadPendingRegistrations();
setTimeout(function() { console.log(JSON.stringify(els['pending-registrations-list'].innerHTML)); }, 0);
"""
        return Page(self.run_page(('escapeHtml', 'loadPendingRegistrations'),
                                  {'/api/webeditor/registrations/pending': {'pending': pending}}, action))

    def test_each_value_shows_as_typed(self):
        page = self.render(PENDING)
        self.assertLessEqual(set(page.tags), {'div', 'strong', 'select', 'option', 'button'})
        self.assertIn("Sean O'Neil <Jr>", page.text)
        self.assertIn(AGENCY, page.text)
        self.assertIn("sean.o'neil@agency.gov · sean'o", page.text)
        self.assertIn('💬 Mutual aid & <training>', page.text)

    def test_approve_and_deny_get_the_username_and_the_row_number(self):
        calls = self.clicks(self.render(PENDING))
        self.assertEqual(calls, [['approveRegistration', "sean'o", 0], ['denyRegistration', "sean'o"],
                                 ['approveRegistration', 'mlopez', 1], ['denyRegistration', 'mlopez']])

    def test_no_requests_says_so(self):
        self.assertEqual(self.render([]).text, ['No pending registrations'])


@unittest.skipUnless(shutil.which('node'), 'node is needed to run the page script')
class ActiveStreamsList(PageCase):
    def render(self, width):
        action = """
loadStreams();
setTimeout(function() { console.log(JSON.stringify(els['streams-container'].innerHTML)); }, 0);
"""
        return Page(self.run_page(('escapeHtml', 'loadStreams'), {'/api/streams': {'streams': STREAMS}},
                                  action, width=width))

    def check(self, page, layout_tags):
        self.assertLessEqual(set(page.tags), layout_tags, 'a stream value became part of the page layout')
        self.assertIn('team<1>/cam&"a"', page.text)
        self.assertIn('Fire & <Rescue>', page.text)
        watch = [a for a in page.named('button') if a.get('class') == 'watch-stream-btn']
        self.assertEqual([(a['data-stream-name'], a['data-url']) for a in watch],
                         [('team<1>/cam&"a"', '/hls/team?a=1&b="2"'), ('plain', '/hls/plain')])
        share = [a for a in page.named('button') if a.get('class') == 'share-link-btn']
        self.assertEqual([(a['data-stream-name'], a['data-share-mode']) for a in share],
                         [('team<1>/cam&"a"', 'private'), ('plain', 'public')])
        badge = [a for a in page.named('button') if a.get('class') == 'share-mode-badge']
        self.assertEqual([(a['data-stream-name'], a['data-mode']) for a in badge],
                         [('team<1>/cam&"a"', 'private'), ('plain', 'public')])
        self.assertIn('Private', page.text)
        self.assertIn('Public', page.text)

    def test_desktop_table(self):
        page = self.render(1024)
        self.check(page, {'table', 'thead', 'tbody', 'tr', 'th', 'td', 'strong', 'span', 'button', 'div'})
        self.assertIn("@o'neil<i>", page.text)
        self.assertIn('<u>hls</u>: 2', page.text)
        self.assertIn('2', page.text)

    def test_phone_cards(self):
        page = self.render(500)
        self.check(page, {'div', 'strong', 'span', 'button'})
        self.assertIn('2 viewers', page.text)
        self.assertIn('0 viewers', page.text)


@unittest.skipUnless(shutil.which('node'), 'node is needed to run the page script')
class EscapeHelper(PageCase):
    def test_text_numbers_and_missing_values(self):
        got = node(self.page_functions('escapeHtml') + """
console.log(JSON.stringify([escapeHtml('a<b & "c" \\'d\\''), escapeHtml(7), escapeHtml(0), escapeHtml(null),
                            escapeHtml(undefined), escapeHtml('')]));""")
        self.assertEqual(got, ['a&lt;b &amp; &quot;c&quot; &#039;d&#039;', '7', '0', '', '', ''])


class SignedInNameInThePage(PageCase):
    def test_a_name_with_an_apostrophe_reaches_the_script_whole(self):
        with self.client.session_transaction() as s:
            s['username'] = "j.o'neil"
        html = self.client.get('/').get_data(as_text=True)
        m = re.search(r'const signedInUser = (.+);', html)
        self.assertIsNotNone(m, 'the Web Users table no longer knows who is signed in')
        self.assertEqual(json.loads(m.group(1)), "j.o'neil")


# ---- The source: each value a list puts in the page goes through escapeHtml ----

LISTS = ('loadWebUsers', 'editUser', 'loadPendingRegistrations', 'loadStreams')

# A ${...} in these lists that is not escapeHtml(...). Each has its reason here.
PLAIN_OK = {
    'name': 'set from escapeHtml(...) two lines above its use',
    'groupDisplay': 'set from escapeHtml(...) or a fixed dash',
    'userDisplay': 'set from escapeHtml(...) or a fixed dash',
    'viewerDisplay': 'built from escapeHtml(...) parts',
    'index': 'the row number from forEach',
    'date': 'text made by Date()',
    "stream.readers !== 1 ? 's' : ''": 'fixed text',
    "shareMode === 'public' ? '#16a34a' : '#dc2626'": 'fixed text',
    "shareMode === 'public' ? 'Static link' : 'Token link'": 'fixed text',
    "shareMode === 'public' ? 'Public' : 'Private'": 'fixed text',
    "role === 'viewer' ? 'selected' : ''": 'fixed text',
    "role === 'admin' ? 'selected' : ''": 'fixed text',
}
ESCAPED = re.compile(r"escapeHtml\([\w.]+\)(?:\.replace\(/'/g, \"[^\"]*\"\))?")
ESCAPED_OR_DASH = re.compile(r"[\w.]+ \? escapeHtml\([\w.]+\) : '<span style=\"color: ?#666;\">[—-]</span>'")
NEEDS_ESCAPED_SOURCE = {
    'loadWebUsers': ['const name = escapeHtml(user.username);'],
    'editUser': ['const name = escapeHtml(username);'],
    'loadStreams': ["let groupDisplay = stream.publisher_group ? escapeHtml(stream.publisher_group) : '<span",
                    'let userDisplay = stream.publisher_username ? `@${escapeHtml(stream.publisher_username)}` : '],
}

# Buttons that still put a value straight into their click handler text. Each takes a value only an
# admin sets, or a file name MediaMTX wrote. Do not add to this list: give a new button data-
# attributes and read this.dataset in the handler, like the Web Users table.
HANDLERS_WITH_INLINE_VALUES = {
    'sortUsers', 'switchSrtMode', 'toggleExternalSource', 'editExternalSource', 'deleteExternalSource',
    'editMediaMTXUser', 'revokeMediaMTXUser', 'playTestStream', 'optimizeTestFile', 'deleteTestFile',
    'playRecording', 'downloadRecording', 'downloadMP4', 'deleteRecording',
}


def template_expressions(js):
    """Every ${...} in the text, the ones inside another ${...} too."""
    out, i = [], js.find('${')
    while i >= 0:
        depth = 0
        for j in range(i + 1, len(js)):
            depth += {'{': 1, '}': -1}.get(js[j], 0)
            if depth == 0:
                break
        out.append(js[i + 2:j])
        i = js.find('${', i + 2)
    return out


class ListsEscapeTheirValues(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(test_download_pins.EDITOR, encoding='utf-8') as f:
            cls.src = f.read()

    def test_each_value_in_the_four_lists_is_escaped(self):
        for fn in LISTS:
            body = function_source(self.src, fn)
            for expr in template_expressions(body):
                with self.subTest(function=fn, value=expr):
                    ok = expr in PLAIN_OK or ESCAPED.fullmatch(expr) or ESCAPED_OR_DASH.fullmatch(expr)
                    self.assertTrue(ok, '%s(): wrap ${%s} in escapeHtml(), or add it to PLAIN_OK with the reason'
                                    % (fn, expr))

    def test_the_named_locals_are_escaped_where_they_are_set(self):
        for fn, lines in NEEDS_ESCAPED_SOURCE.items():
            body = function_source(self.src, fn)
            for line in lines:
                self.assertIn(line, body, fn)

    def test_no_click_handler_in_the_four_lists_holds_a_typed_value(self):
        for fn in LISTS:
            body = function_source(self.src, fn)
            for handler in re.findall(r'on\w+="([^"]*)"', body):
                with self.subTest(function=fn, handler=handler):
                    self.assertNotIn("'${", handler)
                    self.assertLessEqual(set(template_expressions(handler)), {'index'})

    def test_no_new_button_puts_a_value_in_its_click_handler(self):
        found = set(re.findall(r'on\w+=\\?"(\w+)\((?:\\\\)?\'\$\{', self.src))
        found |= set(re.findall(r'on\w+=\\?"(\w+)\((?:\\\\\')?\' ?\+', self.src))
        self.assertLessEqual(found, HANDLERS_WITH_INLINE_VALUES,
                             'use data- attributes and this.dataset for a new button')
        for fixed in ('editUser', 'deleteUser', 'saveUserEdit', 'approveRegistration', 'denyRegistration'):
            self.assertNotIn(fixed, found)

    def test_the_escape_helper_accepts_a_value_that_is_not_text(self):
        body = function_source(self.src, 'escapeHtml')
        self.assertIn('String(text)', body)
        self.assertNotIn('return text.replace', body)


# ---- The access request form ----

GOOD = {'full_name': 'Sean O\'Neil', 'email': "sean.o'neil@agency.gov", 'agency': AGENCY, 'reason': '',
        'username': 'soneil', 'password': 'correct horse 9', 'confirm_password': 'correct horse 9'}
EMAIL_MESSAGE = 'Enter a valid email address, like name@agency.gov'


class AccessRequestForm(EditorTestCase):
    def setUp(self):
        super().setUp()
        self.flag = os.path.join(self._tmp.name, 'opt', 'mediamtx-webeditor', 'registration_enabled')
        open(self.flag, 'w').close()
        self.mail = []
        p = mock.patch.object(self.mod, 'send_email',
                              side_effect=lambda *a, **k: self.mail.append((a, k)) or (True, ''))
        p.start()
        self.addCleanup(p.stop)
        self.anon = self.mod.app.test_client()

    def post(self, **changes):
        form = dict(GOOD)
        for key, value in changes.items():
            if value is None:
                form.pop(key)
            else:
                form[key] = value
        return self.anon.post('/register', data=form)

    def assert_saved(self, r):
        self.assertEqual(r.status_code, 302, r.get_data(as_text=True)[-600:])
        self.assertIn('/login?message=Registration', r.headers['Location'])
        pending = self.mod.load_pending_registrations()
        self.assertEqual(len(pending), 1)
        return pending[0]

    def assert_refused(self, r, message):
        self.assertEqual(r.status_code, 200)
        self.assertIn(message, r.get_data(as_text=True).replace('&#39;', "'"))
        self.assertEqual(self.mod.load_pending_registrations(), [], 'a refused request was saved')
        self.assertEqual(self.mail, [], 'a refused request sent mail')

    def test_a_normal_request_is_saved_as_typed(self):
        row = self.assert_saved(self.post())
        self.assertEqual((row['full_name'], row['email'], row['agency'], row['username']),
                         ("Sean O'Neil", "sean.o'neil@agency.gov", AGENCY, 'soneil'))
        self.assertNotEqual(row['password'], GOOD['password'])

    def test_email_addresses_people_really_have_are_accepted(self):
        for n, email in enumerate(['a@b.gov', 'first.last+tag@sub.agency.mil', "o'brien@fire.ca.gov",
                                   'chief_1@county-oes.us', 'jörg@feuerwehr.example', 'X@Y.GOV']):
            with self.subTest(email=email):
                r = self.post(email=email, username='user%d' % n, reason='Mutual aid')
                self.assertEqual(r.status_code, 302, email)
        self.assertEqual(len(self.mod.load_pending_registrations()), 6)

    def test_text_that_is_not_an_email_address_is_refused(self):
        for email in ['sean', 'sean@', '@agency.gov', 'sean@agency..gov', 'sean o@agency.gov', 'sean@agency.gov>',
                      '<sean@agency.gov>', 'sean@agency.gov, other@agency.gov', 'sean@-agency.gov',
                      'sean@agency.gov\nBcc: other@agency.gov', '"sean"@agency.gov']:
            with self.subTest(email=email):
                self.assert_refused(self.post(email=email), EMAIL_MESSAGE)

    def test_an_empty_or_missing_email_is_refused_as_before(self):
        self.assert_refused(self.post(email=''), 'All fields are required')
        self.assert_refused(self.post(email='   '), 'All fields are required')
        self.assert_refused(self.post(email=None), 'All fields are required')

    def test_an_empty_or_missing_name_or_agency_is_refused_as_before(self):
        for field in ('full_name', 'agency'):
            for value in ('', ' \t ', None):
                with self.subTest(field=field, value=value):
                    self.assert_refused(self.post(**{field: value}), 'All fields are required')

    def test_email_length(self):
        tail = '@agency.gov'
        self.assert_refused(self.post(email='a' * (255 - len(tail)) + tail), EMAIL_MESSAGE)
        self.assert_saved(self.post(email='a' * (254 - len(tail)) + tail))

    def test_name_length(self):
        self.assert_refused(self.post(full_name='n' * 101), 'Full name: use 100 characters or fewer')
        self.assertEqual(self.assert_saved(self.post(full_name='n' * 100))['full_name'], 'n' * 100)

    def test_agency_length(self):
        self.assert_refused(self.post(agency='g' * 101), 'Agency: use 100 characters or fewer')
        self.assertEqual(self.assert_saved(self.post(agency='g' * 100))['agency'], 'g' * 100)

    def test_reason_length(self):
        self.assert_refused(self.post(reason='r' * 1001), 'Reason for access: use 1000 characters or fewer')
        # A browser sends a line break as two characters and counts it as one.
        text = ('r' * 99 + '\r\n') * 10
        self.assertEqual(len(text.replace('\r\n', '\n')), 1000)
        self.assertEqual(self.assert_saved(self.post(reason=text))['reason'], text.replace('\r\n', '\n').strip())

    def test_no_reason_with_a_gov_address_and_a_reason_without(self):
        self.assertNotIn('reason', self.assert_saved(self.post(reason='')))
        self.mod.save_pending_registrations([])
        del self.mail[:]
        self.assert_refused(self.post(email='sean@example.org', reason=''), 'Please provide a reason for access')
        row = self.assert_saved(self.post(email='sean@example.org', reason='Mutual aid'))
        self.assertEqual(row['reason'], 'Mutual aid')

    def test_a_name_and_an_agency_are_one_line(self):
        row = self.assert_saved(self.post(full_name=' Sean\r\n  O\'Neil\t', agency='County\nFire  Dept'))
        self.assertEqual((row['full_name'], row['agency']), ("Sean O'Neil", 'County Fire Dept'))

    def test_the_form_fields_carry_the_same_limits(self):
        html = self.anon.get('/register').get_data(as_text=True)
        for name, limit in (('full_name', self.mod.REG_NAME_MAX), ('email', self.mod.REG_EMAIL_MAX),
                            ('agency', self.mod.REG_AGENCY_MAX), ('reason', self.mod.REG_REASON_MAX)):
            field = [a for a in Page(html).named('input') + Page(html).named('textarea') if a.get('name') == name]
            self.assertEqual([a.get('maxlength') for a in field], [str(limit)], name)

    def test_a_refused_form_comes_back_with_what_was_typed(self):
        r = self.post(email='sean', agency=AGENCY)
        page = Page(r.get_data(as_text=True))
        values = {a.get('name'): a.get('value') for a in page.named('input')}
        self.assertEqual((values['full_name'], values['email'], values['agency'], values['username']),
                         ("Sean O'Neil", 'sean', AGENCY, 'soneil'))

    def test_the_other_rules_still_answer_first_come(self):
        self.assert_refused(self.post(username='ab'), 'Username must be at least 3 characters')
        self.assert_refused(self.post(username='bad name'), 'Username: letters, numbers, and underscores only')
        self.assert_refused(self.post(confirm_password='other'), 'Passwords do not match')

    def test_with_requests_turned_off_the_form_goes_to_sign_in(self):
        os.remove(self.flag)
        r = self.post()
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers['Location'].endswith('/login'))
        self.assertEqual(self.mod.load_pending_registrations(), [])

    def test_the_mail_to_the_admin_shows_each_value_as_typed(self):
        self.assert_saved(self.post(full_name='Sean <O\'Neil>', email='sean@example.org',
                                    reason='Mutual aid & <b>training</b>'))
        self.assertEqual(len(self.mail), 1)
        (subject, body), _ = self.mail[0]
        page = Page(body)
        self.assertLessEqual(set(page.tags), {'div', 'h2', 'table', 'tr', 'td', 'strong', 'p', 'a', 'hr'})
        for typed in ("Sean <O'Neil>", AGENCY, 'sean@example.org', 'soneil', 'Mutual aid & <b>training</b>'):
            self.assertIn(typed, page.text)
        self.assertNotIn('\n', subject)


class RowsFromAnEarlierVersion(EditorTestCase):
    """A request or a user saved before this change is approved, shown, edited and deleted as before."""

    OLD = {'full_name': 'Old <i>Row</i>', 'email': 'not an email "x"', 'agency': 'A' * 300 + '<b>',
           'username': 'oldrow', 'password': 'plain-text-from-long-ago', 'requested_at': '2025-01-01T00:00:00'}

    def setUp(self):
        super().setUp()
        self.mail = []
        p = mock.patch.object(self.mod, 'send_email',
                              side_effect=lambda *a, **k: self.mail.append((a, k)) or (True, ''))
        p.start()
        self.addCleanup(p.stop)
        self.mod.save_pending_registrations([dict(self.OLD)])

    def user(self, name):
        rows = self.client.get('/api/webeditor/users').get_json()['users']
        return next((u for u in rows if u['username'] == name), None)

    def test_the_pending_list_gives_the_row_as_saved(self):
        rows = self.client.get('/api/webeditor/registrations/pending').get_json()['pending']
        self.assertEqual([(r['full_name'], r['email'], r['agency']) for r in rows],
                         [(self.OLD['full_name'], self.OLD['email'], self.OLD['agency'])])

    def test_approve_then_edit_then_delete(self):
        r = self.client.post('/api/webeditor/registrations/approve', json={'username': 'oldrow', 'role': 'viewer'})
        self.assertEqual(r.get_json(), {'success': True})
        self.assertEqual(self.mod.load_pending_registrations(), [])
        row = self.user('oldrow')
        self.assertEqual((row['email'], row['agency'], row['role']),
                         (self.OLD['email'], self.OLD['agency'], 'viewer'))
        # The approval mail greets the person by the name as typed.
        (_, body), _ = self.mail[0]
        page = Page(body)
        self.assertNotIn('i', page.tags)
        self.assertIn('Old <i>Row</i>', page.text)

        # Change only the role: the old email and agency go back unchanged, as the page sends them.
        r = self.client.post('/api/webeditor/users/update', json={
            'username': 'oldrow', 'email': self.OLD['email'], 'agency': self.OLD['agency'], 'role': 'admin'})
        self.assertTrue(r.get_json()['success'], r.get_data(as_text=True))
        self.assertEqual(self.user('oldrow')['role'], 'admin')

        r = self.client.post('/api/webeditor/users/update', json={
            'username': 'oldrow', 'email': 'old.row@agency.gov', 'agency': "O'Brien & Sons", 'role': 'viewer'})
        self.assertTrue(r.get_json()['success'])
        row = self.user('oldrow')
        self.assertEqual((row['email'], row['agency'], row['role']), ('old.row@agency.gov', "O'Brien & Sons", 'viewer'))

        r = self.client.post('/api/webeditor/users/delete', json={'username': 'oldrow'})
        self.assertTrue(r.get_json()['success'], r.get_data(as_text=True))
        self.assertIsNone(self.user('oldrow'))

    def test_deny_removes_the_row_and_greets_by_the_name_as_typed(self):
        r = self.client.post('/api/webeditor/registrations/deny', json={'username': 'oldrow'})
        self.assertTrue(r.get_json()['success'], r.get_data(as_text=True))
        self.assertEqual(self.mod.load_pending_registrations(), [])
        (_, body), _ = self.mail[0]
        page = Page(body)
        self.assertNotIn('i', page.tags)
        self.assertIn('Old <i>Row</i>', page.text)

    def test_an_admin_can_still_add_a_user_with_a_short_note_for_an_email(self):
        # The Add User form is the admin's own; it keeps what the admin types.
        r = self.client.post('/api/webeditor/users/add', json={
            'username': 'radio room', 'email': 'no email, call 555-0100', 'password': 'correct horse 9',
            'role': 'viewer'})
        self.assertTrue(r.get_json()['success'], r.get_data(as_text=True))
        self.assertEqual(self.user('radio room')['email'], 'no email, call 555-0100')


if __name__ == '__main__':
    unittest.main()
