"""Every console route has one access level: public, viewer or admin (ops #2819).

The console has two roles. A viewer sees the Active Streams tab, plays a stream, makes a share link
and changes the viewer's own password. All other work (settings, the config text, stream users,
test streams, remote push, recordings, logs, updates) is for an admin.

The rule this file keeps:
  - PUBLIC and VIEWER below are the full lists. Every other route must have an admin check.
    A new route with no admin check fails the first test until a person adds it to a list here.
  - A viewer gets a refusal on every admin route (JSON 403, or the "Access denied" redirect for a
    form route), and the request starts nothing and changes nothing.
  - An admin gets the same answers as before.
  - A remote push target (host and port) is checked before the console uses it.

Run: python3 -I -m unittest discover -s tests -p 'test_route_access_ops2819.py' -v
     (needs flask, ruamel.yaml, psutil, requests)
Run against another editor file:
     MTX_EDITOR_UNDER_TEST=/path/to/mediamtx_config_editor.py python3 -I -m unittest discover -s tests -p 'test_route_access_ops2819.py'

The console file is loaded with its /opt and /usr/local paths moved into a temp sandbox, like the
other tests. No command, network call or restart runs: those calls are replaced.
"""
import ast
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from unittest import mock
from urllib.parse import unquote

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_download_pins  # noqa: E402

if os.environ.get('MTX_EDITOR_UNDER_TEST'):
    test_download_pins.EDITOR = os.environ['MTX_EDITOR_UNDER_TEST']

# Route functions that need no sign-in: the sign-in pages, the files those pages load, and the
# share links (a share link carries its own token).
PUBLIC = {
    'login', 'logout', 'register', 'forgot_password', 'reset_password',
    'check_for_update', 'get_logo', 'serve_vendored_hls_js',
    'shared_stream_page', 'shared_hls_proxy', 'whep_shared',
}
# Route functions a signed-in viewer may use. api_share_mode_set and api_share_links_list are
# reached by a viewer but refuse a viewer in their own code (the sign-in overlay needs that shape).
VIEWER = {
    'index', 'change_password', 'api_status', 'api_streams', 'api_hlsviewer_credential',
    'api_playback_mode_get', 'whep_authenticated', 'api_share_links_generate',
    'api_share_mode_set', 'api_share_links_list',
}
# The routes that are added with a call and not with a decorator: the watch page and its video.
CALL_FORM_ROUTES = {'_watch_stream_impl', '_watch_hls_impl'}
# Endpoint names that differ from the function name (the watch page) or are Flask's own.
PUBLIC_ENDPOINTS = PUBLIC | {'watch_stream', 'watch_hls', 'static'}

ADMIN_CHECKS = {'admin_required', 'admin_api_required'}

STREAM_PW = 'Marker-Stream-Pw-2819'
SRT_PUBLISH = 'Marker-Srt-Publish-2819'
SRT_READ = 'Marker-Srt-Read-2819'
SOURCE_PW = 'Marker-Source-Pw-2819'
FAR_PW = 'Marker-Far-Server-Pw-2819'
FAR_PASSPHRASE = 'Marker-Far-Passphrase-2819'
MARKERS = (STREAM_PW, SRT_PUBLISH, SRT_READ, SOURCE_PW, FAR_PW, FAR_PASSPHRASE)

CONFIG = f"""logLevel: info
api: yes
rtsp: yes
hls: yes
rtmp: yes
srt: yes
webrtc: no
authInternalUsers:
- user: any
  pass:
  ips: ['127.0.0.1', '::1']
  permissions:
  - action: api
  - action: publish
  - action: read
- user: cam1user
  pass: {STREAM_PW}
  ips: []
  permissions:
  - action: publish
    path:
  - action: read
    path:
pathDefaults:
  record: no
  srtPublishPassphrase: {SRT_PUBLISH}
  srtReadPassphrase: {SRT_READ}
paths:
  cam9:
    source: rtsp://feed:{SOURCE_PW}@far.example.test:554/live
  all_others:
"""

PROFILE = {'protocol': 'srt', 'host': 'far.example.test', 'port': '8890', 'path': '', 'username': 'feed',
           'password': FAR_PW, 'transport': 'tcp', 'streamid': 'publish:cam1', 'passphrase': FAR_PASSPHRASE,
           'conn_timeout': 20}

# Routes that only read. An admin gets the marker each one holds; a viewer gets none of them.
READ_ROUTES = [
    ('/get_yaml', STREAM_PW),
    ('/api/yaml/content', STREAM_PW),
    ('/api/mediamtx/users', STREAM_PW),
    ('/api/srt-passphrase/status', SRT_PUBLISH),
    ('/api/external-sources', SOURCE_PW),
    ('/api/test/remote/profiles', FAR_PW),
]

GOOD_HOSTS = ['far.example.test', '203.0.113.10', 'cam_1.example.test', 'a', 'a' * 253, '[2001:db8::1]']
BAD_HOSTS = ['far.example.test/x', 'a b', 'host;id', '-o', 'user@host', '"far"', "far'", 'a' * 254,
             '[2001:db8::1', '[not-an-address]', '203.0.113.10:22', 'http://far.example.test', '.far', 'far$(id)']
GOOD_PORTS = ['1', '8890', '65535', 8890]
BAD_PORTS = ['0', '65536', '123456', 'abc', '80 80', '-1', '8890;id', '８８９０', '8890.0']


class FakeProc:
    def __init__(self, cmd):
        self.cmd = cmd
        self.stdout = self.stderr = None

    def poll(self):
        return None

    def terminate(self):
        pass

    def wait(self, timeout=None):
        return 0

    def kill(self):
        pass


def route_functions(tree):
    """{function name: (names of its plain decorators, in order; index of its last @app.route)}."""
    found = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        names, last_route = [], None
        for i, dec in enumerate(node.decorator_list):
            if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute) and dec.func.attr == 'route':
                last_route = i
                names.append('@route')
            elif isinstance(dec, ast.Name):
                names.append(dec.id)
            else:
                names.append(ast.dump(dec)[:40])
        if last_route is not None:
            found.setdefault(node.name, []).append((names, last_route))
    return found


class EveryRouteHasOneLevel(unittest.TestCase):
    """Reads the console source: the guard that keeps a new route from getting a weaker check."""

    @classmethod
    def setUpClass(cls):
        with open(test_download_pins.EDITOR, encoding='utf-8') as f:
            cls.tree = ast.parse(f.read())
        cls.routes = route_functions(cls.tree)

    def level(self, names):
        if ADMIN_CHECKS & set(names):
            return 'admin'
        return 'viewer' if 'login_required' in names else 'public'

    def test_the_public_and_viewer_lists_are_exact(self):
        levels = {'public': set(), 'viewer': set(), 'admin': set()}
        for name, defs in self.routes.items():
            self.assertEqual(len(defs), 1, name + ': one route function for one name')
            levels[self.level(defs[0][0])].add(name)
        self.assertEqual(levels['public'], PUBLIC,
                         'a route with no sign-in check must be in PUBLIC here, or get a check')
        self.assertEqual(levels['viewer'], VIEWER,
                         'a route a viewer can reach must be in VIEWER here, or get an admin check')
        self.assertGreater(len(levels['admin']), 80)

    def test_the_check_is_below_every_route_line(self):
        # A check above @app.route is not part of the function Flask calls.
        for name, defs in self.routes.items():
            names, last_route = defs[0]
            for i, dec in enumerate(names):
                if dec in ADMIN_CHECKS or dec == 'login_required':
                    self.assertGreater(i, last_route, name + ': the access check must be below @app.route')

    def test_no_route_is_added_another_way(self):
        called = set()
        for node in ast.walk(self.tree):
            if not isinstance(node, ast.Call):
                continue
            inner = node.func
            if isinstance(inner, ast.Call) and isinstance(inner.func, ast.Attribute) and inner.func.attr == 'route':
                called |= {a.id if isinstance(a, ast.Name) else ast.dump(a)[:40] for a in node.args}
            if isinstance(inner, ast.Attribute) and inner.attr in ('add_url_rule', 'register_blueprint'):
                called.add(inner.attr)
        self.assertEqual(called, CALL_FORM_ROUTES)


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.mod = test_download_pins.load_editor(self._tmp.name)
        self.mod.app.config['TESTING'] = True
        with open(self.mod.CONFIG_FILE, 'w') as f:
            f.write(CONFIG)
        with open(self.mod.REMOTE_PUSH_PROFILES_FILE, 'w') as f:
            json.dump({'far one': PROFILE}, f, indent=2)
        os.makedirs(self.mod.TEST_VIDEO_DIR, exist_ok=True)
        self.clip = os.path.join(self.mod.TEST_VIDEO_DIR, 'clip.ts')
        with open(self.clip, 'wb') as f:
            f.write(b'not a real video, ffmpeg never runs')
        with open(os.path.join(self.mod.TEST_VIDEO_DIR, 'notes.txt'), 'wb') as f:
            f.write(b'not a video')
        # The remote push keeps a log and a progress file in /tmp: move them into the sandbox.
        self.mod.REMOTE_PUSH_LOG_FILE = os.path.join(self._tmp.name, 'remote_push.log')
        self.mod.REMOTE_PUSH_PROGRESS_FILE = os.path.join(self._tmp.name, 'remote_push.progress')
        self.patch(mock.patch.object(self.mod, 'mtx_restart_checked', return_value=None))
        # Every command is recorded and answered with success; no test here runs a real one.
        self.shell = []
        self.started = []
        done = subprocess.CompletedProcess([], 0, stdout='', stderr='')

        def fake(*args, **kwargs):
            self.shell.append(args)
            return done

        def fake_popen(cmd, *a, **kw):
            self.started.append(cmd)
            return FakeProc(cmd)

        for name in ('run', 'check_output', 'check_call', 'call'):
            self.patch(mock.patch('subprocess.' + name, side_effect=fake))
        self.patch(mock.patch.object(subprocess, 'Popen', fake_popen))
        self.patch(mock.patch('os.system', side_effect=lambda *a: self.shell.append(a) or 0))

        def no_network(*a, **kw):
            raise OSError('no network in this test')

        self.patch(mock.patch('requests.sessions.Session.request', side_effect=no_network))
        self.patch(mock.patch.object(urllib.request, 'urlopen', no_network))
        self.patch(mock.patch('time.sleep', lambda s: None))
        self.preflight = []

        def fake_preflight(host, port, protocol, timeout=6):
            self.preflight.append((host, port))
            return True, None

        self.mod._preflight_remote_target = fake_preflight
        self.mod._probe_media_tracks = lambda path: {'video_codec': 'h264', 'audio': False, 'klv': False}

    def patch(self, p):
        p.start()
        self.addCleanup(p.stop)

    def client(self, role):
        c = self.mod.app.test_client()
        if role:
            with c.session_transaction() as s:
                s['logged_in'] = True
                s['username'] = role + '-user'
                if role != 'no-role':
                    s['role'] = role
        return c

    def state(self):
        with open(self.mod.CONFIG_FILE) as f:
            config = f.read()
        with open(self.mod.REMOTE_PUSH_PROFILES_FILE) as f:
            profiles = f.read()
        return config, profiles, sorted(os.listdir(self.mod.TEST_VIDEO_DIR))

    def admin_rules(self):
        """(url, method) of every route that is not public and not a viewer route."""
        out = []
        for rule in self.mod.app.url_map.iter_rules():
            if rule.endpoint in PUBLIC_ENDPOINTS or rule.endpoint in VIEWER:
                continue
            url = re.sub(r'<(?:(\w+):)?\w+>', lambda m: '1' if m.group(1) in ('int', 'float') else 'sample.ts',
                         rule.rule)
            for method in sorted(rule.methods - {'HEAD', 'OPTIONS'}):
                out.append((url, method))
        return out

    def assert_refused(self, r, where):
        try:
            if r.status_code == 302:
                self.assertIn('/?message=Access denied', unquote(r.headers.get('Location', '')), where)
                return
            self.assertEqual(r.status_code, 403, where)
            body = r.get_json(silent=True)
            self.assertIsInstance(body, dict, where)
            self.assertIs(body.get('success'), False, where)
            self.assertTrue(body.get('error'), where)
        finally:
            r.close()


class ViewerIsRefusedOnEveryAdminRoute(Base):
    def sweep(self, role):
        rules = self.admin_rules()
        self.assertGreater(len(rules), 90)
        before = self.state()
        c = self.client(role)
        for url, method in rules:
            with self.subTest(role=role, method=method, url=url):
                r = c.open(url, method=method, json={}) if method != 'GET' else c.get(url)
                self.assert_refused(r, f'{method} {url}')
        self.assertEqual(self.state(), before, 'a refused request changed a file')
        self.assertEqual(self.shell, [], 'a refused request ran a command')
        self.assertEqual(self.started, [], 'a refused request started a process')
        self.assertEqual(self.preflight, [], 'a refused request made the console connect to a target')

    def test_a_viewer_gets_a_refusal_and_nothing_runs(self):
        self.sweep('viewer')

    def test_a_session_with_no_role_gets_a_refusal_too(self):
        self.sweep('no-role')

    def test_a_viewer_start_request_with_a_full_body_starts_nothing(self):
        # The bodies an admin click sends, from a viewer.
        c = self.client('viewer')
        before = self.state()
        push = {'filename': 'clip.ts', 'protocol': 'srt', 'host': 'far.example.test', 'port': '8890',
                'conn_timeout': 5}
        for url, body in (('/api/test/remote/start', push), ('/api/test/stream/start/clip.ts', None),
                          ('/api/test/remote/profiles/save', dict(PROFILE, name='mine')),
                          ('/api/test/remote/profiles/delete', {'name': 'far one'}),
                          ('/api/test/delete/clip.ts', None)):
            with self.subTest(url=url):
                self.assert_refused(c.post(url, json=body) if body is not None else c.post(url), url)
        self.assertEqual(self.state(), before)
        self.assertEqual((self.started, self.preflight, self.shell), ([], [], []))

    def test_signed_out_gets_the_sign_in_answer_on_every_route_that_is_not_public(self):
        c = self.client(None)
        for rule in self.mod.app.url_map.iter_rules():
            if rule.endpoint in PUBLIC_ENDPOINTS:
                continue
            url = re.sub(r'<(?:(\w+):)?\w+>', 'sample.ts', rule.rule)
            for method in sorted(rule.methods - {'HEAD', 'OPTIONS'}):
                with self.subTest(method=method, url=url):
                    r = c.open(url, method=method, json={}) if method != 'GET' else c.get(url)
                    try:
                        if url.startswith('/api/'):
                            self.assertEqual(r.status_code, 401)
                            self.assertIs(r.get_json()['success'], False)
                        else:
                            self.assertEqual(r.status_code, 302)
                            self.assertTrue(r.headers['Location'].endswith('/login'), r.headers['Location'])
                    finally:
                        r.close()
        self.assertEqual((self.started, self.preflight, self.shell), ([], [], []))


class ViewerReadsNoSecret(Base):
    def test_an_admin_reads_each_value_and_a_viewer_reads_none(self):
        admin, viewer = self.client('admin'), self.client('viewer')
        for url, marker in READ_ROUTES:
            with self.subTest(url=url):
                r = admin.get(url)
                self.assertEqual(r.status_code, 200)
                self.assertIn(marker, r.get_data(as_text=True), 'the admin answer changed')
                r = viewer.get(url)
                text = r.get_data(as_text=True)
                for m in MARKERS:
                    self.assertNotIn(m, text, url)
                self.assertEqual(r.status_code, 403)

    def test_the_viewer_page_and_the_viewer_routes_hold_no_secret(self):
        viewer = self.client('viewer')
        for url in ('/', '/api/status', '/api/streams', '/api/playback-mode', '/api/share-links',
                    '/api/hlsviewer-credential'):
            with self.subTest(url=url):
                text = viewer.get(url).get_data(as_text=True)
                for m in MARKERS:
                    self.assertNotIn(m, text, url)

    def test_the_viewer_page_does_not_call_the_admin_status_routes(self):
        # The five calls the page makes when it opens (each with its own delay).
        calls = ('setTimeout(loadPublicAccessStatus, 100)', 'setTimeout(loadTestStreamViewerStatus, 300)',
                 'setTimeout(loadSRTPassphraseStatus, 500)', 'setTimeout(loadProtocolStatuses, 700)',
                 'setTimeout(loadMediaMTXUsers, 900)')
        viewer_page = self.client('viewer').get('/').get_data(as_text=True)
        admin_page = self.client('admin').get('/').get_data(as_text=True)
        for call in calls:
            self.assertNotIn(call, viewer_page, call)
            self.assertIn(call, admin_page, call)


class ViewerKeepsTheViewerRoutes(Base):
    def test_each_viewer_route_still_answers_a_viewer(self):
        c = self.client('viewer')
        for method, url, kw in (
                ('get', '/', {}),
                ('get', '/api/status', {}),
                ('get', '/api/streams', {}),
                ('get', '/api/playback-mode', {}),
                ('get', '/api/hlsviewer-credential', {}),
                ('post', '/api/share-links/generate', {'json': {'stream': 'cam1', 'ttl': 3600}}),
                ('post', '/change_password', {'data': {'current_password': 'a', 'new_password': 'b',
                                                       'confirm_password': 'b'}})):
            with self.subTest(url=url):
                r = getattr(c, method)(url, **kw)
                self.assertNotIn(r.status_code, (401, 403), r.get_data(as_text=True)[:200])
                location = unquote(r.headers.get('Location', ''))
                self.assertNotIn('Access denied', location)
                self.assertFalse(location.endswith('/login'), location)

    def test_the_viewer_page_opens(self):
        r = self.client('viewer').get('/')
        self.assertEqual(r.status_code, 200)
        self.assertIn('Active Streams', r.get_data(as_text=True))


class AdminWorksAsBefore(Base):
    def setUp(self):
        super().setUp()
        self.admin = self.client('admin')

    def test_config_text(self):
        r = self.admin.get('/get_yaml')
        self.assertEqual((r.status_code, r.get_data(as_text=True)), (200, CONFIG))
        r = self.admin.get('/api/yaml/content')
        self.assertEqual((r.status_code, r.get_data(as_text=True)), (200, CONFIG))

    def test_validate_config_text(self):
        r = self.admin.post('/validate_yaml', data={'yaml_content': CONFIG})
        self.assertEqual(r.status_code, 302)
        self.assertIn('YAML syntax is valid', unquote(r.headers['Location']))

    def test_stream_users_with_their_passwords(self):
        users = self.admin.get('/api/mediamtx/users').get_json()['users']
        self.assertIn(STREAM_PW, json.dumps(users))
        self.assertIn('cam1user', json.dumps(users))

    def test_srt_passphrase_status(self):
        body = self.admin.get('/api/srt-passphrase/status').get_json()
        self.assertEqual((body['publishPassphrase'], body['readPassphrase']), (SRT_PUBLISH, SRT_READ))

    def test_remote_push_profile_save_list_delete(self):
        r = self.admin.post('/api/test/remote/profiles/save', json=dict(PROFILE, name='second'))
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertIs(r.get_json()['success'], True)
        profiles = self.admin.get('/api/test/remote/profiles').get_json()['profiles']
        self.assertEqual(profiles, {'far one': PROFILE, 'second': PROFILE})
        r = self.admin.post('/api/test/remote/profiles/delete', json={'name': 'second'})
        self.assertEqual(r.get_json(), {'success': True, 'profiles': {'far one': PROFILE}})
        r = self.admin.post('/api/test/remote/profiles/delete', json={'name': 'second'})
        self.assertEqual(r.status_code, 404)

    def test_test_stream_start_status_stop(self):
        self.assertEqual(self.admin.get('/api/test/stream/status').get_json(),
                         {'streaming': False, 'filename': None})
        r = self.admin.post('/api/test/stream/start/clip.ts')
        self.assertEqual((r.status_code, r.get_json()), (200, {'success': True, 'filename': 'clip.ts'}))
        self.assertEqual(len(self.started), 1)
        self.assertEqual(self.started[0][0], 'ffmpeg')
        self.assertIn(self.clip, self.started[0])
        self.assertEqual(self.admin.get('/api/test/stream/status').get_json(),
                         {'streaming': True, 'filename': 'clip.ts'})
        self.assertEqual(self.admin.post('/api/test/stream/stop').get_json(), {'success': True})
        self.assertEqual(self.admin.post('/api/test/stream/stop').status_code, 400)

    def test_test_file_list(self):
        r = self.admin.get('/api/test/files')
        self.assertEqual(r.status_code, 200)
        self.assertIn('clip.ts', r.get_data(as_text=True))

    def test_remote_push_start_status_stop(self):
        body = {'filename': 'clip.ts', 'protocol': 'srt', 'host': 'far.example.test', 'port': '8890',
                'streamid': 'publish:cam1', 'passphrase': 'a-long-passphrase', 'conn_timeout': 5}
        r = self.admin.post('/api/test/remote/start', json=body)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertIs(r.get_json()['success'], True)
        self.assertEqual(self.preflight, [('far.example.test', '8890')])
        self.assertEqual(len(self.started), 1)
        self.assertTrue(self.started[0][-1].startswith('srt://far.example.test:8890?'), self.started[0][-1])
        status = self.admin.get('/api/test/remote/status').get_json()
        self.assertIs(status['pushing'], True)
        self.assertEqual(self.admin.post('/api/test/remote/stop').get_json(), {'success': True})
        self.assertEqual(self.admin.post('/api/test/remote/stop').status_code, 400)
        self.assertIs(self.admin.get('/api/test/remote/status').get_json()['pushing'], False)


class RemotePushTargetIsChecked(Base):
    """One test for each state of the two checked values: missing, empty, set (good and bad)."""

    def setUp(self):
        super().setUp()
        self.admin = self.client('admin')

    def start(self, **target):
        body = {'filename': 'clip.ts', 'protocol': 'srt', 'conn_timeout': 5}
        body.update(target)
        return self.admin.post('/api/test/remote/start', json=body)

    def assert_refusal(self, r, error):
        self.assertEqual(r.status_code, 400, r.get_data(as_text=True))
        self.assertEqual(r.get_json(), {'success': False, 'error': error})
        self.assertEqual((self.started, self.preflight), ([], []), 'a refused target was used')

    def test_start_with_no_host_or_an_empty_host(self):
        self.assert_refusal(self.start(port='8890'), 'Host/IP is required')
        for empty in ('', '   ', None):
            with self.subTest(host=empty):
                self.assert_refusal(self.start(host=empty, port='8890'), 'Host/IP is required')

    def test_start_with_no_port_or_an_empty_port(self):
        self.assert_refusal(self.start(host='far.example.test'), self.mod.REMOTE_PUSH_PORT_ERROR)
        for empty in ('', '   ', None):
            with self.subTest(port=empty):
                self.assert_refusal(self.start(host='far.example.test', port=empty),
                                    self.mod.REMOTE_PUSH_PORT_ERROR)

    def test_start_with_a_bad_host(self):
        for host in BAD_HOSTS:
            with self.subTest(host=host):
                self.assert_refusal(self.start(host=host, port='8890'), self.mod.REMOTE_PUSH_HOST_ERROR)

    def test_start_with_a_bad_port(self):
        for port in BAD_PORTS:
            with self.subTest(port=port):
                self.assert_refusal(self.start(host='far.example.test', port=port),
                                    self.mod.REMOTE_PUSH_PORT_ERROR)

    def test_start_with_a_good_host_and_port(self):
        for host in GOOD_HOSTS:
            for port in GOOD_PORTS:
                with self.subTest(host=host, port=port):
                    del self.started[:], self.preflight[:]
                    r = self.start(host=host, port=port)
                    self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
                    self.assertEqual(self.preflight, [(host, str(port))])
                    self.assertTrue(self.started[0][-1].startswith(f'srt://{host}:{port}'), self.started[0][-1])

    def test_the_same_rules_for_both_protocols(self):
        for protocol in ('rtsp', 'srt'):
            with self.subTest(protocol=protocol):
                self.assert_refusal(self.start(protocol=protocol, host='far.example.test/x', port='554'),
                                    self.mod.REMOTE_PUSH_HOST_ERROR)

    def save(self, **target):
        body = {'name': 'mine', 'protocol': 'srt'}
        body.update(target)
        return self.admin.post('/api/test/remote/profiles/save', json=body)

    def saved(self):
        with open(self.mod.REMOTE_PUSH_PROFILES_FILE) as f:
            return json.load(f).get('mine')

    def test_a_profile_with_no_host_and_port_or_empty_ones_still_saves(self):
        for target in ({}, {'host': '', 'port': ''}, {'host': None, 'port': None}):
            with self.subTest(target=target):
                r = self.save(**target)
                self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
                self.assertEqual((self.saved()['host'], self.saved()['port']), ('', ''))

    def test_a_profile_with_a_good_host_and_port_saves(self):
        for host in GOOD_HOSTS:
            for port in GOOD_PORTS:
                with self.subTest(host=host, port=port):
                    self.assertEqual(self.save(host=host, port=port).status_code, 200)
                    self.assertEqual((self.saved()['host'], self.saved()['port']), (host, str(port)))

    def test_a_profile_with_a_bad_host_or_port_is_not_saved(self):
        for target, error in ([({'host': h, 'port': '8890'}, 'REMOTE_PUSH_HOST_ERROR') for h in BAD_HOSTS]
                              + [({'host': 'far.example.test', 'port': p}, 'REMOTE_PUSH_PORT_ERROR')
                                 for p in BAD_PORTS]):
            with self.subTest(target=target):
                r = self.save(**target)
                self.assertEqual(r.status_code, 400, r.get_data(as_text=True))
                self.assertEqual(r.get_json(), {'success': False, 'error': getattr(self.mod, error)})
                self.assertIsNone(self.saved())

    def test_the_helpers(self):
        for host in GOOD_HOSTS:
            self.assertTrue(self.mod.remote_push_host_ok(host), host)
        for host in BAD_HOSTS + ['', None, 5, 'far\n', 'fär.example.test']:
            self.assertFalse(self.mod.remote_push_host_ok(host), host)
        for port in ('1', '8890', '65535'):
            self.assertTrue(self.mod.remote_push_port_ok(port), port)
        for port in BAD_PORTS + ['', None, 8890, '8890\n']:
            self.assertFalse(self.mod.remote_push_port_ok(port), port)


class TestStreamPlaysOnlyAListedFile(Base):
    def test_a_file_that_is_not_in_the_list_does_not_play(self):
        admin = self.client('admin')
        for name in ('missing.ts', 'notes.txt', '..', '.hidden.ts'):
            with self.subTest(name=name):
                r = admin.post('/api/test/stream/start/' + name)
                self.assertEqual(r.status_code, 404)
        self.assertEqual(self.started, [])


if __name__ == '__main__':
    unittest.main()
