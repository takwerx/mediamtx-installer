"""The editor's start-up patches write mediamtx.yml through a temp file and a rename (ops #2635).

Why: on a MediaMTX 1.22.1 deploy a reload ran in the first second after start and read a mediamtx.yml
that the editor was still writing (it removed the legacy live/ block, then added pathDefaults, two
writes in one second). MediaMTX loaded defaults, so every publish on an unnamed path got 400
"path is not configured" until a later reload. MediaMTX watches the folder and ignores a change that
comes within 1 second of its last reload (confwatcher.go, v1.22.1), so two writes back to back can
also leave it on the config from before the second one.

Run: python3 -I -m pytest tests/test_startup_atomic_write_ops2635.py -q   (needs flask, ruamel.yaml, psutil, requests)

Red on the editor before this change: the readers see an empty or half file, and the two patches write twice.
"""
import os
import stat
import tempfile
import threading
import unittest
from unittest import mock

from test_console_password_hashing import load_editor

LEGACY = ('  ~^live/(.+)$:\n    runOnReady: ffmpeg -i rtsp://localhost:8554/live/$G1 -c copy -f rtsp\n'
          '      rtsp://localhost:8554/$G1\n    runOnReadyRestart: true\n')
BASE_YML = 'logLevel: info\napi: yes\n' + ('# padding line so the file is not tiny\n' * 2000) + 'pathDefaults:\n  record: no\npaths:\n' + LEGACY + '  cam1:\n    source: publisher\n'
V = (1, 22, 1)


class StartupAtomicWriteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix='mtx_atomic_')
        cls.m = load_editor(cls._tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=self._tmp.name)
        self.path = os.path.join(self.dir, 'mediamtx.yml')
        with open(self.path, 'w') as f:
            f.write(BASE_YML)
        p = mock.patch.object(self.m, 'backup_config_file', return_value=None)
        p.start()
        self.addCleanup(p.stop)

    def read(self, path=None):
        with open(path or self.path) as f:
            return f.read()

    def run_old_two_step(self):
        """What a restart did before: two patches. Works on the editor before and after the change."""
        self.m.patch_legacy_live_path(self.path)
        self.m.patch_rtsp_demux_default(self.path, version=V)

    def expected(self):
        mid, _ = self.m.strip_legacy_live_path(BASE_YML)
        return mid, self.m.add_rtsp_demux_default(mid, V)

    # -- the bug: a reader must never see half a file ------------------------------------------
    def test_a_reader_never_sees_an_empty_or_half_written_file(self):
        mid, new = self.expected()
        allowed = {BASE_YML, mid, new}
        seen_bad = []
        stop = threading.Event()

        def reader():
            while not stop.is_set():
                try:
                    text = self.read()
                except OSError:
                    continue
                if text not in allowed:
                    seen_bad.append(len(text))

        # Many rounds, a big file: an in-place write is caught empty or part way many times over.
        big = BASE_YML + ('# more padding\n' * 60000)
        mid_big, _ = self.m.strip_legacy_live_path(big)
        allowed.update({big, mid_big, self.m.add_rtsp_demux_default(mid_big, V)})
        t = threading.Thread(target=reader)
        t.start()
        try:
            for _ in range(40):
                put = self.path + '.reset'          # the test resets the file by a rename too, so
                with open(put, 'w') as f:           # only the code under test can show a half file
                    f.write(big)
                os.replace(put, self.path)
                self.run_old_two_step()
        finally:
            stop.set()
            t.join()
        self.assertEqual(seen_bad, [], 'a reader saw a file that was never a whole config (sizes: %s)' % seen_bad[:5])

    def test_the_old_file_is_whole_right_up_to_the_rename(self):
        """Deterministic: when the new text is on disk but not yet renamed, mediamtx.yml is still the old one."""
        snap = []
        real_replace = os.replace

        def spy(src, dst):
            snap.append(self.read(dst))
            return real_replace(src, dst)

        with mock.patch.object(self.m.os, 'replace', side_effect=spy):
            self.m.write_config_text_atomic('new: text\n', self.path)
        self.assertEqual(snap, [BASE_YML])
        self.assertEqual(self.read(), 'new: text\n')

    # -- one write, one reload ------------------------------------------------------------------
    def test_both_start_up_patches_make_one_write(self):
        _, new = self.expected()
        real_replace = os.replace
        calls = []
        with mock.patch.object(self.m.os, 'replace', side_effect=lambda s, d: (calls.append(d), real_replace(s, d))[1]):
            self.m.patch_startup_config(self.path, version=V)
        self.assertEqual(len(calls), 1, 'two writes within a second: MediaMTX ignores the second change')
        self.assertEqual(self.read(), new)

    def test_the_one_write_gives_the_same_file_as_the_two_patches(self):
        _, new = self.expected()
        self.m.patch_startup_config(self.path, version=V)
        one = self.read()
        with open(self.path, 'w') as f:
            f.write(BASE_YML)
        self.run_old_two_step()
        self.assertEqual(one, self.read())
        self.assertEqual(one, new)

    def test_nothing_to_patch_means_no_write_at_all(self):
        _, new = self.expected()
        with open(self.path, 'w') as f:
            f.write(new)
        before = os.stat(self.path)
        with mock.patch.object(self.m, 'write_config_text_atomic') as w:
            self.m.patch_startup_config(self.path, version=V)
        w.assert_not_called()
        after = os.stat(self.path)
        self.assertEqual((before.st_ino, before.st_mtime_ns), (after.st_ino, after.st_mtime_ns))

    def test_an_old_mediamtx_still_loses_only_the_legacy_block(self):
        mid, _ = self.expected()
        self.m.patch_startup_config(self.path, version=(1, 16, 3))   # refuses rtspDemuxMpegts
        self.assertEqual(self.read(), mid)
        self.assertNotIn('rtspDemuxMpegts', self.read())

    def test_an_operators_live_path_stays(self):
        text = 'pathDefaults:\n  record: no\npaths:\n  ~^live/(.+)$:\n    runOnReady: python3 /opt/mine.py\n'
        with open(self.path, 'w') as f:
            f.write(text)
        self.m.patch_startup_config(self.path, version=(1, 16, 3))
        self.assertEqual(self.read(), text)

    # -- what the rename must keep ---------------------------------------------------------------
    def test_mode_is_kept(self):
        os.chmod(self.path, 0o640)
        self.m.patch_startup_config(self.path, version=V)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o640)

    def test_a_symlinked_config_stays_a_symlink(self):
        real = os.path.join(self.dir, 'real.yml')
        os.rename(self.path, real)
        os.symlink(real, self.path)
        self.m.patch_startup_config(self.path, version=V)
        self.assertTrue(os.path.islink(self.path))
        self.assertIn('rtspDemuxMpegts: true', self.read(real))

    def test_no_temp_file_is_left_behind(self):
        self.m.patch_startup_config(self.path, version=V)
        self.assertEqual(os.listdir(self.dir), ['mediamtx.yml'])

    def test_the_temp_file_has_another_name_than_the_config(self):
        """MediaMTX reloads on a write or create of the config's own name only."""
        names = []
        real_replace = os.replace

        def spy(src, dst):
            names.append((os.path.basename(src), os.path.basename(dst), os.path.dirname(src) == os.path.dirname(dst)))
            return real_replace(src, dst)

        with mock.patch.object(self.m.os, 'replace', side_effect=spy):
            self.m.write_config_text_atomic('a: b\n', self.path)
        (src, dst, same_dir), = names
        self.assertNotEqual(src, dst)
        self.assertTrue(same_dir, 'the rename must stay in one folder (no cross-device copy)')

    # -- when the rename cannot work, the old way still saves the config --------------------------
    @unittest.skipIf(os.geteuid() == 0, 'root can write to a read-only folder')
    def test_a_folder_we_cannot_write_in_falls_back_to_writing_in_place(self):
        os.chmod(self.dir, 0o555)
        self.addCleanup(os.chmod, self.dir, 0o755)
        how = self.m.write_config_text_atomic('a: b\n', self.path)
        self.assertEqual(how, 'in place')
        self.assertEqual(self.read(), 'a: b\n')

    def test_a_refused_rename_falls_back_and_leaves_no_temp_file(self):
        with mock.patch.object(self.m.os, 'replace', side_effect=OSError(16, 'Device or resource busy')):
            how = self.m.write_config_text_atomic('a: b\n', self.path)
        self.assertEqual(how, 'in place')
        self.assertEqual(self.read(), 'a: b\n')
        self.assertEqual(os.listdir(self.dir), ['mediamtx.yml'])

    # -- the start-up block calls the combined patch -----------------------------------------------
    def test_start_up_runs_the_combined_patch_once(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'config-editor', 'mediamtx_config_editor.py')) as f:
            src = f.read()
        main = src[src.rindex("if __name__ == '__main__':"):]
        self.assertEqual(main.count('patch_startup_config()'), 1)
        self.assertNotIn('patch_legacy_live_path()', main)
        self.assertNotIn('patch_rtsp_demux_default()', main)
        self.assertNotIn("open(CONFIG_FILE, 'w')", main, 'a start-up patch writes mediamtx.yml in place again')


if __name__ == '__main__':
    unittest.main()
