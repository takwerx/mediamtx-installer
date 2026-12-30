"""The web editor fills empty trusted-proxy lists in mediamtx.yml when it starts (ops #2873).

Why: the Rocky 9 Caddy setup sends /hls and /webrtc to MediaMTX from 127.0.0.1. MediaMTX checks the
real client (X-Forwarded-For) only when 127.0.0.1 is in that server's trusted-proxy list. A new
install writes the lists; a mediamtx.yml kept from Rocky installer v2.1.7 or older has every list
empty. Update Now replaces only the editor file, so the Rocky script change alone does not reach
those boxes: the editor fills the lists at start, in the one atomic write of the start-up patches
(ops #2635), with a backup, and never touches a file where a list already holds an entry.

Run: python3 -I -m pytest tests/test_editor_trusted_proxies_ops2873.py -q   (needs flask, ruamel.yaml, psutil, requests)

Red on the editor before this change: the old Rocky file keeps its empty lists after start-up.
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

KEYS = ['%sTrustedProxies' % n for n in ('hls', 'webrtc', 'api', 'metrics', 'pprof', 'playback')]
BOTH = '["127.0.0.1", "::1"]'
V = (1, 22, 1)

# What the Rocky installer of v2.1.7 and older left: upstream's layout with empty lists.
OLD_CONFIG = """logLevel: info
api: yes
apiAddress: 127.0.0.1:9898
apiTrustedProxies: []
metrics: no
metricsTrustedProxies: []
pprof: no
pprofTrustedProxies: []
playback: no
playbackTrustedProxies: []
authInternalUsers:
- user: any
  pass:
  ips: ['127.0.0.1', '::1']
  permissions:
  - action: publish
  - action: read
  - action: api
- user: "operator"
  pass: "Operator-Pass-1"
  ips: []
  permissions:
  - action: publish
- user: hlsviewer
  pass: ViewerPass1234567
  ips: []
  permissions:
  - action: read
hls: yes
hlsAddress: :8888
hlsTrustedProxies: []
webrtc: yes
webrtcAddress: :8889
webrtcTrustedProxies: []
pathDefaults:
  rtspDemuxMpegts: true
paths:
  all_others:
"""

# A file from a MediaMTX that had no such keys.
NO_KEYS_CONFIG = """logLevel: info
authInternalUsers:
- user: any
  pass: ''
  ips: ['127.0.0.1', '::1']
  permissions:
  - action: publish
  - action: read
- user: hlsviewer
  pass: ViewerPass1234567
  ips: []
  permissions:
  - action: read
pathDefaults:
  rtspDemuxMpegts: true
paths:
  cam1:
    source: publisher
"""

LEGACY = ('  ~^live/(.+)$:\n    runOnReady: ffmpeg -i rtsp://localhost:8554/live/$G1 -c copy -f rtsp\n'
          '      rtsp://localhost:8554/$G1\n    runOnReadyRestart: true\n')


class EditorTrustedProxiesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix='mtx_proxies_')
        cls.m = load_editor(cls._tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=self._tmp.name)
        self.path = os.path.join(self.dir, 'mediamtx.yml')
        self.binary = os.path.join(self.dir, 'mediamtx')
        self.make_binary(KEYS)
        mock.patch.object(self.m, 'MEDIAMTX_BINARY', self.binary).start()
        self.backup = mock.patch.object(self.m, 'backup_config_file', return_value=None).start()
        self.addCleanup(mock.patch.stopall)

    # -- helpers ----------------------------------------------------------------------------------
    def make_binary(self, keys):
        with open(self.binary, 'wb') as f:
            f.write(b'\x7fELF' + b'\x00' * 4096 + b'\x00'.join(k.encode() for k in keys) + b'\x00' * 64)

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

    def lists(self, text):
        self.assertIsNotNone(YAML, 'ruamel.yaml is needed to read the healed file back')
        data = YAML(typ='safe').load(text)
        return {k: data.get(k) for k in KEYS}

    # -- an old Rocky file gets the lists a new install has ---------------------------------------
    def test_an_old_rocky_config_gets_both_addresses_in_every_list(self):
        after, log = self.start(OLD_CONFIG)
        self.assertEqual(self.lists(after), {k: ['127.0.0.1', '::1'] for k in KEYS},
                         'an old Rocky config keeps empty trusted-proxy lists after start-up')
        self.assertIn('Added 127.0.0.1 and ::1 to the trusted proxy settings', log)
        self.assertIn('ops #2873', log)

    def test_only_the_six_lines_change(self):
        after, _ = self.start(OLD_CONFIG)
        old, new = OLD_CONFIG.splitlines(), after.splitlines()
        self.assertEqual(len(old), len(new))
        changed = [(a, b) for a, b in zip(old, new) if a != b]
        self.assertEqual(sorted(b for _, b in changed), sorted('%s: %s' % (k, BOTH) for k in KEYS))
        self.assertTrue(all(a.endswith(': []') for a, _ in changed))

    def test_the_rest_of_the_config_reads_the_same(self):
        after, _ = self.start(OLD_CONFIG)
        y = YAML(typ='safe') if YAML else None
        if y is None:
            self.skipTest('ruamel.yaml missing')
        a, b = y.load(OLD_CONFIG), y.load(after)
        for k in KEYS:
            a.pop(k), b.pop(k)
        self.assertEqual(a, b)

    def test_a_backup_is_made_and_the_write_is_one_atomic_rename(self):
        real_replace = os.replace
        calls = []
        self.put(OLD_CONFIG.replace('paths:\n  all_others:\n', 'paths:\n' + LEGACY + '  all_others:\n'))
        with mock.patch.object(self.m.os, 'replace', side_effect=lambda s, d: (calls.append(d), real_replace(s, d))[1]):
            with redirect_stdout(io.StringIO()):
                self.m.patch_startup_config(self.path, version=V)
        self.assertEqual(len(calls), 1, 'the proxy fix and the other start-up patches must be one write (ops #2635)')
        self.assertEqual(os.path.realpath(calls[0]), os.path.realpath(self.path))
        self.backup.assert_called_once()
        after = self.read()
        self.assertNotIn('~^live/(.+)$', after)
        self.assertIn('hlsTrustedProxies: %s' % BOTH, after)
        self.assertEqual(os.listdir(self.dir).count('mediamtx.yml'), 1)

    def test_a_second_start_changes_nothing(self):
        after, _ = self.start(OLD_CONFIG)
        with mock.patch.object(self.m, 'write_config_text_atomic') as w:
            again, log = self.start(after)
        w.assert_not_called()
        self.assertEqual(again, after)
        self.assertNotIn('trusted proxy', log)

    # -- never touch a file where a list holds an entry -------------------------------------------
    def assert_untouched(self, text, warn=False):
        with mock.patch.object(self.m, 'write_config_text_atomic') as w:
            after, log = self.start(text)
        w.assert_not_called()
        self.backup.assert_not_called()
        self.assertEqual(after, text)
        self.assertEqual('WARNING: trusted proxy' in log, warn, log)

    def test_a_new_install_is_untouched(self):
        healed = OLD_CONFIG
        for k in KEYS:
            healed = healed.replace('%s: []' % k, '%s: %s' % (k, BOTH))
        self.assert_untouched(healed)

    def test_an_ubuntu_config_with_one_list_set_is_untouched(self):
        self.assert_untouched(OLD_CONFIG.replace("hlsTrustedProxies: []", "hlsTrustedProxies: ['127.0.0.1']"))

    def test_an_operators_own_proxy_is_untouched(self):
        self.assert_untouched(OLD_CONFIG.replace("webrtcTrustedProxies: []", "webrtcTrustedProxies: [10.0.0.5]  # my proxy"))

    def test_a_list_written_as_items_counts_as_an_entry(self):
        self.assert_untouched(OLD_CONFIG.replace("apiTrustedProxies: []", "apiTrustedProxies:\n  - 10.0.0.5"))
        self.assert_untouched(OLD_CONFIG.replace("apiTrustedProxies: []", "apiTrustedProxies:\n# mine\n- 10.0.0.5"))

    def test_forms_it_does_not_read_are_untouched_with_a_warning(self):
        for old, new in [
            ("hlsTrustedProxies: []", "hlsTrustedProxies: [\n  ]"),               # brackets over lines
            ("hlsTrustedProxies: []", '"hlsTrustedProxies": []'),                 # quoted name
            ("hlsTrustedProxies: []", "hlsTrustedProxies: []\nhlsTrustedProxies: []"),   # two times
            ("hlsTrustedProxies: []", "hlsTrustedProxies: 127.0.0.1"),            # plain value
            ("hlsTrustedProxies: []", "hlsTrustedProxies:\n  foo: bar"),          # a map below
            ("hlsTrustedProxies: []", "hlsTrustedProxies: [\"a#b\""),             # not closed
        ]:
            with self.subTest(new=new):
                self.backup.reset_mock()
                self.assert_untouched(OLD_CONFIG.replace(old, new), warn=True)

    # -- the forms it fills ------------------------------------------------------------------------
    def test_an_empty_or_null_value_is_filled_and_a_comment_stays(self):
        text = OLD_CONFIG.replace('apiTrustedProxies: []', 'apiTrustedProxies:') \
                         .replace('metricsTrustedProxies: []', 'metricsTrustedProxies: null') \
                         .replace('pprofTrustedProxies: []', 'pprofTrustedProxies: ~ # off') \
                         .replace('hlsTrustedProxies: []', 'hlsTrustedProxies: [ ]   # Caddy in front')
        after, _ = self.start(text)
        self.assertEqual(self.lists(after), {k: ['127.0.0.1', '::1'] for k in KEYS})
        self.assertIn('hlsTrustedProxies: %s  # Caddy in front\n' % BOTH, after)
        self.assertIn('pprofTrustedProxies: %s  # off\n' % BOTH, after)

    def test_windows_line_ends(self):
        # The fill itself keeps each line's end ...
        text, added, note = self.m.add_trusted_proxies(OLD_CONFIG.replace('\n', '\r\n'), lambda k: True)
        self.assertEqual(added, KEYS)
        self.assertIsNone(note)
        self.assertIn('hlsTrustedProxies: %s\r\n' % BOTH, text)
        self.assertEqual(text.count('\n'), text.count('\r\n'))
        # ... and start-up (which reads the file in text mode, as every editor save does) heals it.
        after, _ = self.start(OLD_CONFIG.replace('\n', '\r\n'))
        self.assertEqual(self.lists(after), {k: ['127.0.0.1', '::1'] for k in KEYS})

    def test_a_list_inside_a_path_is_not_a_server_setting(self):
        text = OLD_CONFIG.replace('  all_others:\n', '  cam1:\n    hlsTrustedProxies: [10.0.0.9]\n  all_others:\n')
        after, _ = self.start(text)
        self.assertIn('    hlsTrustedProxies: [10.0.0.9]\n', after)
        self.assertIn('\nhlsTrustedProxies: %s\n' % BOTH, after)

    # -- missing settings: only the ones this MediaMTX knows ---------------------------------------
    def test_missing_settings_are_added_when_mediamtx_knows_them(self):
        after, log = self.start(NO_KEYS_CONFIG)
        self.assertTrue(after.startswith(NO_KEYS_CONFIG), 'the old text must stay as it was')
        self.assertEqual(self.lists(after), {k: ['127.0.0.1', '::1'] for k in KEYS})
        self.assertIn('# Added by the MediaMTX web editor', after)
        self.assertNotIn('WARNING', log)

    def test_a_setting_mediamtx_does_not_know_is_not_added(self):
        self.make_binary(KEYS[:4])                 # an older MediaMTX: no pprof or playback lists
        after, log = self.start(NO_KEYS_CONFIG)
        got = self.lists(after)
        self.assertEqual({k: got[k] for k in KEYS[:4]}, {k: ['127.0.0.1', '::1'] for k in KEYS[:4]})
        self.assertNotIn('pprofTrustedProxies', after)
        self.assertNotIn('playbackTrustedProxies', after)
        self.assertIn('WARNING: trusted proxy settings in mediamtx.yml not added: pprofTrustedProxies, playbackTrustedProxies', log)

    def test_a_name_an_old_mediamtx_did_not_know_is_added_after_an_update(self):
        self.make_binary(KEYS[:5])
        first, log = self.start(OLD_CONFIG.replace('playbackTrustedProxies: []\n', ''))
        self.assertNotIn('playbackTrustedProxies', first)
        self.assertIn('not added: playbackTrustedProxies', log)
        again, log = self.start(first)                  # still the old MediaMTX: the advice stays
        self.assertEqual(again, first)
        self.assertIn('not added: playbackTrustedProxies', log)
        self.make_binary(KEYS)                          # MediaMTX updated, editor restarted
        after, log = self.start(first)                  # red before ops #3026
        self.assertTrue(after.startswith(first))
        self.assertEqual(self.lists(after), {k: ['127.0.0.1', '::1'] for k in KEYS})
        self.assertIn('(playbackTrustedProxies)', log)

    def test_the_two_addresses_in_any_quote_style_and_order_count_as_ours(self):
        for value in ("['127.0.0.1', '::1']", "[127.0.0.1, '::1']", '[ "::1","127.0.0.1" ]  # Caddy'):
            with self.subTest(value=value):
                after, _ = self.start(NO_KEYS_CONFIG + 'hlsTrustedProxies: %s\n' % value)
                self.assertIn('hlsTrustedProxies: %s\n' % value, after)
                self.assertEqual(self.lists(after)['playbackTrustedProxies'], ['127.0.0.1', '::1'])

    def test_a_missing_name_is_not_added_when_a_list_differs_from_ours(self):
        base = NO_KEYS_CONFIG + 'hlsTrustedProxies: %s\n' % BOTH
        for line in ('webrtcTrustedProxies: []', 'webrtcTrustedProxies: [10.0.0.5]',
                     'webrtcTrustedProxies: [127.0.0.1]', 'webrtcTrustedProxies: ["127.0.0.1", "::1", 10.0.0.5]',
                     'webrtcTrustedProxies:\n- 127.0.0.1\n- "::1"'):
            with self.subTest(line=line):
                self.backup.reset_mock()
                self.assert_untouched(base + line + '\n')
        self.assert_untouched(base + '"webrtcTrustedProxies": []\n')

    def test_no_mediamtx_program_means_nothing_is_added(self):
        os.remove(self.binary)
        with mock.patch.object(self.m, 'write_config_text_atomic') as w:
            after, log = self.start(NO_KEYS_CONFIG)
        w.assert_not_called()
        self.assertEqual(after, NO_KEYS_CONFIG)
        self.assertIn('could not read the MediaMTX program', log)

    def test_a_file_with_no_newline_at_the_end(self):
        after, _ = self.start(NO_KEYS_CONFIG.rstrip('\n'))
        self.assertIn('    source: publisher\n', after)
        self.assertEqual(self.lists(after)['hlsTrustedProxies'], ['127.0.0.1', '::1'])

    def test_the_program_check_finds_a_name_across_a_block_edge(self):
        key = 'playbackTrustedProxies'
        for cut in range(1, len(key)):
            with self.subTest(cut=cut):
                with open(self.binary, 'wb') as f:
                    f.write(b'\x00' * ((1 << 20) - cut) + key.encode() + b'\x00' * 10)
                self.assertIs(self.m.mtx_binary_knows_key(key, self.binary), True)
        with open(self.binary, 'wb') as f:
            f.write(b'\x00' * (3 << 20))
        self.assertIs(self.m.mtx_binary_knows_key(key, self.binary), False)
        self.assertIsNone(self.m.mtx_binary_knows_key(key, os.path.join(self.dir, 'nope')))


if __name__ == '__main__':
    unittest.main()
