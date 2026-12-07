"""An SRT passphrase with & # space or % must reach ffmpeg whole (ops #1869).

The console starts ffmpeg to publish a test stream (Test video "Play"), to run its post-upgrade self-test
and to push a file to a remote SRT server. It put the passphrase in the srt:// URL. In the URL the `&` and
`#` end the passphrase early, and a URL-quoted passphrase (%26) only works on ffmpeg 7.1: ffmpeg 4.4.2
(Ubuntu 22.04), 5.1.9 (Debian 12) and 6.1.1 (Ubuntu 24.04) send the %26 as typed and MediaMTX refuses it
(seen with real MediaMTX v1.21.4: raw rc=1, quoted rc=1 on those three, ffmpeg's -passphrase option rc=0 on all four).
So the passphrase goes in as ffmpeg's own `-passphrase` argument and never in the URL. Remote Push quoted its
stream id too (publish%3Apath), so on ffmpeg 4.4 to 6.1 the server refused every push; the colon and slash now stay as typed.

Run:  python3 -m pytest tests/test_srt_passphrase_args_ops1869.py -q   (needs flask, ruamel.yaml, requests, psutil, pytest)
Proof it fails without the fix: MTX_EDITOR_UNDER_TEST=/path/to/old/mediamtx_config_editor.py python3 -m pytest tests/test_srt_passphrase_args_ops1869.py -q
"""
import os
import subprocess
import sys
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_download_pins  # noqa: E402

if os.environ.get('MTX_EDITOR_UNDER_TEST'):
    test_download_pins.EDITOR = os.environ['MTX_EDITOR_UNDER_TEST']

# The passphrases that went wrong, plus a plain one that must keep working.
PASSPHRASES = [
    'plain-passphrase-123',
    'ab&cdefghijk',
    'ab#cdefghijk',
    'ab cdefghijk',
    'ab%20cdefghijk',
    'ab&c#d e%20f123',
    '-starts-with-dash-1',
]


class FakeProc:
    def __init__(self, cmd):
        self.cmd = cmd

    def poll(self):
        return None

    def terminate(self):
        pass

    def wait(self, timeout=None):
        return 0

    def kill(self):
        pass


class Base(test_download_pins.EditorTestCase):
    def setUp(self):
        super().setUp()
        os.makedirs(self.mod.TEST_VIDEO_DIR, exist_ok=True)
        with open(os.path.join(self.mod.TEST_VIDEO_DIR, 'clip.ts'), 'wb') as f:
            f.write(b'not a real video, ffmpeg never runs')
        self.started = []

        def fake_popen(cmd, *a, **kw):
            self.started.append(cmd)
            return FakeProc(cmd)

        p = mock.patch.object(subprocess, 'Popen', fake_popen)
        p.start()
        self.addCleanup(p.stop)

    def set_passphrase(self, passphrase):
        cfg = {'pathDefaults': {'srtPublishPassphrase': passphrase}}
        p = mock.patch.object(self.mod, 'load_config', lambda: cfg)
        p.start()
        self.addCleanup(p.stop)

    def check_command(self, cmd, passphrase):
        """The passphrase is its own argument right after -passphrase, and no URL carries it."""
        url = [a for a in cmd if a.startswith('srt://')]
        self.assertEqual(len(url), 1, cmd)
        self.assertEqual(cmd[-1], url[0], 'the URL stays the last argument')
        self.assertNotIn('passphrase', url[0])
        self.assertTrue(url[0].startswith('srt://') and ' ' not in url[0] and '#' not in url[0])
        if passphrase:
            i = cmd.index('-passphrase')
            self.assertEqual(cmd[i + 1], passphrase)
            self.assertLess(i, len(cmd) - 1, '-passphrase comes before the output URL')
            self.assertEqual(cmd.count('-passphrase'), 1)
        else:
            self.assertNotIn('-passphrase', cmd)


class HelperTest(Base):
    def test_helper_returns_the_option_or_nothing(self):
        self.assertEqual(self.mod.srt_passphrase_args('a&b#c d%e'), ['-passphrase', 'a&b#c d%e'])
        self.assertEqual(self.mod.srt_passphrase_args(''), [])
        self.assertEqual(self.mod.srt_passphrase_args(None), [])


class TestStreamButtonTest(Base):
    def run_route(self, passphrase):
        self.set_passphrase(passphrase)
        resp = self.client.post('/api/test/stream/start/clip.ts')
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        self.assertEqual(len(self.started), 1)
        return self.started[0]

    def test_every_passphrase(self):
        for pw in PASSPHRASES:
            with self.subTest(passphrase=pw):
                self.started.clear()
                self.check_command(self.run_route(pw), pw)

    def test_no_passphrase_sends_no_option(self):
        for empty in ('', None):
            with self.subTest(passphrase=empty):
                self.started.clear()
                self.check_command(self.run_route(empty), '')


class UpgradeSelfTestTest(Base):
    def run_route(self, passphrase):
        self.set_passphrase(passphrase)

        def no_api(*a, **kw):
            raise OSError('no MediaMTX here')

        with mock.patch('time.sleep', lambda s: None), mock.patch.object(urllib.request, 'urlopen', no_api):
            self.client.post('/api/mediamtx/version/test')
        self.assertEqual(len(self.started), 1, 'the self-test starts one ffmpeg')
        return self.started[0]

    def test_every_passphrase(self):
        for pw in PASSPHRASES:
            with self.subTest(passphrase=pw):
                self.started.clear()
                self.check_command(self.run_route(pw), pw)

    def test_no_passphrase_sends_no_option(self):
        self.check_command(self.run_route(''), '')


class RemotePushTest(Base):
    def run_route(self, passphrase, streamid='', timeout=5):
        self.mod._preflight_remote_target = lambda *a, **kw: (True, None)
        self.mod._probe_media_tracks = lambda path: {'video_codec': 'h264', 'audio': False, 'klv': False}
        body = {'filename': 'clip.ts', 'protocol': 'srt', 'host': 'far.example.test', 'port': '8890',
                'streamid': streamid, 'passphrase': passphrase, 'conn_timeout': timeout}
        resp = self.client.post('/api/test/remote/start', json=body)
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        self.assertEqual(len(self.started), 1)
        return self.started[0]

    def test_every_passphrase(self):
        for pw in PASSPHRASES:
            with self.subTest(passphrase=pw):
                self.started.clear()
                self.check_command(self.run_route(pw), pw)

    def test_no_passphrase_sends_no_option(self):
        self.check_command(self.run_route(''), '')

    def test_the_streamid_keeps_its_colon_and_the_timeout_stays_in_the_url(self):
        # A quoted colon (publish%3Acam1) is refused by the server when ffmpeg is 4.4 to 6.1.
        cmd = self.run_route('ab&c#d e%20f123', streamid='publish:cam1/hd', timeout=7)
        self.assertIn('?streamid=publish:cam1/hd&', cmd[-1])
        self.assertIn('timeout=7000000', cmd[-1])
        self.assertNotIn('-streamid', cmd)

    def test_a_streamid_with_url_characters_is_still_quoted(self):
        cmd = self.run_route('', streamid='publish:a&b#c d%e')
        self.assertIn('streamid=publish:a%26b%23c%20d%25e', cmd[-1])

    def test_no_streamid_puts_none_in_the_url(self):
        self.assertNotIn('streamid', self.run_route('ab&c#d e%20f123', streamid='')[-1])
