"""Six routes that change settings are for admins only; a viewer gets a JSON 403 (ops #1861).

Before: /api/recordings/settings (POST), /api/recordings/delete/<file>, /api/protocols/toggle,
/api/public-access/toggle, /api/teststream-viewer/toggle and /api/srt-passphrase/toggle had only
@login_required, so a signed-in viewer (who sees only the Active Streams tab) could call them with
curl or the browser console even though the page hides the controls. Now they answer a viewer with
403 and {"success": false, "error": "Admin privileges required"} and change nothing. An admin is
not changed, and a signed-out request gets a JSON 401 (ops #1823; it went to the login page before).

Run: python3 -I -m unittest discover -s tests -v   (needs flask, ruamel.yaml, psutil, requests)
Run against another editor file (the proof that the tests fail without the fix):
     MTX_EDITOR_UNDER_TEST=/path/to/old/mediamtx_config_editor.py python3 -I -m unittest tests.test_admin_only_routes_ops1861

The console file is loaded with its /opt and /usr/local paths moved into a temp sandbox, like the
other tests. Nothing here starts MediaMTX, a firewall command or a restart: those calls are replaced.
"""
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_download_pins  # noqa: E402

if os.environ.get('MTX_EDITOR_UNDER_TEST'):
    test_download_pins.EDITOR = os.environ['MTX_EDITOR_UNDER_TEST']

CONFIG = """logLevel: info
rtsp: yes
hls: yes
rtmp: yes
srt: yes
webrtc: no
pathDefaults:
  record: no
paths:
  all_others:
"""

# (method, url, JSON body). Each body is one a real admin click would send.
ROUTES = [
    ('post', '/api/recordings/settings', {'enabled': True, 'retention': '72h'}),
    ('post', '/api/recordings/delete/clip1.ts', None),
    ('post', '/api/protocols/toggle', {'protocol': 'rtsp', 'enabled': False}),
    ('post', '/api/public-access/toggle', None),
    ('post', '/api/teststream-viewer/toggle', None),
    ('post', '/api/srt-passphrase/toggle', {'enabled': True}),
]


class AdminOnlyRoutes(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.mod = test_download_pins.load_editor(self._tmp.name)
        self.mod.app.config['TESTING'] = True
        with open(self.mod.CONFIG_FILE, 'w') as f:
            f.write(CONFIG)
        os.makedirs(self.mod.RECORDINGS_DIR, exist_ok=True)
        self.recording = os.path.join(self.mod.RECORDINGS_DIR, 'clip1.ts')
        with open(self.recording, 'wb') as f:
            f.write(b'video')
        # Nothing may restart MediaMTX or run a shell command here.
        for target, name in ((self.mod, 'mtx_restart_checked'),):
            p = mock.patch.object(target, name, return_value=None)
            p.start()
            self.addCleanup(p.stop)
        # A shell command is recorded and answered with success; a viewer test asserts none ran.
        self.shell = []
        done = subprocess.CompletedProcess([], 0, stdout='', stderr='')

        def fake(*args, **kwargs):
            self.shell.append(args)
            return done
        for name in ('run', 'check_output', 'check_call', 'call'):
            p = mock.patch('subprocess.' + name, side_effect=fake)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch('os.system', side_effect=lambda *a: self.shell.append(a) or 0)
        p.start()
        self.addCleanup(p.stop)

    def client(self, role):
        c = self.mod.app.test_client()
        if role:
            with c.session_transaction() as s:
                s['logged_in'] = True
                s['role'] = role
                s['username'] = role + '-user'
        return c

    def call(self, role, method, url, body):
        c = self.client(role)
        return getattr(c, method)(url, json=body) if body is not None else getattr(c, method)(url)

    def config_text(self):
        with open(self.mod.CONFIG_FILE) as f:
            return f.read()

    def test_viewer_gets_a_json_403_on_each_route(self):
        for method, url, body in ROUTES:
            with self.subTest(url=url):
                r = self.call('viewer', method, url, body)
                self.assertEqual(r.status_code, 403)
                self.assertEqual(r.get_json(), {'success': False, 'error': 'Admin privileges required'})

    def test_viewer_changes_nothing(self):
        for method, url, body in ROUTES:
            self.call('viewer', method, url, body)
        self.assertEqual(self.config_text(), CONFIG)
        self.assertTrue(os.path.exists(self.recording), 'a viewer deleted a recording')
        self.assertEqual(self.shell, [], 'a viewer made the console run a command')

    def test_a_session_with_no_role_is_refused_too(self):
        for method, url, body in ROUTES:
            with self.subTest(url=url):
                c = self.mod.app.test_client()
                with c.session_transaction() as s:
                    s['logged_in'] = True
                r = getattr(c, method)(url, json=body) if body is not None else getattr(c, method)(url)
                self.assertEqual(r.status_code, 403)

    def test_signed_out_gets_json_401_not_the_login_page(self):
        # ops #1823: every /api/ route answers a signed-out fetch with JSON the page can show.
        for method, url, body in ROUTES:
            with self.subTest(url=url):
                r = self.call(None, method, url, body)
                self.assertEqual(r.status_code, 401)
                self.assertTrue(r.is_json)
                self.assertFalse(r.get_json()['success'])

    def test_admin_still_reaches_each_route(self):
        # Not a 403 and not a redirect: the admin's request got as far as the handler.
        for method, url, body in ROUTES:
            with self.subTest(url=url):
                r = self.call('admin', method, url, body)
                self.assertNotIn(r.status_code, (302, 401, 403), r.get_data(as_text=True)[:200])

    def test_admin_save_and_delete_still_work(self):
        r = self.call('admin', 'post', '/api/recordings/settings', {'enabled': True, 'retention': '72h'})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertIn('record: yes', self.config_text())
        r = self.call('admin', 'post', '/api/protocols/toggle', {'protocol': 'rtsp', 'enabled': False})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertIn('rtsp: no', self.config_text())
        r = self.call('admin', 'post', '/api/recordings/delete/clip1.ts', None)
        self.assertEqual(r.status_code, 200)
        self.assertFalse(os.path.exists(self.recording))

    def test_viewer_page_has_none_of_the_six_controls(self):
        # No viewer feature calls these routes: the page a viewer gets has none of their buttons.
        r = self.call('viewer', 'get', '/', None)
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        for marker in ('id="public-access-toggle"', 'id="teststream-viewer-toggle"',
                       'onclick="saveRecordingSettings()"', "onchange=\"toggleProtocol("):
            self.assertNotIn(marker, html, marker)

    def test_the_page_calls_the_six_routes_only_from_admin_controls(self):
        # The six routes are called from these JS functions only, and each is started by a
        # button or switch the page shows only to an admin (see the test above).
        src = test_download_pins.EDITOR
        with open(src, encoding='utf-8') as f:
            text = f.read()
        callers = {}
        for fn_url in ('/api/recordings/settings', '/api/recordings/delete/', '/api/protocols/toggle',
                       '/api/public-access/toggle', '/api/teststream-viewer/toggle'):
            # ops #1823: the page sends these through mtxSend / mtxSave (POST unless it says GET), not a bare fetch.
            for m in re.finditer(r"(?:fetch|mtxSend|mtxSave)\('" + re.escape(fn_url), text):
                call = text[m.start():m.start() + 200]
                if m.group(0).startswith('fetch'):
                    reads_only = 'POST' not in call
                else:
                    reads_only = "method: 'GET'" in call[:140]
                if reads_only:
                    continue  # a GET that only reads (loadRecordingSettings) is not one of the six
                fn = re.findall(r'function (\w+)\(', text[:m.start()])[-1]
                callers.setdefault(fn, set()).add(fn_url)
        self.assertEqual(set(callers), {'saveRecordingSettings', 'deleteRecording', 'toggleProtocol',
                                        'togglePublicAccess', 'toggleTestStreamViewer'})
        self.assertNotRegex(text, r"(?:fetch|mtxSend|mtxSave)\('/api/srt-passphrase/toggle")  # no page code calls it at all


if __name__ == '__main__':
    unittest.main()
