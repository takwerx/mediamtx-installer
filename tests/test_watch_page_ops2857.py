"""The watch page: who it plays for, and where its video comes from (ops #2857).

Run: python3 -I -m unittest discover -s tests -p 'test_watch_page_ops2857.py' -v
     (needs flask, ruamel.yaml, psutil, requests)

The rules this file holds the console to:

  - /watch/<stream> plays for a visitor with no sign-in only when the stream's link sharing is
    "Static link" (share mode `public`). A signed-in user watches every stream.
  - Every other name gets one and the same "not found" answer: a stream that is not public, a
    name that does not exist and a name with a bad shape cannot be told apart.
  - The page gets its video from the console itself (/watch-hls/<stream>/<file>). The console
    reads MediaMTX on the box. The page holds no MediaMTX login.
  - /watch-hls/ follows the same rule as the page, for one file directly inside the stream's
    own HLS folder.
  - With the sign-in overlay present, the console adds neither route (the overlay has its own).
"""
import ast
import json
import os
import sys
import tempfile
import unittest
import urllib.request
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_download_pins  # noqa: E402

if os.environ.get('MTX_EDITOR_UNDER_TEST'):
    test_download_pins.EDITOR = os.environ['MTX_EDITOR_UNDER_TEST']

VIEWER_PW = 'Marker-Viewer-Pw-2857'
VIEWER_USER_BLOCK = f"""- user: hlsviewer
  pass: {VIEWER_PW}
  ips: []
  permissions:
  - action: read
"""
CONFIG = """logLevel: info
api: yes
apiAddress: 127.0.0.1:9997
hlsAddress: :8888
authInternalUsers:
- user: any
  pass: ''
  ips: ['127.0.0.1', '::1']
  permissions:
  - action: read
  - action: publish
  - action: api
%spaths:
  all_others:
"""
SHARE_MODE = {
    'open1': 'public',
    'closed1': 'private',
    'live': 'public',
    'live/open2': 'public',
    'live/closed2': 'private',
}
PLAYLIST = b'#EXTM3U\n#EXT-X-VERSION:9\n'
# One file of each kind MediaMTX serves from a stream's HLS folder.
HLS_FILES = ['index.m3u8', 'video1_stream.m3u8', 'seg12.ts', 'init.mp4', 'part7.mp4', 'seg12.mp']


class Base(unittest.TestCase):
    overlay = False
    viewer_user = True

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        if self.overlay:
            folder = os.path.join(self._tmp.name, 'opt', 'mediamtx-webeditor')
            os.makedirs(folder, exist_ok=True)
            with open(os.path.join(folder, 'mediamtx_ldap_overlay.py'), 'w') as f:
                f.write('# stand-in: only its presence matters here\n')
        self.mod = test_download_pins.load_editor(self._tmp.name)
        self.mod.app.config['TESTING'] = True
        with open(self.mod.CONFIG_FILE, 'w') as f:
            f.write(CONFIG % (VIEWER_USER_BLOCK if self.viewer_user else ''))
        with open(self.mod.SHARE_MODE_FILE, 'w') as f:
            json.dump(SHARE_MODE, f)

        def no_network(*a, **kw):
            raise OSError('no network in this test')

        for p in (mock.patch('requests.sessions.Session.request', side_effect=no_network),
                  mock.patch.object(urllib.request, 'urlopen', no_network)):
            p.start()
            self.addCleanup(p.stop)
        # The console's own reader of MediaMTX: recorded, never run.
        self.fetched = []
        self.fetch_error = None

        def fake_fetch(subpath, query_string=None):
            self.fetched.append((subpath, query_string))
            if self.fetch_error:
                raise self.fetch_error
            return PLAYLIST, 'application/vnd.apple.mpegurl'

        self.mod.hls_fetch_for_share = fake_fetch

    def client(self, role=None):
        c = self.mod.app.test_client()
        if role:
            with c.session_transaction() as s:
                s['logged_in'] = True
                s['username'] = role + '-user'
                s['role'] = role
        return c

    def endpoints(self):
        return {rule.endpoint for rule in self.mod.app.url_map.iter_rules()}


class TheWatchPage(Base):
    REFUSED = ['closed1', 'nosuch', 'live/closed2', 'live/nosuch', 'open1/deeper', 'open10', 'open',
               'bad%20name', "bad'name", 'bad%22name', 'a/./b']

    def test_a_visitor_plays_a_public_stream(self):
        for name in ('open1', 'live', 'live/open2'):
            r = self.client().get('/watch/' + name)
            self.assertEqual(r.status_code, 200, name)
            body = r.get_data(as_text=True)
            self.assertIn('/watch-hls/%s/index.m3u8' % name, body, name)
            self.assertIn('<video', body)

    def test_every_other_name_gets_one_and_the_same_answer(self):
        answers = set()
        for name in self.REFUSED:
            r = self.client().get('/watch/' + name)
            self.assertEqual(r.status_code, 404, name)
            answers.add((r.get_data(), r.content_type))
        self.assertEqual(len(answers), 1, 'private, unknown and bad names must not differ')

    def test_a_signed_in_user_watches_every_stream(self):
        for role in ('viewer', 'admin'):
            for name in ('open1', 'closed1', 'live/closed2'):
                r = self.client(role).get('/watch/' + name)
                self.assertEqual(r.status_code, 200, (role, name))
                self.assertIn('/watch-hls/%s/index.m3u8' % name, r.get_data(as_text=True))

    def test_a_signed_in_user_gets_not_found_for_a_bad_name(self):
        r = self.client('admin').get('/watch/bad%20name')
        self.assertEqual(r.status_code, 404)

    def test_the_page_holds_no_mediamtx_login_and_no_direct_address(self):
        for role in (None, 'viewer', 'admin'):
            for name in ['open1', 'closed1', 'live/open2', 'nosuch']:
                body = self.client(role).get('/watch/' + name).get_data(as_text=True)
                where = (role, name)
                self.assertNotIn(VIEWER_PW, body, where)
                self.assertNotIn('hlsviewer', body, where)
                self.assertNotIn('Authorization', body, where)
                self.assertNotIn(':8888', body, where)

    def test_the_page_reads_nothing_from_mediamtx(self):
        # Whether a stream is public comes from the share-mode file alone, so the answer
        # cannot depend on whether the stream is live.
        for name in ('open1', 'closed1', 'nosuch'):
            self.client().get('/watch/' + name)
        self.assertEqual(self.fetched, [])

    def test_text_from_the_theme_is_escaped(self):
        theme = dict(self.mod.load_theme())
        theme['headerTitle'] = 'A<b>"T'
        theme['subtitle'] = 'S"><i>'
        self.mod.load_theme = lambda: theme
        body = self.client().get('/watch/open1').get_data(as_text=True)
        self.assertNotIn('A<b>', body)
        self.assertNotIn('S"><i>', body)
        self.assertIn('A&lt;b&gt;', body)


class TheWatchPageWithNoViewerUser(Base):
    """A box whose mediamtx.yml has no read-only viewer user (older Rocky installs)."""
    viewer_user = False

    def test_the_page_and_its_video_still_answer(self):
        self.assertIsNone(self.mod.get_hlsviewer_credential())
        self.assertEqual(self.client().get('/watch/open1').status_code, 200)
        self.assertEqual(self.client().get('/watch/closed1').status_code, 404)
        r = self.client().get('/watch-hls/open1/index.m3u8')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_data(), PLAYLIST)


class TheWatchVideoPath(Base):
    def test_a_visitor_gets_each_hls_file_of_a_public_stream(self):
        for stream in ('open1', 'live', 'live/open2'):
            for name in HLS_FILES:
                self.fetched.clear()
                r = self.client().get('/watch-hls/%s/%s' % (stream, name))
                self.assertEqual(r.status_code, 200, (stream, name))
                self.assertEqual(r.get_data(), PLAYLIST)
                self.assertEqual(r.headers.get('Cache-Control'), 'no-cache')
                self.assertEqual([f[0] for f in self.fetched], ['%s/%s' % (stream, name)])

    def test_the_query_goes_on_to_mediamtx(self):
        # MediaMTX 1.18 and later put ?session=<id> on the playlist addresses.
        self.client().get('/watch-hls/open1/video1_stream.m3u8?session=abc-123')
        self.assertEqual(self.fetched, [('open1/video1_stream.m3u8', b'session=abc-123')])

    def test_a_visitor_gets_not_found_for_every_other_path_and_nothing_is_read(self):
        paths = [
            'closed1/index.m3u8', 'nosuch/index.m3u8', 'live/closed2/index.m3u8', 'live/nosuch/index.m3u8',
            'open10/index.m3u8', 'open/index.m3u8',
            # a public stream must not open a stream under it, or anything that is not an HLS file
            'live/closed2', 'live/closed2/', 'open1/closed1/index.m3u8', 'open1', 'open1/', 'open1/index',
            'open1/notes.txt', 'open1/index.m3u8x', 'open1/.m3u8/x', 'open1/..', 'open1/.ts',
            'open1/%2e%2e/closed1/index.m3u8', 'open1/..%2fclosed1%2findex.m3u8', 'open1/a%20b.ts',
            'index.m3u8', 'bad%20name/index.m3u8',
        ]
        answers = set()
        for path in paths:
            r = self.client().get('/watch-hls/' + path)
            self.assertEqual(r.status_code, 404, path)
            answers.add(r.get_data())
            self.assertNotIn(VIEWER_PW.encode(), r.get_data(), path)
        self.assertEqual(len(answers), 1, 'refusals must not differ')
        self.assertEqual(self.fetched, [])

    def test_the_refusal_is_the_same_on_the_page_and_on_the_video_path(self):
        page = self.client().get('/watch/closed1')
        video = self.client().get('/watch-hls/closed1/index.m3u8')
        self.assertEqual((page.status_code, page.get_data()), (video.status_code, video.get_data()))

    def test_a_signed_in_user_gets_the_files_of_every_stream(self):
        for role in ('viewer', 'admin'):
            for stream in ('open1', 'closed1', 'live/closed2', 'not-in-the-share-file'):
                r = self.client(role).get('/watch-hls/%s/index.m3u8' % stream)
                self.assertEqual(r.status_code, 200, (role, stream))

    def test_a_signed_in_user_is_held_to_one_hls_file_too(self):
        for path in ('closed1', 'closed1/', 'closed1/notes.txt', 'closed1/..', 'bad%20name/index.m3u8'):
            self.assertEqual(self.client('admin').get('/watch-hls/' + path).status_code, 404, path)
        self.assertEqual(self.fetched, [])

    def test_a_stream_that_is_not_live_answers_502_with_no_detail(self):
        self.fetch_error = OSError('HTTP Error 404: Not Found for http://127.0.0.1:8888/open1/index.m3u8 ' + VIEWER_PW)
        r = self.client().get('/watch-hls/open1/index.m3u8')
        self.assertEqual(r.status_code, 502)
        body = r.get_data(as_text=True)
        self.assertNotIn(VIEWER_PW, body)
        self.assertNotIn('127.0.0.1', body)


class WithTheSignInOverlay(Base):
    """The overlay brings its own watch page and video path; the console must add neither."""
    overlay = True

    def test_the_console_adds_neither_route(self):
        self.assertTrue(self.mod.LDAP_OVERLAY_ACTIVE)
        self.assertNotIn('watch_stream', self.endpoints())
        self.assertNotIn('watch_hls', self.endpoints())


class WithoutTheSignInOverlay(Base):
    def test_the_console_adds_both_routes(self):
        self.assertFalse(self.mod.LDAP_OVERLAY_ACTIVE)
        self.assertIn('watch_stream', self.endpoints())
        self.assertIn('watch_hls', self.endpoints())


class TheSourceKeepsTheRule(unittest.TestCase):
    """Reads the console source, so a later edit cannot quietly undo the rule."""

    @classmethod
    def setUpClass(cls):
        with open(test_download_pins.EDITOR, encoding='utf-8') as f:
            cls.src = f.read()
        cls.funcs = {n.name: ast.get_source_segment(cls.src, n) for n in ast.walk(ast.parse(cls.src))
                     if isinstance(n, ast.FunctionDef)}

    def test_both_route_functions_ask_the_one_rule(self):
        # assertTrue, not assertIn: a failure must not print the whole page template.
        for name in ('_watch_stream_impl', '_watch_hls_impl'):
            self.assertTrue('watch_allowed(' in self.funcs.get(name, ''), name + ' must ask watch_allowed()')
        rule = self.funcs.get('watch_allowed', '')
        for part in ('is_valid_stream_name(', 'load_share_mode()', "'public'"):
            self.assertTrue(part in rule, 'watch_allowed must use ' + part)

    def test_the_watch_code_never_reads_a_mediamtx_login(self):
        for name in ('_watch_stream_impl', '_watch_hls_impl', 'watch_allowed', 'watch_hls_split'):
            self.assertTrue(name in self.funcs, name + ' is missing')
            body = self.funcs[name]
            for word in ('get_hlsviewer_credential', 'Authorization', 'btoa(', 'password', 'authInternalUsers'):
                self.assertFalse(word in body, '%s must not use %s' % (name, word))

    def test_both_routes_are_added_only_without_the_overlay(self):
        tree = ast.parse(self.src)
        guarded = set()
        for node in ast.walk(tree):
            if not (isinstance(node, ast.If) and ast.unparse(node.test) == 'not LDAP_OVERLAY_ACTIVE'):
                continue
            for call in ast.walk(node):
                if (isinstance(call, ast.Call) and isinstance(call.func, ast.Call)
                        and isinstance(call.func.func, ast.Attribute) and call.func.func.attr == 'route'):
                    guarded |= {a.id for a in call.args if isinstance(a, ast.Name)}
        self.assertEqual(guarded, {'_watch_stream_impl', '_watch_hls_impl'})


if __name__ == '__main__':
    unittest.main()
