"""The open `any` user from upstream's default mediamtx.yml (ops #2883).

A Rocky 9 box that installed with v2.1.7 (or older) and was never changed keeps upstream's open
`any` user: anyone can watch and publish with no sign-in. Later installers write a safe user list, but
a re-run keeps the old file (ops #1315), so those boxes stay open. The console must say so in plain
words on every admin tab, and offer two buttons: close it, or keep it open on purpose.

These tests check, one per customer state:
  1. when the notice shows (open upstream layout in both indents; read-only open; the Ubuntu template;
     public access switched on in the console; closed by hand; two `any` entries with a path),
  2. "Keep it open on purpose": it saves a note, changes no user, and hides the notice for good,
  3. "Close it": a backup first, only the open entry leaves, the local `any` entry keeps read, publish
     and playback for the console and the test stream, the file is valid YAML, and MediaMTX restarts,
  4. a close that cannot finish (no backup, restart fails, unit does not stay up) puts the old file back,
  5. nothing closes by itself: the only caller of the close is its route, and a viewer cannot reach it,
  6. the page: the banner is in the admin page only, and the text says "publish".

Run: python3 -I -m unittest discover -s tests -p 'test_open_any_user_ops2883.py' -v
     (needs flask, ruamel.yaml, psutil, requests)
"""
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_download_pins import EditorTestCase  # noqa: E402

try:
    from ruamel.yaml import YAML
except ImportError:  # pragma: no cover
    YAML = None

# Upstream's default list, as the v2.1.7 Rocky script left it (entries and comments at column 0).
UPSTREAM_TAIL = """authHTTPAddress:
# Actions to exclude from HTTP-based authentication.
authHTTPExclude:
- action: api
- action: metrics
- action: pprof
pathDefaults:
  overridePublisher: yes
paths:
  all_others:
"""

UPSTREAM_USERS = """authInternalUsers:
# Default unprivileged user.
# Username. 'any' means any user, including anonymous ones.
- user: any
  # Password. Not used in case of 'any' user.
  pass:
  # IPs or networks allowed to use this user. An empty list means any IP.
  ips: []
  # List of permissions.
  permissions:
  # Available actions are: publish, read, playback, api, metrics, pprof.
  - action: publish
    # An empty path means any path.
    path:
  - action: read
    path:
  - action: playback
    path:

# Default administrator.
# This allows to use the API, metrics and PPROF without authentication,
# if the IP is localhost.
- user: any
  pass:
  ips: ['127.0.0.1', '::1']
  permissions:
  - action: api
  - action: metrics
  - action: pprof

"""

HEAD = "logLevel: info\nauthMethod: internal\n"


def upstream_config(indent=False):
    users = UPSTREAM_USERS
    if indent:
        # The layout the Rocky console tests already carry: entries indented by two.
        users = '\n'.join(('  ' + ln if ln.strip() else ln) for ln in users.split('\n'))
        users = users.replace('  authInternalUsers:', 'authInternalUsers:', 1)
    return HEAD + users + UPSTREAM_TAIL


# What the Ubuntu installer and the safe Rocky script write: no open entry.
SAFE_USERS = """authInternalUsers:
# Internal FFmpeg - localhost only
- user: any
  ips: ['127.0.0.1', '::1']
  permissions:
  - action: read
  - action: publish
  - action: api
  - action: metrics
  - action: pprof
# Installer user - publish and read
- user: "operator"
  pass: "secret-pass"
  ips: []
  permissions:
  - action: publish
  - action: read
  - action: playback
# HLS PLAYER
- user: hlsviewer
  pass: changeme
  ips: []
  permissions:
  - action: read
# Public test stream - no auth, teststream only
- user: any
  pass: ''
  ips: []
  permissions:
  - action: read
    path: teststream

"""

# An open entry that can only read, added by hand after a safe install.
READ_ONLY_OPEN = """- user: any
  pass: ''
  ips: []
  permissions:
  - action: read
"""

OPEN_PUBLIC = """# PUBLIC
- user: any
  pass: ''
  ips: []
  permissions:
  - action: read
  - action: publish
  - action: playback
"""


def safe_config():
    return HEAD + SAFE_USERS + UPSTREAM_TAIL


class Base(EditorTestCase):
    def setUp(self):
        super().setUp()
        self.mod.CONFIG_FILE = os.path.join(self._tmp.name, 'mediamtx.yml')
        self.mod.BACKUP_DIR = os.path.join(self._tmp.name, 'backups')
        self.restarts = []
        self.restart_fails = False
        self.unit_ok = True

        def fake_restart(*a, **k):
            self.restarts.append(1)
            if self.restart_fails:
                raise RuntimeError('Failed to restart MediaMTX: unit is masked')
        self.mod.mtx_restart_checked = fake_restart
        self.mod.mtx_wait_active = lambda *a, **k: (self.unit_ok, 'active' if self.unit_ok else 'failed')
        self.mod.time.sleep = lambda *a, **k: None
        self.write_config(upstream_config())

    def write_config(self, text):
        with open(self.mod.CONFIG_FILE, 'w') as f:
            f.write(text)

    def config(self):
        with open(self.mod.CONFIG_FILE) as f:
            return f.read()

    def notice(self):
        r = self.client.get('/api/public-access/notice')
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        return r.get_json()

    def backups(self):
        if not os.path.isdir(self.mod.BACKUP_DIR):
            return []
        return sorted(os.listdir(self.mod.BACKUP_DIR))

    def entries(self, text=None):
        """The authInternalUsers entries as data."""
        data = YAML(typ='safe').load(text if text is not None else self.config())
        return data['authInternalUsers']

    def actions(self, entry):
        return {p['action'] for p in (entry.get('permissions') or [])}

    def open_entries(self, text=None):
        return [e for e in self.entries(text)
                if e.get('user') == 'any' and not e.get('ips')
                and not any(p.get('path') for p in (e.get('permissions') or []))]

    def local_actions(self, text=None):
        got = set()
        for e in self.entries(text):
            if e.get('user') == 'any' and e.get('ips') and set(e['ips']) <= {'127.0.0.1', '::1'}:
                got |= self.actions(e)
        return got


@unittest.skipIf(YAML is None, 'ruamel.yaml is needed')
class WhenTheNoticeShows(Base):
    def test_open_upstream_list_shows_it_with_publish(self):
        n = self.notice()
        self.assertTrue(n['show'], n)
        self.assertTrue(n['can_publish'], n)
        self.assertTrue(n['can_read'], n)

    def test_open_upstream_list_with_indented_entries_shows_it(self):
        self.write_config(upstream_config(indent=True))
        n = self.notice()
        self.assertTrue(n['show'], n)
        self.assertTrue(n['can_publish'], n)

    def test_open_read_only_entry_shows_it_without_publish(self):
        self.write_config(HEAD + SAFE_USERS.rstrip('\n') + '\n' + READ_ONLY_OPEN + UPSTREAM_TAIL)
        n = self.notice()
        self.assertTrue(n['show'], n)
        self.assertTrue(n['can_read'], n)
        self.assertFalse(n['can_publish'], n)

    def test_the_ubuntu_and_safe_rocky_list_shows_nothing(self):
        # Two `any` entries: one local, one for the test stream path only. Neither is open.
        self.write_config(safe_config())
        n = self.notice()
        self.assertFalse(n['show'], n)

    def test_closed_by_hand_shows_nothing(self):
        text = self.config()
        start, end = self.mod.find_public_any_block(text.split('\n'))
        lines = text.split('\n')
        self.write_config('\n'.join(lines[:start] + lines[end:]))
        self.assertFalse(self.notice()['show'])

    def test_public_access_switched_on_in_the_console_shows_nothing(self):
        # The admin chose it: the switch marks the entry PUBLIC in the group file.
        self.write_config(safe_config())
        self.assertFalse(self.notice()['show'])
        r = self.client.post('/api/public-access/toggle')
        self.assertTrue(r.get_json()['enabled'], r.get_json())
        n = self.notice()
        self.assertFalse(n['show'], n)

    def test_no_config_file_shows_nothing_and_does_not_fail(self):
        os.remove(self.mod.CONFIG_FILE)
        self.assertFalse(self.notice()['show'])


@unittest.skipIf(YAML is None, 'ruamel.yaml is needed')
class KeepItOpenOnPurpose(Base):
    def test_keep_hides_the_notice_and_changes_no_user(self):
        before = self.config()
        self.assertTrue(self.notice()['show'])
        r = self.client.post('/api/public-access/keep')
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertTrue(r.get_json()['success'])
        self.assertFalse(self.notice()['show'])
        self.assertEqual(self.config(), before)
        self.assertEqual(self.restarts, [])
        self.assertEqual(self.backups(), [])

    def test_the_note_is_a_file_so_it_survives_a_console_restart(self):
        self.client.post('/api/public-access/keep')
        self.assertTrue(os.path.exists(self.mod.OPEN_ANY_NOTE_FILE))
        with open(self.mod.OPEN_ANY_NOTE_FILE) as f:
            note = json.load(f)
        self.assertTrue(note.get('kept'))
        fresh = self.mod.app.test_client()
        with fresh.session_transaction() as s:
            s['logged_in'] = True
            s['role'] = 'admin'
            s['username'] = 'admin'
        self.assertFalse(fresh.get('/api/public-access/notice').get_json()['show'])

    def test_the_public_access_switch_still_shows_it_is_on_after_keep(self):
        self.client.post('/api/public-access/keep')
        self.assertTrue(self.client.get('/api/public-access/status').get_json()['enabled'])


@unittest.skipIf(YAML is None, 'ruamel.yaml is needed')
class CloseIt(Base):
    def close(self):
        r = self.client.post('/api/public-access/close')
        return r, r.get_json()

    def test_close_removes_only_the_open_entry(self):
        before = self.config()
        r, body = self.close()
        self.assertEqual(r.status_code, 200, body)
        self.assertTrue(body['success'], body)
        self.assertNotIn('warning', body)
        after = self.config()
        self.assertEqual(self.open_entries(after), [])
        self.assertIsNone(self.mod.find_public_any_block(after.split('\n')))
        # Everything outside the open entry is still there.
        for keep in ('authHTTPExclude:', 'overridePublisher: yes', 'all_others:', 'logLevel: info',
                     'Default administrator'):
            self.assertIn(keep, after)
        self.assertIn('action: api', after)
        self.assertEqual(len(self.open_entries(before)), 1)

    def test_close_makes_a_backup_first_and_the_backup_is_the_old_file(self):
        before = self.config()
        self.close()
        saved = self.backups()
        self.assertEqual(len(saved), 1, saved)
        with open(os.path.join(self.mod.BACKUP_DIR, saved[0])) as f:
            self.assertEqual(f.read(), before)

    def test_close_keeps_the_console_and_test_stream_working(self):
        # Upstream's local entry holds api, metrics and pprof only. The console Watch, the test stream and
        # the local ffmpeg read and publish through `any` from 127.0.0.1, so close gives it those.
        self.assertEqual(self.local_actions(), {'api', 'metrics', 'pprof'})
        self.close()
        self.assertTrue({'read', 'publish', 'playback', 'api', 'metrics', 'pprof'} <= self.local_actions(),
                        self.local_actions())

    def test_close_gives_the_local_entry_no_more_than_it_needs_to_the_outside(self):
        self.close()
        for e in self.entries():
            if e.get('user') == 'any' and not e.get('ips'):
                self.fail('an any entry with no ip limit is left: %r' % e)

    def test_the_new_file_is_valid_yaml_in_both_layouts(self):
        for indent in (False, True):
            with self.subTest(indent=indent):
                self.write_config(upstream_config(indent=indent))
                r, body = self.close()
                self.assertTrue(body['success'], body)
                entries = self.entries()
                self.assertTrue(entries)
                self.assertEqual(self.open_entries(), [])
                self.assertTrue({'read', 'publish'} <= self.local_actions())

    def test_close_adds_the_read_only_viewer_the_watch_button_needs(self):
        # Found on the Rocky 9 box test (ops #2883): a box from v2.1.7 has no hlsviewer user. The Watch (HLS)
        # button reads port 8888 from the browser with that sign-in, and it got a 401 once the open user went.
        for indent in (False, True):
            with self.subTest(indent=indent):
                self.write_config(upstream_config(indent=indent))
                self.assertNotIn('hlsviewer', [e.get('user') for e in self.entries()])
                r, body = self.close()
                self.assertTrue(body['success'], body)
                self.assertTrue(body['viewer_added'], body)
                self.assertIn('hlsviewer', body['message'])
                viewers = [e for e in self.entries() if e.get('user') == 'hlsviewer']
                self.assertEqual(len(viewers), 1, viewers)
                v = viewers[0]
                self.assertEqual(self.actions(v), {'read'})
                self.assertFalse(v.get('ips'))
                self.assertRegex(str(v.get('pass')), r'^[A-Za-z0-9]{16}$')
                cred = self.mod.get_hlsviewer_credential()
                self.assertEqual(cred['username'], 'hlsviewer')
                self.assertEqual(cred['password'], str(v['pass']))

    def test_close_leaves_an_existing_viewer_as_it_is(self):
        self.write_config(HEAD + SAFE_USERS.rstrip('\n') + '\n' + OPEN_PUBLIC + UPSTREAM_TAIL)
        before = [e for e in self.entries() if e.get('user') == 'hlsviewer']
        r, body = self.close()
        self.assertTrue(body['success'], body)
        self.assertFalse(body['viewer_added'], body)
        self.assertEqual([e for e in self.entries() if e.get('user') == 'hlsviewer'], before)
        self.assertNotIn('hlsviewer', body['message'])

    def test_a_viewer_is_not_added_when_nothing_was_open(self):
        self.write_config(safe_config())
        r, body = self.close()
        self.assertTrue(body['success'])
        self.assertNotIn('viewer_added', body)

    def test_close_restarts_mediamtx_once_and_the_notice_is_gone(self):
        self.close()
        self.assertEqual(self.restarts, [1])
        self.assertFalse(self.notice()['show'])

    def test_close_leaves_other_any_entries_and_named_users(self):
        # A list with a named user, a hidden viewer and a test-stream `any` plus the open one.
        text = HEAD + SAFE_USERS.rstrip('\n') + '\n' + OPEN_PUBLIC + UPSTREAM_TAIL
        self.write_config(text)
        self.mod.save_group_metadata({})
        n = self.notice()
        self.assertTrue(n['show'], n)
        self.close()
        users = [e.get('user') for e in self.entries()]
        self.assertIn('operator', users)
        self.assertIn('hlsviewer', users)
        scoped = [e for e in self.entries() if e.get('user') == 'any'
                  and any(p.get('path') == 'teststream' for p in e.get('permissions', []))]
        self.assertEqual(len(scoped), 1)
        self.assertEqual(self.open_entries(), [])

    def test_a_named_user_is_not_changed(self):
        self.write_config(HEAD + SAFE_USERS.rstrip('\n') + '\n' + OPEN_PUBLIC + UPSTREAM_TAIL)
        self.mod.save_group_metadata({})
        before = [e for e in self.entries() if e.get('user') == 'operator']
        self.close()
        self.assertEqual([e for e in self.entries() if e.get('user') == 'operator'], before)

    def test_close_when_nothing_is_open_changes_nothing(self):
        self.write_config(safe_config())
        before = self.config()
        r, body = self.close()
        self.assertEqual(r.status_code, 200)
        self.assertTrue(body['success'])
        self.assertEqual(self.config(), before)
        self.assertEqual(self.restarts, [])
        self.assertEqual(self.backups(), [])

    def test_close_clears_the_keep_note_and_the_public_mark(self):
        self.client.post('/api/public-access/keep')
        self.mod.save_group_metadata({'any': 'PUBLIC'})
        self.close()
        self.assertNotIn('any', self.mod.load_group_metadata())
        self.assertFalse(os.path.exists(self.mod.OPEN_ANY_NOTE_FILE) and
                         json.load(open(self.mod.OPEN_ANY_NOTE_FILE)).get('kept'))

    def test_close_works_on_a_file_with_the_public_toggle_comment(self):
        self.write_config(HEAD + SAFE_USERS.rstrip('\n') + '\n' + OPEN_PUBLIC + UPSTREAM_TAIL)
        r, body = self.close()
        self.assertTrue(body['success'], body)
        self.assertNotIn('# PUBLIC', self.config())

    def test_the_public_access_switch_reads_off_after_close(self):
        self.close()
        self.assertFalse(self.client.get('/api/public-access/status').get_json()['enabled'])


@unittest.skipIf(YAML is None, 'ruamel.yaml is needed')
class CloseThatCannotFinish(Base):
    def test_no_backup_means_no_change(self):
        before = self.config()
        self.mod.backup_config_file = lambda reason: None
        r = self.client.post('/api/public-access/close')
        body = r.get_json()
        self.assertFalse(body['success'], body)
        self.assertEqual(r.status_code, 500)
        self.assertIn('backup', body['error'].lower())
        self.assertEqual(self.config(), before)
        self.assertEqual(self.restarts, [])

    def test_a_restart_that_fails_puts_the_old_file_back_and_says_so(self):
        before = self.config()
        self.restart_fails = True
        r = self.client.post('/api/public-access/close')
        body = r.get_json()
        self.assertFalse(body['success'], body)
        self.assertEqual(self.config(), before)
        self.assertIn('old', body['error'].lower())
        self.assertTrue(self.notice()['show'])

    def test_a_unit_that_does_not_stay_up_puts_the_old_file_back(self):
        before = self.config()
        self.unit_ok = False
        r = self.client.post('/api/public-access/close')
        body = r.get_json()
        self.assertFalse(body['success'], body)
        self.assertEqual(self.config(), before)
        # one restart for the new file, one for the old file
        self.assertEqual(len(self.restarts), 2)

    def test_a_file_that_would_not_parse_is_never_written(self):
        before = self.config()
        orig = self.mod.with_localhost_any_grants
        self.mod.with_localhost_any_grants = lambda lines: orig(lines) + ['\n[unclosed: {\n']
        r = self.client.post('/api/public-access/close')
        self.assertFalse(r.get_json()['success'])
        self.assertEqual(self.config(), before)
        self.assertEqual(self.restarts, [])


@unittest.skipIf(YAML is None, 'ruamel.yaml is needed')
class NothingClosesByItself(Base):
    def test_only_the_close_route_calls_the_close(self):
        with open(self.mod.__file__ if hasattr(self.mod, '__file__') else
                  os.path.join(os.path.dirname(__file__), '..', 'config-editor', 'mediamtx_config_editor.py'),
                  encoding='utf-8') as f:
            text = f.read()
        calls = re.findall(r'close_open_any_user\(', text)
        # one definition and one call, in the route
        self.assertEqual(len(calls), 2, calls)
        route = text.index("@app.route('/api/public-access/close'")
        call = text.index('close_open_any_user(', route)
        self.assertLess(call - route, 600)

    def test_a_page_load_changes_nothing(self):
        before = self.config()
        self.client.get('/')
        self.client.get('/api/public-access/notice')
        self.client.get('/api/public-access/status')
        self.assertEqual(self.config(), before)
        self.assertEqual(self.restarts, [])
        self.assertEqual(self.backups(), [])

    def test_a_viewer_cannot_close_or_keep(self):
        c = self.mod.app.test_client()
        with c.session_transaction() as s:
            s['logged_in'] = True
            s['role'] = 'viewer'
            s['username'] = 'v'
        before = self.config()
        for url in ('/api/public-access/close', '/api/public-access/keep'):
            r = c.post(url)
            self.assertEqual(r.status_code, 403, url)
        self.assertEqual(c.get('/api/public-access/notice').status_code, 403)
        self.assertEqual(self.config(), before)
        self.assertEqual(self.restarts, [])
        self.assertFalse(os.path.exists(self.mod.OPEN_ANY_NOTE_FILE))


class ThePage(Base):
    def test_the_admin_page_has_the_banner_and_the_buttons(self):
        page = self.client.get('/').get_data(as_text=True)
        self.assertIn('id="open-any-banner"', page)
        self.assertIn('closeOpenAnyUser()', page)
        self.assertIn('keepOpenAnyUser()', page)
        self.assertIn('setTimeout(loadOpenAnyNotice,', page)

    def test_the_banner_is_outside_every_tab_so_it_shows_on_all_of_them(self):
        page = self.client.get('/').get_data(as_text=True)
        banner = page.index('id="open-any-banner"')
        first_tab = page.index('id="dashboard" class="tab-content')
        self.assertLess(banner, first_tab)

    def test_the_viewer_page_has_no_banner_and_makes_no_call(self):
        c = self.mod.app.test_client()
        with c.session_transaction() as s:
            s['logged_in'] = True
            s['role'] = 'viewer'
            s['username'] = 'v'
        page = c.get('/').get_data(as_text=True)
        self.assertNotIn('id="open-any-banner"', page)
        # The functions are in the shared script; only the admin block calls the notice on page load.
        self.assertNotIn('setTimeout(loadOpenAnyNotice, 200)', page)
        admin = self.client.get('/').get_data(as_text=True)
        self.assertIn('setTimeout(loadOpenAnyNotice, 200)', admin)

    def test_the_banner_says_in_plain_words_what_is_open_and_what_stops(self):
        page = self.client.get('/').get_data(as_text=True)
        start = page.index('id="open-any-banner"')
        text = page[start:start + 3000]
        self.assertIn('no user name and password', text)
        self.assertIn('publish', text)
        self.assertIn('Close it', text)
        self.assertIn('Keep it open on purpose', text)

    def test_the_confirm_says_what_stops_and_what_keeps_working(self):
        page = self.client.get('/').get_data(as_text=True)
        start = page.index('function closeOpenAnyUser')
        text = page[start:start + 1800]
        self.assertIn('confirm(', text)
        self.assertIn('backup', text.lower())
        self.assertIn('stop', text.lower())

    def test_the_public_access_card_says_publish(self):
        page = self.client.get('/').get_data(as_text=True)
        start = page.index('id="public-access-toggle"')
        card = page[start - 900:start]
        self.assertIn('publish', card.lower())


# --- the Rocky 9 installer: a re-run keeps the old file, warns, and changes no user -------------------

from installer_sandbox import ROCKY_SCRIPT, ROCKY_STDIN, Sandbox, fake_mediamtx  # noqa: E402

KEPT_UPSTREAM = """logLevel: info
authInternalUsers:
- user: any
  pass:
  ips: []
  permissions:
  - action: publish
    path:
  - action: read
    path:
  - action: playback
    path:

- user: any
  pass:
  ips: ['127.0.0.1', '::1']
  permissions:
  - action: api
  - action: metrics
  - action: pprof
paths:
  all_others:
"""

KEPT_READ_ONLY = KEPT_UPSTREAM.replace("  - action: publish\n    path:\n", "").replace(
    "  - action: playback\n    path:\n", "")

KEPT_SAFE = """logLevel: info
authInternalUsers:
- user: any
  pass:
  ips: ['127.0.0.1', '::1']
  permissions:
  - action: read
  - action: publish
  - action: api
- user: "operator"
  pass: "Secret-1"
  ips: []
  permissions:
  - action: publish
  - action: read
- user: hlsviewer
  pass: Viewer-1
  ips: []
  permissions:
  - action: read
- user: any
  pass:
  ips: []
  permissions:
  - action: read
    path: teststream
paths:
  all_others:
"""

KEPT_SAFE_BLOCK_IPS = KEPT_SAFE.replace(
    "  ips: ['127.0.0.1', '::1']\n", "  ips:\n  - 127.0.0.1\n  - '::1'\n")


class RockyReRunWarns(unittest.TestCase):
    """The Rocky 9 script run again on a box with an old file. It keeps the file and warns."""

    def setUp(self):
        self.sb = Sandbox(with_firewalld=True)
        self.addCleanup(self.sb.cleanup)
        self.sb.checkout()

    def rerun(self, config):
        self.sb.installed(fake_mediamtx('1.0.0'), config)
        self.sb.release(fake_mediamtx('9.9.9'), with_config=True)
        r = self.sb.run(ROCKY_SCRIPT, stdin=ROCKY_STDIN)
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, out)
        self.assertIn('Existing configuration kept', out)
        return out

    def test_the_open_upstream_user_gets_a_warning_that_names_what_is_open(self):
        out = self.rerun(KEPT_UPSTREAM)
        self.assertIn('lets ANYONE use this server without a password', out)
        self.assertIn('publish, read, playback', out)

    def test_the_warning_says_nothing_was_changed_and_how_to_close_it(self):
        out = self.rerun(KEPT_UPSTREAM)
        self.assertIn('does NOT change it', out)
        self.assertIn("press 'Close it'", out)
        self.assertIn('remove that', out)
        self.assertIn('systemctl restart mediamtx', out)

    def test_the_users_are_not_changed(self):
        self.rerun(KEPT_UPSTREAM)
        cfg = self.sb.read(self.sb.config)
        self.assertIn("- user: any\n  pass:\n  ips: []\n  permissions:\n  - action: publish\n", cfg)
        self.assertNotIn('addusernamehere', cfg)

    def test_the_warning_is_repeated_at_the_end_of_the_run(self):
        out = self.rerun(KEPT_UPSTREAM)
        done = out.index('Installation Complete!')
        self.assertIn('anyone can still use this server without a password', out[done:])

    def test_an_open_read_only_user_is_warned_too(self):
        out = self.rerun(KEPT_READ_ONLY)
        self.assertIn('lets ANYONE use this server without a password', out)
        self.assertIn('read rights', out)
        self.assertNotIn('publish', out.split('WARNING')[1].split('To close it')[0])

    def test_the_safe_list_gets_no_warning(self):
        out = self.rerun(KEPT_SAFE)
        self.assertNotIn('ANYONE', out)
        self.assertNotIn('anyone can still use', out)

    def test_a_local_only_user_written_as_a_block_list_gets_no_warning(self):
        out = self.rerun(KEPT_SAFE_BLOCK_IPS)
        self.assertNotIn('ANYONE', out)


CADDY_SCRIPT_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                 'rocky-9', 'Rocky_9_Caddy_setup.sh')
INSTALL_SCRIPT_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                   'rocky-9', 'Rocky_9_MediaMTX_install.sh')


def _function_text(path):
    text = open(path, encoding='utf-8').read()
    m = re.search(r'^open_any_actions\(\) \{\n.*?^\}\n', text, re.S | re.M)
    assert m, path
    return m.group(0)


class RockyCaddyScriptWarns(unittest.TestCase):
    """The Rocky Caddy script puts a name on the box, so the box is reachable from the internet. It warns
    about an open `any` user (same words as the installer's) and never changes a user."""

    def warning_for(self, config):
        import subprocess
        import tempfile
        text = open(CADDY_SCRIPT_PATH, encoding='utf-8').read()
        start = text.index('open_any_actions() {')
        end = text.index('echo ""\necho "=========================================="\necho "Installation Complete!"')
        piece = text[start:end]
        with tempfile.TemporaryDirectory() as d:
            cfg = os.path.join(d, 'mediamtx.yml')
            with open(cfg, 'w', encoding='utf-8') as f:
                f.write(config)
            piece = piece.replace('/usr/local/etc/mediamtx.yml', cfg)
            r = subprocess.run(['bash', '-ec', piece], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(cfg, encoding='utf-8') as f:
                self.assertEqual(f.read(), config, 'the script changed the config')
            return r.stdout

    def test_the_function_is_the_same_text_as_the_installers(self):
        self.assertEqual(_function_text(CADDY_SCRIPT_PATH), _function_text(INSTALL_SCRIPT_PATH))

    def test_the_open_upstream_user_gets_the_warning_and_the_file_is_not_changed(self):
        out = self.warning_for(KEPT_UPSTREAM)
        self.assertIn('anyone can use this server without a password (publish, read, playback)', out)
        self.assertIn('did NOT change it', out)
        self.assertIn("press 'Close it'", out)

    def test_an_open_read_only_user_is_warned_too(self):
        out = self.warning_for(KEPT_READ_ONLY)
        self.assertIn('(read)', out)

    def test_the_safe_list_gets_no_warning(self):
        self.assertEqual(self.warning_for(KEPT_SAFE).strip(), '')

    def test_a_missing_config_gets_no_warning_and_no_error(self):
        text = open(CADDY_SCRIPT_PATH, encoding='utf-8').read()
        self.assertIn('if [ -f /usr/local/etc/mediamtx.yml ]; then', text)


if __name__ == '__main__':
    unittest.main()
