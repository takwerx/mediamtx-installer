"""The console adds the `hlsviewer` user to a box that has none (ops #2849, second change).

The first change gave a NEW Rocky 9 install the user. A Rocky 9 box installed before 2.1.29 (any 2.1.x)
still has none: Watch stops with "Viewer credential not loaded" and /watch/NAME answers 503 "Stream
unavailable". Update Now does not run the installer, so the console must make the user itself, when it
starts after the update. These tests run the console's start-up patch (`patch_startup_config`) on the
mediamtx.yml an older Rocky install wrote, and on the other files a customer can have:

  * old Rocky yml (no hlsviewer): the user is added, read only, random 16 character password, nothing else
    in the file changes, the file is valid YAML, and the console's own reader finds the sign-in
  * a box that has the user (any quoting), or whose operator set the password: nothing is written at all
  * a second start adds nothing and keeps the first password (rollback to an older console and forward)
  * upstream's indented list, an empty list `[]`, a flow list, no list, authMethod http: no damage
  * it is the SAME single write as the other start-up patches (MediaMTX ignores a second change within 1 s)
  * saving users from the console afterwards keeps the user

Run: python3 -I -m unittest discover -s tests -p 'test_editor_hlsviewer_ops2849.py' -v
     (needs flask, ruamel.yaml, psutil, requests)

Red on dev: add_hlsviewer_user does not exist, and a start-up patch never adds the user.
"""
import os
import re
import tempfile
import unittest
from unittest import mock

from ruamel.yaml import YAML

from test_console_password_hashing import load_editor

# What the Rocky 9 installer (2.1.28 and older) wrote: our user list at column 0, no hlsviewer.
OLD_ROCKY = """logLevel: info
api: yes
apiAddress: :9997
authMethod: internal
authInternalUsers:
# Internal FFmpeg - localhost only
- user: any
  ips: ["127.0.0.1", "::1"]
  permissions:
  - action: read
  - action: publish
  - action: api
  - action: metrics
  - action: pprof
# Installer user - publish and read
- user: "tester"
  pass: "SecretPass123"
  ips: []
  permissions:
  - action: publish
  - action: read
  - action: playback
# Public test stream - no auth, teststream only
- user: any
  pass: ''
  ips: []
  permissions:
  - action: read
    path: teststream

# Authentication via HTTP
authHTTPAddress:
paths:
  all_others:
"""

# Upstream's own file: entries indented by 2, comments inside the list.
UPSTREAM_INDENTED = """logLevel: info
authMethod: internal
authInternalUsers:
  # Default unprivileged user.
  - user: any
    pass:
    ips: []
    permissions:
      - action: publish
      - action: read
  # Localhost may do anything.
  - user: any
    pass:
    ips: ['127.0.0.1', '::1']
    permissions:
      - action: api

# Authentication via HTTP
authHTTPAddress:
paths:
  all_others:
"""

HAS_VIEWER = OLD_ROCKY.replace(
    '# Public test stream',
    '# HLS PLAYER\n- user: hlsviewer\n  pass: OperatorChose9\n  ips: []\n  permissions:\n  - action: read\n# Public test stream')

ENTRY = re.compile(r'(?m)^- user: hlsviewer\n  pass: (\S+)\n  ips: \[\]\n  permissions:\n  - action: read\n')
V = (1, 22, 1)


class EditorHlsViewer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix='mtx_hlsviewer_')
        cls.m = load_editor(cls._tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=self._tmp.name)
        self.path = os.path.join(self.dir, 'mediamtx.yml')
        p = mock.patch.object(self.m, 'backup_config_file', return_value=None)
        p.start()
        self.addCleanup(p.stop)

    def put(self, text):
        with open(self.path, 'w') as f:
            f.write(text)

    def read(self):
        with open(self.path) as f:
            return f.read()

    def start(self):
        self.m.patch_startup_config(self.path, version=V)
        return self.read()

    def users(self, text):
        return YAML(typ='safe').load(text)['authInternalUsers']

    # -- the fix: an old Rocky box gets the user -----------------------------------------------
    def test_an_old_rocky_box_gets_the_hls_viewer_user(self):
        self.put(OLD_ROCKY)
        new = self.start()
        m = ENTRY.search(new)
        self.assertIsNotNone(m, 'no read-only hlsviewer entry in:\n' + new)
        self.assertEqual(new.count('user: hlsviewer'), 1)
        self.assertRegex(m.group(1), r'^[A-Za-z0-9]{16}$')
        self.assertNotEqual(m.group(1), 'changeme')

    def test_it_is_a_valid_user_with_read_only(self):
        self.put(OLD_ROCKY)
        users = self.users(self.start())
        viewer = [u for u in users if u['user'] == 'hlsviewer']
        self.assertEqual(len(viewer), 1)
        self.assertEqual(viewer[0]['permissions'], [{'action': 'read'}])
        self.assertEqual(viewer[0]['ips'], [])
        self.assertEqual(len(users), 4, 'the three users the file had, and the viewer')

    def test_nothing_else_in_the_file_changes(self):
        import difflib
        self.put(OLD_ROCKY)
        new = self.start()
        pw = ENTRY.search(new).group(1)
        diff = list(difflib.unified_diff(OLD_ROCKY.splitlines(), new.splitlines(), lineterm='', n=0))
        added = [l[1:] for l in diff if l.startswith('+') and not l.startswith('+++')]
        removed = [l for l in diff if l.startswith('-') and not l.startswith('---')]
        self.assertEqual(removed, [], 'the start took a line out of the old file')
        # The entry, its label, and the rtspDemuxMpegts patch the same start makes on a current MediaMTX.
        self.assertEqual([l for l in added if l.strip() and 'rtspDemux' not in l and l != 'pathDefaults:'],
                         ['# HLS PLAYER', '- user: hlsviewer', '  pass: ' + pw, '  ips: []', '  permissions:', '  - action: read'])

    def test_the_entry_sits_in_the_user_list(self):
        self.put(OLD_ROCKY)
        new = self.start()
        users_block = new.split('\nauthInternalUsers:', 1)[1].split('\nauthHTTPAddress:', 1)[0]
        self.assertIn('- user: hlsviewer', users_block)

    def test_the_console_finds_the_sign_in_after_the_start(self):
        self.put(OLD_ROCKY)
        with open(self.m.CONFIG_FILE, 'w') as f:
            f.write(OLD_ROCKY)
        self.assertIsNone(self.m.get_hlsviewer_credential(), 'the bug: no sign-in on the old file')
        self.m.patch_startup_config(self.m.CONFIG_FILE, version=V)
        cred = self.m.get_hlsviewer_credential()
        self.assertEqual(cred['username'], 'hlsviewer')
        self.assertRegex(cred['password'], r'^[A-Za-z0-9]{16}$')

    def test_the_other_users_and_their_passwords_are_kept(self):
        self.put(OLD_ROCKY)
        users = {(u['user'], u.get('pass')): u for u in self.users(self.start())}
        self.assertIn(('tester', 'SecretPass123'), users)

    def test_the_password_is_not_printed_to_the_log(self):
        self.put(OLD_ROCKY)
        with mock.patch('builtins.print') as p:
            new = self.start()
        pw = ENTRY.search(new).group(1)
        self.assertTrue(p.called, 'the start says what it did')
        self.assertNotIn(pw, ' '.join(str(c) for c in p.call_args_list))

    # -- a box that has the user is not touched --------------------------------------------------
    def test_a_box_with_the_user_is_not_written_at_all(self):
        self.put(HAS_VIEWER)
        # The rtspDemux patch is out of the way: mediamtx too old for the key.
        before = os.stat(self.path)
        with mock.patch.object(self.m, 'write_config_text_atomic') as w:
            self.m.patch_startup_config(self.path, version=(1, 16, 3))
        w.assert_not_called()
        self.assertEqual(self.read(), HAS_VIEWER)
        self.assertEqual(before.st_mtime_ns, os.stat(self.path).st_mtime_ns)

    def test_the_operators_password_is_kept(self):
        self.put(HAS_VIEWER)
        self.assertIn('pass: OperatorChose9', self.start())

    def test_the_user_is_found_in_any_quoting_or_with_a_comment(self):
        for spelled in ('hlsviewer', '"hlsviewer"', "'hlsviewer'", 'hlsviewer   # my viewer'):
            with self.subTest(spelled=spelled):
                text = HAS_VIEWER.replace('user: hlsviewer', 'user: ' + spelled)
                self.assertEqual(self.m.add_hlsviewer_user(text), text)

    def test_a_user_with_a_longer_name_is_not_the_viewer(self):
        text = OLD_ROCKY.replace('"tester"', 'hlsviewer2')
        self.assertIn('- user: hlsviewer\n', self.m.add_hlsviewer_user(text))

    # -- a second start, rollback and forward ----------------------------------------------------
    def test_a_second_start_adds_nothing_and_keeps_the_password(self):
        self.put(OLD_ROCKY)
        first = self.start()
        with mock.patch.object(self.m, 'write_config_text_atomic') as w:
            self.m.patch_startup_config(self.path, version=V)
        w.assert_not_called()
        self.assertEqual(self.read(), first)

    def test_a_rolled_back_console_and_a_new_one_again_keep_one_user(self):
        """An older console ignores the entry and saves the file with it; the newer one finds it."""
        self.put(OLD_ROCKY)
        first = self.start()
        pw = ENTRY.search(first).group(1)
        # (the older console reads and writes the file; the user stays)
        self.put(first)
        second = self.start()
        self.assertEqual(second.count('user: hlsviewer'), 1)
        self.assertEqual(ENTRY.search(second).group(1), pw)

    def test_two_boxes_get_two_passwords(self):
        a = self.m.add_hlsviewer_user(OLD_ROCKY)
        b = self.m.add_hlsviewer_user(OLD_ROCKY)
        self.assertNotEqual(ENTRY.search(a).group(1), ENTRY.search(b).group(1))

    # -- other layouts: no damage -----------------------------------------------------------------
    def test_upstreams_indented_list_gets_an_indented_entry_and_stays_valid(self):
        self.put(UPSTREAM_INDENTED)
        new = self.start()
        users = self.users(new)
        self.assertEqual([u['user'] for u in users].count('hlsviewer'), 1)
        self.assertIn('\n  - user: hlsviewer\n    pass: ', new)
        self.assertEqual(len(users), 3)

    def test_an_empty_list_gets_the_entry(self):
        text = 'authMethod: internal\nauthInternalUsers: []\npaths:\n  all_others:\n'
        users = self.users(self.m.add_hlsviewer_user(text))
        self.assertEqual([u['user'] for u in users], ['hlsviewer'])

    def test_a_flow_list_is_left_alone(self):
        text = "authMethod: internal\nauthInternalUsers: [{user: any, pass: '', ips: [], permissions: [{action: read}]}]\npaths:\n"
        self.assertEqual(self.m.add_hlsviewer_user(text), text)

    def test_no_user_list_is_left_alone(self):
        text = 'logLevel: info\npaths:\n  all_others:\n'
        self.assertEqual(self.m.add_hlsviewer_user(text), text)

    def test_an_other_auth_method_is_left_alone(self):
        for method in ('http', 'jwt'):
            with self.subTest(method=method):
                text = OLD_ROCKY.replace('authMethod: internal', 'authMethod: ' + method)
                self.assertEqual(self.m.add_hlsviewer_user(text), text)

    def test_no_auth_method_line_means_the_default_internal(self):
        text = OLD_ROCKY.replace('authMethod: internal\n', '')
        self.assertIn('user: hlsviewer', self.m.add_hlsviewer_user(text))

    # -- one write, one reload --------------------------------------------------------------------
    def test_the_user_goes_in_the_same_single_write_as_the_other_start_up_patches(self):
        legacy = ('  ~^live/(.+)$:\n    runOnReady: ffmpeg -i rtsp://localhost:8554/live/$G1 -c copy -f rtsp\n'
                  '      rtsp://localhost:8554/$G1\n    runOnReadyRestart: true\n')
        self.put(OLD_ROCKY.replace('  all_others:\n', '  all_others:\n' + legacy))
        real_replace = os.replace
        calls = []
        with mock.patch.object(self.m.os, 'replace', side_effect=lambda s, d: (calls.append(d), real_replace(s, d))[1]):
            self.m.patch_startup_config(self.path, version=V)
        self.assertEqual(len(calls), 1, 'two writes within a second: MediaMTX ignores the second change')
        new = self.read()
        self.assertIn('user: hlsviewer', new)
        self.assertIn('rtspDemuxMpegts: true', new)
        self.assertNotIn('~^live/', new)

    def test_the_old_file_is_backed_up_first(self):
        self.put(OLD_ROCKY)
        with mock.patch.object(self.m, 'backup_config_file', return_value=None) as b:
            self.m.patch_startup_config(self.path, version=V)
        b.assert_called_once()

    def test_a_file_that_cannot_be_written_is_a_warning_not_a_crash_of_the_console(self):
        """The console start wraps the patch in try/except: the exception reaches it, nothing else happens."""
        self.put(OLD_ROCKY)
        with mock.patch.object(self.m, 'write_config_text_atomic', side_effect=PermissionError('no')):
            with self.assertRaises(PermissionError):
                self.m.patch_startup_config(self.path, version=V)
        self.assertEqual(self.read(), OLD_ROCKY)

    # -- saving users from the console keeps it ---------------------------------------------------
    def test_saving_the_config_from_the_console_keeps_the_user(self):
        with open(self.m.CONFIG_FILE, 'w') as f:
            f.write(OLD_ROCKY)
        self.m.patch_startup_config(self.m.CONFIG_FILE, version=V)
        config = self.m.load_config()
        self.m.save_config(config)
        with open(self.m.CONFIG_FILE) as f:
            saved = f.read()
        self.assertEqual(saved.count('hlsviewer'), 1)
        self.assertIsNotNone(self.m.get_hlsviewer_credential())


if __name__ == '__main__':
    unittest.main()
