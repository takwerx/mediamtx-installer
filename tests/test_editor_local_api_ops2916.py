"""The web editor turns the MediaMTX API on, for this server only, when it starts (ops #2916).

Why: the console's Active Streams list asks the MediaMTX API on this server. Upstream's mediamtx.yml,
which Rocky installer v2.1.7 and older kept, has `api: false` and `apiAddress: :9997` (open to all
addresses), so nothing listens and Active Streams says "connection refused". A new install has
`api: true` and `apiAddress: 127.0.0.1:9997`. Update Now replaces only the editor file, so the editor
makes the same change at start, in the one atomic write of the start-up patches (ops #2635), after a
backup. It does this only in that exact state: API off and address open to all. It keeps the port
the file has and never opens anything: the new address is always 127.0.0.1.

Run: python3 -I -m pytest tests/test_editor_local_api_ops2916.py -q   (needs flask, ruamel.yaml, psutil, requests)

Red on the editor before this change: the old Rocky file keeps `api: false` after start-up.
"""
import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from test_console_password_hashing import load_editor

try:
    from ruamel.yaml import YAML
except ImportError:  # pragma: no cover - CI has it
    YAML = None

V = (1, 22, 1)

# What upstream's file (and so Rocky installer v2.1.7 and older) has around the API setting.
OLD_API = """# Enable controlling and monitoring the server with the API.
api: false
# Address of the API listener.
apiAddress: :9997
# Enable TLS/HTTPS on the API server.
apiEncryption: false
apiAllowOrigins: ['*']
"""
NEW_API = OLD_API.replace('api: false', 'api: true').replace('apiAddress: :9997', 'apiAddress: 127.0.0.1:9997')

REST = """authInternalUsers:
- user: any
  pass:
  ips: ['127.0.0.1', '::1']
  permissions:
  - action: api
  - action: metrics
  - action: pprof
- user: hlsviewer
  pass: ViewerPass1234567
  ips: []
  permissions:
  - action: read
hls: yes
hlsAddress: :8888
hlsTrustedProxies: ['127.0.0.1']
pathDefaults:
  rtspDemuxMpegts: true
paths:
  all_others:
"""


def config(api_part=OLD_API):
    return 'logLevel: info\n' + api_part + REST


class EditorLocalApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix='mtx_api_')
        cls.m = load_editor(cls._tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=self._tmp.name)
        self.path = os.path.join(self.dir, 'mediamtx.yml')
        self.binary = os.path.join(self.dir, 'mediamtx')
        with open(self.binary, 'wb') as f:
            f.write(b'\x7fELF' + b'\x00' * 64)
        mock.patch.object(self.m, 'MEDIAMTX_BINARY', self.binary).start()
        self.backup = mock.patch.object(self.m, 'backup_config_file', return_value=None).start()
        self.addCleanup(mock.patch.stopall)

    # -- helpers ----------------------------------------------------------------------------------
    def put(self, text):
        with open(self.path, 'w', newline='') as f:
            f.write(text)

    def read(self):
        with open(self.path, newline='') as f:
            return f.read()

    def start(self, text):
        """Write `text`, run the editor's start-up patch, return (file after, log)."""
        self.put(text)
        out = io.StringIO()
        with redirect_stdout(out):
            self.m.patch_startup_config(self.path, version=V)
        return self.read(), out.getvalue()

    def assert_untouched(self, text, warn=False):
        with mock.patch.object(self.m, 'write_config_text_atomic') as w:
            after, log = self.start(text)
        w.assert_not_called()
        self.backup.assert_not_called()
        self.assertEqual(after, text)
        self.assertEqual('WARNING: the MediaMTX API setting' in log, warn, log)

    # -- the old Rocky file gets the API a new install has ----------------------------------------
    def test_an_old_rocky_config_gets_the_api_on_this_server_only(self):
        after, log = self.start(config())
        self.assertEqual(after, config(NEW_API), 'an old Rocky config keeps `api: false` after start-up')
        self.assertIn('Turned on the MediaMTX API for this server only', log)
        self.assertIn('127.0.0.1:9997', log)
        self.assertIn('ops #2916', log)

    def test_the_file_reads_back_as_api_on_and_local(self):
        if YAML is None:
            self.skipTest('ruamel.yaml missing')
        after, _ = self.start(config())
        data = YAML(typ='safe').load(after)
        self.assertIs(data['api'], True)
        self.assertEqual(data['apiAddress'], '127.0.0.1:9997')
        # nothing else moved: encryption, origins, users, lists
        before = YAML(typ='safe').load(config())
        for k in ('api', 'apiAddress'):
            before.pop(k), data.pop(k)
        self.assertEqual(before, data)

    def test_only_the_two_lines_change(self):
        after, _ = self.start(config())
        old, new = config().splitlines(), after.splitlines()
        self.assertEqual(len(old), len(new))
        self.assertEqual([(a, b) for a, b in zip(old, new) if a != b],
                         [('api: false', 'api: true'), ('apiAddress: :9997', 'apiAddress: 127.0.0.1:9997')])

    def test_the_port_the_file_has_is_kept(self):
        after, log = self.start(config(OLD_API.replace(':9997', ':9898')))
        self.assertIn('apiAddress: 127.0.0.1:9898\n', after)
        self.assertNotIn('9997', after)

    def test_every_open_form_of_the_address_and_off_value(self):
        for off in ('false', 'no', 'False', 'NO', '"false"', "'no'"):
            for opened in (':9997', '0.0.0.0:9997', '[::]:9997', '":9997"', "':9997'", '  :9997  '):
                with self.subTest(off=off, opened=opened):
                    text = config("api: %s\napiAddress: %s\n" % (off, opened))
                    after, _ = self.start(text)
                    self.assertEqual(after, config("api: true\napiAddress: 127.0.0.1:9997\n"))

    def test_comments_after_the_values_stay(self):
        after, _ = self.start(config("api: no  # off by default\napiAddress: :9997 # all addresses\n"))
        self.assertIn('api: true  # off by default\n', after)
        self.assertIn('apiAddress: 127.0.0.1:9997  # all addresses\n', after)

    def test_windows_line_ends(self):
        crlf = config().replace('\n', '\r\n')
        # The function keeps the line ends it finds.
        text, address, _ = self.m.enable_local_api(crlf)
        self.assertEqual(text, config(NEW_API).replace('\n', '\r\n'))
        self.assertEqual(address, '127.0.0.1:9997')
        # The start-up patch reads the file in text mode (as it did before ops #2916), so the file
        # it writes has plain line ends. Both read the same.
        after, _ = self.start(crlf)
        self.assertEqual(after, config(NEW_API))

    def test_a_file_with_no_newline_at_the_end(self):
        after, _ = self.start('api: false\napiAddress: :9997')
        self.assertEqual(after, 'api: true\napiAddress: 127.0.0.1:9997')

    # -- one write, one backup, and a second start changes nothing --------------------------------
    def test_it_is_one_atomic_write_with_the_other_start_up_patches(self):
        legacy = ('  ~^live/(.+)$:\n    runOnReady: ffmpeg -i rtsp://localhost:8554/live/$G1 -c copy -f rtsp\n'
                  '      rtsp://localhost:8554/$G1\n    runOnReadyRestart: true\n')
        real_replace = os.replace
        calls = []
        self.put(config().replace('paths:\n  all_others:\n', 'paths:\n' + legacy + '  all_others:\n'))
        with mock.patch.object(self.m.os, 'replace', side_effect=lambda s, d: (calls.append(d), real_replace(s, d))[1]):
            with redirect_stdout(io.StringIO()):
                self.m.patch_startup_config(self.path, version=V)
        self.assertEqual(len(calls), 1, 'the API fix and the other start-up patches must be one write (ops #2635)')
        self.assertEqual(os.path.realpath(calls[0]), os.path.realpath(self.path))
        self.backup.assert_called_once()
        after = self.read()
        self.assertIn('api: true\n', after)
        self.assertNotIn('~^live/(.+)$', after)
        self.assertEqual(os.listdir(self.dir).count('mediamtx.yml'), 1)

    def test_a_second_start_changes_nothing(self):
        after, _ = self.start(config())
        with mock.patch.object(self.m, 'write_config_text_atomic') as w:
            again, log = self.start(after)
        w.assert_not_called()
        self.assertEqual(again, after)
        self.assertNotIn('MediaMTX API', log)

    # -- a file that is not in the exact old state is not touched ---------------------------------
    def test_a_new_install_is_untouched(self):
        self.assert_untouched(config(NEW_API))

    def test_api_on_with_an_open_address_is_untouched(self):
        # The Ubuntu installer's file: `api: yes` with `apiAddress: :9997`. Not ours to narrow here.
        self.assert_untouched(config("api: yes\napiAddress: :9997\n"))

    def test_an_infra_tak_file_is_untouched(self):
        self.assert_untouched(config("api: yes\napiAddress: 127.0.0.1:9898\n"))

    def test_api_off_on_a_local_address_is_the_operators_choice(self):
        for addr in ('127.0.0.1:9997', 'localhost:9997', '[::1]:9997', '192.168.1.5:9997', 'cam.example.org:9997'):
            with self.subTest(addr=addr):
                self.assert_untouched(config("api: no\napiAddress: %s\n" % addr))

    def test_an_unreadable_port_is_untouched(self):
        for addr in (':0', ':99999', ':abc', ':', '0.0.0.0'):
            with self.subTest(addr=addr):
                self.assert_untouched(config("api: no\napiAddress: %s\n" % addr))

    def test_no_api_line_is_untouched(self):
        self.assert_untouched('logLevel: info\napiAddress: :9997\n' + REST)

    def test_other_api_settings_and_nested_lines_are_not_matched(self):
        text = ('apiEncryption: false\napiAllowOrigins: []\napiTrustedProxies: []\n' + REST +
                '  cam1:\n    api: false\n    apiAddress: :9997\n')
        self.assert_untouched(text)

    def test_a_quoted_name_or_a_name_two_times_is_not_changed_and_warns(self):
        self.assert_untouched(config('"api": false\napiAddress: :9997\n'), warn=False)
        self.assert_untouched(config('api: false\napi: false\napiAddress: :9997\n'), warn=False)
        self.assert_untouched(config('api: false\n"apiAddress": :9997\n'), warn=True)
        self.assert_untouched(config('api: false\napiAddress: :9997\napiAddress: :9998\n'), warn=True)
        self.assert_untouched(config('api: false\n'), warn=True)

    def test_the_warning_says_what_to_do(self):
        _, log = self.start(config('api: false\n'))
        self.assertIn('api: true', log)
        self.assertIn('apiAddress: 127.0.0.1:PORT', log)

    def test_the_new_address_is_never_open(self):
        for opened in (':9997', '0.0.0.0:9997', '[::]:9997'):
            after, _ = self.start(config('api: false\napiAddress: %s\n' % opened))
            self.assertTrue(any(l.startswith('apiAddress: 127.0.0.1:') for l in after.splitlines()), after)
            self.assertNotIn('apiAddress: :', after)
            self.assertNotIn('0.0.0.0', after)

    # -- the function on its own ------------------------------------------------------------------
    def test_the_function_returns_the_new_address_and_no_note(self):
        text, address, note = self.m.enable_local_api(config())
        self.assertEqual(text, config(NEW_API))
        self.assertEqual(address, '127.0.0.1:9997')
        self.assertIsNone(note)
        self.assertEqual(self.m.enable_local_api(config(NEW_API)), (config(NEW_API), None, None))


if __name__ == '__main__':
    unittest.main()
