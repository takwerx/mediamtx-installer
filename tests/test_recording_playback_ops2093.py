"""Recording playback: the player page and the playback files take only what the editor itself makes (ops #2093).

The Watch button opens /api/recordings/play/<name>. That page loads
/api/recordings/hls/<session>/<name>/index.m3u8, and ffmpeg writes the playlist and the segments
(index0.ts, index1.ts, ...) into one folder per session in the temp folder.

What these tests hold:
  * the player page exists only for a recording that is on disk, and writes its name escaped;
  * a playback request is answered only for a session id the editor made (uuid4 text) and a plain
    playlist or segment name that is really inside that session's own folder;
  * a real recording still plays for an admin (the Recordings tab is an admin tab, ops #2819), with
    spaces, dots and brackets in the name and from a subfolder, and a second playback works;
  * the SRT passphrase toggle and the upgrade test stream write no passphrase value to the log.

Run: python3 -m pytest tests/test_recording_playback_ops2093.py -q   (needs flask, ruamel.yaml, psutil, requests)
Run against another editor file:
     MTX_EDITOR_UNDER_TEST=/path/to/mediamtx_config_editor.py python3 -m pytest tests/test_recording_playback_ops2093.py -q

The console file is loaded with its /opt and /usr/local paths moved into a temp sandbox, like the
other tests. No real ffmpeg runs: a stand-in writes the playlist and four segments.
"""
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import uuid
from unittest import mock
from urllib.parse import quote

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_download_pins  # noqa: E402

if os.environ.get('MTX_EDITOR_UNDER_TEST'):
    test_download_pins.EDITOR = os.environ['MTX_EDITOR_UNDER_TEST']

PUBLISH_PASS = 'Publ1sh-Pass-ops2093'
READ_PASS = 'Re4d-Pass-ops2093'
CONFIG = f"""logLevel: info
rtsp: yes
hls: yes
rtmp: yes
srt: yes
webrtc: no
pathDefaults:
  record: no
  srtPublishPassphrase: {PUBLISH_PASS}
  srtReadPassphrase: {READ_PASS}
paths:
  all_others:
"""

OUTSIDE_TEXT = 'outside-file-ops2093'
PLAYLIST = '#EXTM3U\n#EXT-X-VERSION:3\n#EXTINF:2.0,\nindex0.ts\n#EXTINF:2.0,\nindex1.ts\n#EXT-X-ENDLIST\n'
SEGMENTS = ('index0.ts', 'index1.ts', 'index2.ts', 'index3.ts')
# name on disk -> folder under the recordings folder
RECORDINGS = {
    'clip1.ts': '',
    'cam one [Alpha] (north) 2026.12.11.mp4': '',
    'alpha_2026-12-11_08-00-00-000000.ts': 'teams',
}
VIDEO_SRC = re.compile(r'var videoSrc = (.+);')


class InlineThread:
    """threading.Thread stand-in: start() runs the target at once, so the playlist is there when the
    route looks for it. (Other test files turn time.sleep into a no-op for the whole run, so a test
    here must not need the route's wait loop.)"""

    def __init__(self, target=None, args=(), kwargs=None, daemon=None, **_):
        self._target, self._args, self._kwargs = target, args, kwargs or {}

    def start(self):
        self._target(*self._args, **self._kwargs)

    def join(self, timeout=None):
        pass


def video_src(page_text):
    """The playlist URL the player page loads (a JS string in the page)."""
    literal = VIDEO_SRC.search(page_text).group(1)
    return literal[1:-1] if literal.startswith("'") else json.loads(literal)


class PlaybackCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.mod = test_download_pins.load_editor(self._tmp.name)
        self.mod.app.config['TESTING'] = True
        with open(self.mod.CONFIG_FILE, 'w') as f:
            f.write(CONFIG)
        for name, folder in RECORDINGS.items():
            self.add_recording(name, folder)
        # The editor's temp folder is a folder of this test, with one file next to the sessions.
        self.temp = os.path.join(self._tmp.name, 'tmp')
        os.makedirs(self.temp)
        self.outside = os.path.join(self._tmp.name, 'outside.txt')
        with open(self.outside, 'w') as f:
            f.write(OUTSIDE_TEXT)
        self.patch('tempfile.gettempdir', return_value=self.temp)
        self.patch_object(self.mod, 'mtx_restart_checked', return_value=None)
        # ffmpeg stand-in: writes the playlist and the segments where the real one would.
        self.ffmpeg = []

        def fake_run(cmd, *args, **kwargs):
            self.ffmpeg.append(list(cmd))
            if cmd and cmd[0] == 'ffmpeg' and str(cmd[-1]).endswith('index.m3u8'):
                folder = os.path.dirname(cmd[-1])
                for seg in SEGMENTS:
                    with open(os.path.join(folder, seg), 'wb') as f:
                        f.write(b'G' + seg.encode())
                with open(cmd[-1], 'w') as f:
                    f.write(PLAYLIST)
            return subprocess.CompletedProcess(cmd, 0, stdout=b'', stderr=b'')
        self.patch('subprocess.run', side_effect=fake_run)
        self.patch('threading.Thread', new=InlineThread)

    def patch(self, target, **kw):
        p = mock.patch(target, **kw)
        p.start()
        self.addCleanup(p.stop)

    def patch_object(self, obj, name, **kw):
        p = mock.patch.object(obj, name, **kw)
        p.start()
        self.addCleanup(p.stop)

    def add_recording(self, name, folder=''):
        d = os.path.join(self.mod.RECORDINGS_DIR, folder)
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, name)
        with open(path, 'wb') as f:
            f.write(b'video')
        return path

    def client(self, role):
        c = self.mod.app.test_client()
        if role:
            with c.session_transaction() as s:
                s['logged_in'] = True
                s['role'] = role
                s['username'] = role + '-user'
        return c

    def session_folder(self, session_id):
        return os.path.join(self.temp, 'mediamtx_hls_' + session_id)

    def started_session(self, client, name='clip1.ts'):
        """Play a recording the normal way; return (session id, playlist URL)."""
        page = client.get('/api/recordings/play/' + quote(name, safe=''))
        self.assertEqual(page.status_code, 200, page.get_data(as_text=True)[:200])
        src = video_src(page.get_data(as_text=True))
        r = client.get(src)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True)[:200])
        r.close()
        return src.split('/')[4], src

    def assert_refused(self, r):
        body = r.get_data(as_text=True)
        self.assertNotEqual(r.status_code, 200, body[:200])
        self.assertNotIn(OUTSIDE_TEXT, body)
        r.close()


class PlaybackFiles(PlaybackCase):
    def test_a_file_outside_the_session_folder_is_not_served(self):
        for role in ('admin',):
            c = self.client(role)
            session_id, _ = self.started_session(c)
            base = f'/api/recordings/hls/{session_id}/clip1.ts/'
            # outside.txt is two folders up from the session folder (temp folder, then its parent)
            for tail in ('../../outside.txt', '..%2f..%2foutside.txt', '..%2F..%2Foutside.txt',
                         '%2e%2e%2f%2e%2e%2foutside.txt', '../../tmp/../outside.txt', 'x/../../../outside.txt',
                         'index.m3u8/../../../outside.txt',
                         quote(self.outside, safe=''), '/' + quote(self.outside, safe='')):
                with self.subTest(role=role, tail=tail):
                    self.assert_refused(c.get(base + tail))

    def test_a_name_that_is_not_a_playlist_or_segment_is_404(self):
        c = self.client('admin')
        session_id, _ = self.started_session(c)
        folder = self.session_folder(session_id)
        os.makedirs(os.path.join(folder, 'sub'))
        for name in ('notes.txt', '.hidden.ts', 'index.m3u8.bak', os.path.join('sub', 'index0.ts')):
            with open(os.path.join(folder, name), 'w') as f:
                f.write(OUTSIDE_TEXT)
        for tail in ('notes.txt', '.hidden.ts', 'index.m3u8.bak', 'sub/index0.ts', 'index.m3u8%0a', '..', '.'):
            with self.subTest(tail=tail):
                r = c.get(f'/api/recordings/hls/{session_id}/clip1.ts/{tail}')
                self.assertEqual(r.status_code, 404, r.get_data(as_text=True)[:200])
                self.assert_refused(r)

    def test_a_link_in_the_session_folder_that_points_out_is_404(self):
        c = self.client('admin')
        session_id, _ = self.started_session(c)
        os.symlink(self.outside, os.path.join(self.session_folder(session_id), 'index9.ts'))
        r = c.get(f'/api/recordings/hls/{session_id}/clip1.ts/index9.ts')
        self.assertEqual(r.status_code, 404)
        self.assert_refused(r)

    def test_a_session_folder_that_is_a_link_is_404(self):
        elsewhere = os.path.join(self._tmp.name, 'elsewhere')
        os.makedirs(elsewhere)
        with open(os.path.join(elsewhere, 'index.m3u8'), 'w') as f:
            f.write(OUTSIDE_TEXT)
        # A session of the player page (playback is only for those, ops #2819), no playlist asked yet.
        c = self.client('admin')
        page = c.get('/api/recordings/play/clip1.ts')
        session_id = video_src(page.get_data(as_text=True)).split('/')[4]
        os.symlink(elsewhere, self.session_folder(session_id))
        r = c.get(f'/api/recordings/hls/{session_id}/clip1.ts/index.m3u8')
        self.assertEqual(r.status_code, 404)
        self.assert_refused(r)
        self.assertEqual(self.ffmpeg, [], 'ffmpeg was started for a folder that is a link')

    def test_a_made_up_session_id_is_404_and_starts_nothing(self):
        c = self.client('admin')
        for session_id in ('x', '1', 'abc.def', str(uuid.uuid4()).upper(), str(uuid.uuid4()) + 'a',
                           str(uuid.uuid4()) + '%0a', '..'):
            with self.subTest(session_id=session_id):
                r = c.get(f'/api/recordings/hls/{session_id}/clip1.ts/index.m3u8')
                self.assertEqual(r.status_code, 404, r.get_data(as_text=True)[:200])
                r.close()
        self.assertEqual(os.listdir(self.temp), [], 'a folder was made for a made-up session id')
        self.assertEqual(self.ffmpeg, [], 'ffmpeg was started for a made-up session id')

    def test_an_unknown_recording_is_404_and_starts_nothing(self):
        r = self.client('admin').get(f'/api/recordings/hls/{uuid.uuid4()}/nope.ts/index.m3u8')
        self.assertEqual(r.status_code, 404)
        self.assertEqual(os.listdir(self.temp), [])
        self.assertEqual(self.ffmpeg, [])

    def test_the_session_folder_is_for_the_editor_only(self):
        session_id, _ = self.started_session(self.client('admin'))
        self.assertEqual(os.stat(self.session_folder(session_id)).st_mode & 0o077, 0)

    def test_signed_out_goes_to_the_login_page(self):
        # A browser opening the player page asks for text/html and is sent to the login page.
        # The video player's playlist request is not a page: since ops #1823 every /api/ call
        # from the page's scripts gets a JSON 401 ("sign in again") instead of the login HTML.
        c = self.client(None)
        r = c.get('/api/recordings/play/clip1.ts', headers={'Accept': 'text/html'})
        self.assertEqual(r.status_code, 302)
        self.assertIn('/login', r.headers['Location'])
        r = c.get(f'/api/recordings/hls/{uuid.uuid4()}/clip1.ts/index.m3u8')
        self.assertEqual(r.status_code, 401)
        self.assertFalse(r.get_json()['success'])
        self.assertEqual(self.ffmpeg, [])


class PlayerPage(PlaybackCase):
    def test_no_player_page_for_a_name_that_is_not_a_recording(self):
        c = self.client('admin')
        for name in ("nope.ts", "x';window.ops2093=1;'", '<b>ops2093<b>', '"><img src=x onerror=ops2093>',
                     '..', 'users.json'):
            with self.subTest(name=name):
                r = c.get('/api/recordings/play/' + quote(name, safe=''))
                self.assertEqual(r.status_code, 404, r.get_data(as_text=True)[:200])
                self.assertNotIn('ops2093', r.get_data(as_text=True))

    def test_a_name_with_a_slash_never_reaches_the_page(self):
        c = self.client('admin')
        for name in ('</title><script>ops2093()</script>', '</title><script>ops2093()<%2fscript>'):
            with self.subTest(name=name):
                r = c.get('/api/recordings/play/' + name.replace('/', '%2f'))
                self.assertEqual(r.status_code, 404)
                self.assertNotIn('<script>ops2093', r.get_data(as_text=True))

    def test_the_name_of_a_recording_is_written_escaped(self):
        name = "a'b<i>&\"c;ops2093.ts"
        self.add_recording(name)
        c = self.client('admin')
        r = c.get('/api/recordings/play/' + quote(name, safe=''))
        self.assertEqual(r.status_code, 200)
        page = r.get_data(as_text=True)
        self.assertIn('<title>a&#x27;b&lt;i&gt;&amp;&quot;c;ops2093.ts</title>', page)
        self.assertNotIn("a'b", page)
        self.assertNotIn('<i>', page)
        src_js = VIDEO_SRC.search(page).group(1)
        self.assertTrue(src_js.startswith('"') and src_js.endswith('"'), src_js)
        for ch in "'<>&":
            self.assertNotIn(ch, src_js)
        # ... and the URL in it still plays that recording
        src = json.loads(src_js)
        r = c.get(src)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_data(as_text=True), PLAYLIST)
        r.close()
        self.assertEqual(self.ffmpeg[-1][2], os.path.join(self.mod.RECORDINGS_DIR, name))

    def test_js_string_cannot_end_the_script_block(self):
        got = self.mod.js_string('</script><script>x()// &')
        for ch in ('<', '>', '&', ' '):
            self.assertNotIn(ch, got)
        self.assertEqual(json.loads(got), '</script><script>x()// &')


class RealRecordingsStillPlay(PlaybackCase):
    def test_playlist_and_segments_for_each_name_and_role(self):
        for role in ('admin',):
            for name, folder in RECORDINGS.items():
                with self.subTest(role=role, name=name):
                    c = self.client(role)
                    page = c.get('/api/recordings/play/' + quote(name))
                    self.assertEqual(page.status_code, 200)
                    text = page.get_data(as_text=True)
                    self.assertIn('/static/hls.min.js', text)
                    src = video_src(text)
                    self.assertRegex(src, r'^/api/recordings/hls/[0-9a-f-]{36}/[^/]+/index\.m3u8$')
                    before = len(self.ffmpeg)
                    r = c.get(src)
                    self.assertEqual(r.status_code, 200)
                    self.assertEqual(r.mimetype, 'application/vnd.apple.mpegurl')
                    self.assertEqual(r.get_data(as_text=True), PLAYLIST)
                    r.close()
                    for seg in SEGMENTS:
                        s = c.get(src.rsplit('/', 1)[0] + '/' + seg)
                        self.assertEqual(s.status_code, 200, seg)
                        self.assertEqual(s.mimetype, 'video/mp2t')
                        self.assertEqual(s.get_data(), b'G' + seg.encode())
                        s.close()
                    # the playlist again: served from the folder, ffmpeg is not started twice
                    again = c.get(src)
                    self.assertEqual(again.status_code, 200)
                    again.close()
                    self.assertEqual(len(self.ffmpeg), before + 1)
                    self.assertEqual(self.ffmpeg[-1][:3],
                                     ['ffmpeg', '-i', os.path.join(self.mod.RECORDINGS_DIR, folder, name)])

    def test_the_url_a_browser_sends_for_a_name_with_spaces_plays(self):
        # The page's Watch button puts the raw name in the URL; a browser sends spaces as %20 and
        # may leave brackets as they are.
        name = 'cam one [Alpha] (north) 2026.12.11.mp4'
        c = self.client('admin')
        for url_name in (name.replace(' ', '%20'), quote(name, safe='')):
            with self.subTest(url_name=url_name):
                page = c.get('/api/recordings/play/' + url_name)
                self.assertEqual(page.status_code, 200)
                self.assertIn('<title>cam one [Alpha] (north) 2026.12.11.mp4</title>', page.get_data(as_text=True))

    def test_a_second_playback_gets_its_own_session(self):
        c = self.client('admin')
        first, _ = self.started_session(c)
        second, src = self.started_session(c)
        self.assertNotEqual(first, second)
        self.assertEqual(len(self.ffmpeg), 2)
        r = c.get(src.rsplit('/', 1)[0] + '/index3.ts')
        self.assertEqual(r.status_code, 200)
        r.close()

    def test_download_still_sends_the_file(self):
        for role in ('admin',):
            for name in RECORDINGS:
                with self.subTest(role=role, name=name):
                    r = self.client(role).get('/api/recordings/download/' + quote(name))
                    self.assertEqual(r.status_code, 200)
                    self.assertEqual(r.get_data(), b'video')
                    self.assertIn('attachment', r.headers.get('Content-Disposition', ''))
                    r.close()


class NoPassphraseInTheLog(PlaybackCase):
    def toggle(self, enabled):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            r = self.client('admin').post('/api/srt-passphrase/toggle', json={'enabled': enabled})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True)[:200])
        return out.getvalue()

    def test_toggle_on_and_off_writes_no_passphrase_value(self):
        log = self.toggle(True)
        self.assertIn('Backed up passphrases', log)
        with open(self.mod.CONFIG_FILE) as f:
            self.assertNotIn(PUBLISH_PASS, f.read(), 'the toggle did not take the passphrase out of the config')
        log += self.toggle(False)
        with open(self.mod.CONFIG_FILE) as f:
            text = f.read()
        self.assertIn(PUBLISH_PASS, text, 'the toggle did not put the passphrase back')
        self.assertIn(READ_PASS, text)
        self.assertNotIn(PUBLISH_PASS, log)
        self.assertNotIn(READ_PASS, log)

    def test_log_safe_path_defaults_hides_secret_values_only(self):
        got = self.mod.log_safe_path_defaults({'pathDefaults': {
            'record': False, 'srtPublishPassphrase': PUBLISH_PASS, 'srtReadPassphrase': '',
            'readUser': 'someone', 'readPass': READ_PASS, 'recordDeleteAfter': '168h'}})
        self.assertEqual(got, {'record': False, 'srtPublishPassphrase': '****', 'srtReadPassphrase': '',
                               'readUser': '****', 'readPass': '****', 'recordDeleteAfter': '168h'})
        self.assertEqual(self.mod.log_safe_path_defaults({}), {})
        self.assertEqual(self.mod.log_safe_path_defaults(None), {})

    def test_log_safe_command_hides_the_passphrase_and_keeps_the_command(self):
        cmd = ['ffmpeg', '-re', '-i', 'x.ts', *self.mod.srt_passphrase_args(PUBLISH_PASS), 'srt://localhost:8890']
        got = self.mod.log_safe_command(cmd)
        self.assertEqual(got, ['ffmpeg', '-re', '-i', 'x.ts', '-passphrase', '****', 'srt://localhost:8890'])
        self.assertIn(PUBLISH_PASS, cmd, 'the real command must keep its passphrase')
        plain = ['ffmpeg', '-i', 'x.ts', 'out.mp4']
        self.assertEqual(self.mod.log_safe_command(plain), plain)

    def test_no_log_line_prints_a_command_or_the_path_defaults_raw(self):
        with open(test_download_pins.EDITOR, encoding='utf-8') as f:
            lines = f.read().splitlines()
        bad = [f'{n}: {line.strip()}' for n, line in enumerate(lines, 1)
               if 'print(' in line and (
                   ("join(cmd)" in line) or
                   ("config.get('pathDefaults'" in line) or
                   re.search(r'\{(pub|read|passphrase|srt_passphrase|publishPassphrase|readPassphrase)\}', line))]
        self.assertEqual(bad, [])


class PathRoutesSendNoFreePath(unittest.TestCase):
    """A route whose URL rule has a <path:...> part takes slashes and dots from the caller.
    Such a route must never give that text to send_file; send_from_directory with a checked
    name is the way. This reads the editor's source, so it also holds for a route added later."""

    def routes_with_a_path_part(self):
        import ast
        with open(test_download_pins.EDITOR, encoding='utf-8') as f:
            tree = ast.parse(f.read())
        funcs = {n.name: n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}

        def rule_of(call):
            # app.route('<rule>', ...) -> '<rule>'
            if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == 'route'
                    and call.args and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str)):
                return call.args[0].value
            return None
        found = {}
        for fn in funcs.values():
            for dec in fn.decorator_list:
                rule = rule_of(dec)
                if rule and '<path:' in rule:
                    found[rule] = fn
        # the other form: app.route('<rule>', ...)(function)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Name):
                rule = rule_of(node.func)
                if rule and '<path:' in rule and node.args[0].id in funcs:
                    found[rule] = funcs[node.args[0].id]
        return found, ast

    def test_no_path_route_calls_send_file(self):
        found, ast = self.routes_with_a_path_part()
        self.assertIn('/api/recordings/hls/<session_id>/<filename>/<path:hls_file>', found,
                      'the playback route was not found: this check reads nothing')
        self.assertGreaterEqual(len(found), 4, sorted(found))
        bad = []
        for rule, fn in sorted(found.items()):
            for node in ast.walk(fn):
                if isinstance(node, ast.Call):
                    name = getattr(node.func, 'id', None) or getattr(node.func, 'attr', None)
                    if name == 'send_file':
                        bad.append(f'{rule} ({fn.name}, line {node.lineno})')
        self.assertEqual(bad, [], 'a <path:> route sends a file with send_file')


if __name__ == '__main__':
    unittest.main()
