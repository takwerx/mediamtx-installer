"""MP4 download of one recording must work when two requests arrive in the same second (ops #2098).

Found in the box tests for ops #2093, on v2.1.24, v2.1.26 and dev. The temp file for the conversion was
named from the clock to the second (`/tmp/convert_<date>_<name>.mp4`) and ffmpeg ran without `-y`.
A double click on MP4, or two users taking the same recording at once, hit the first request's file:
ffmpeg stopped with "already exists. Overwrite? [y/N] Not overwriting - exiting" and the user got
HTTP 500 "Conversion failed" (4 downloads with no pause on a home box: 200, 500, 200, 500).

The old cleanup ran in a callback after the response was sent. On the Ubuntu 22.04 box it did remove the
file (0 files left after 4 sequential downloads), so a leak on every download is NOT proven on a real
server. The fix does not depend on that callback: it removes the file name as soon as ffmpeg is done.
The tests check that no temp file stays on disk.

Two tests: one with a stand-in ffmpeg that refuses to overwrite a file exactly as the real one does
(always runs), and one with the real ffmpeg when the machine has it.

Run: python3 -I -m pytest tests/test_mp4_download_same_second_ops2098.py -q   (needs flask, ruamel.yaml, psutil)
"""
import glob
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_download_pins import EditorTestCase  # noqa: E402

FIXED_NOW = datetime(2026, 12, 11, 9, 0, 0)


class _FrozenDatetime(datetime):
    """The clock stands still, so every request lands in the same second."""
    @classmethod
    def now(cls, tz=None):
        return FIXED_NOW


def fake_ffmpeg(args, **kwargs):
    """Acts like ffmpeg for `-i IN -c copy -f mp4 ... OUT`: without -y it will not touch an existing OUT."""
    out = args[-1]
    if os.path.exists(out) and '-y' not in args:
        err = ('File \'%s\' already exists. Overwrite? [y/N] Not overwriting - exiting\n' % out).encode()
        return subprocess.CompletedProcess(args, 1, b'', err)
    with open(out, 'wb') as f:
        f.write(b'fake-mp4-for-' + os.path.basename(args[args.index('-i') + 1]).encode())
    return subprocess.CompletedProcess(args, 0, b'', b'')


class Mp4SameSecondBase(EditorTestCase):
    def setUp(self):
        super().setUp()
        self.rec_dir = os.path.join(self._tmp.name, 'recordings')
        os.makedirs(os.path.join(self.rec_dir, 'cam1'))
        self.mod.RECORDINGS_DIR = self.rec_dir
        self.name = '2026-12-11_09-00-00-000000.ts'
        # Temp files go to a folder of our own, so a leftover is easy to see.
        self.tmp_out = tempfile.mkdtemp(prefix='mp4-test-', dir=self._tmp.name)
        patcher = mock.patch.object(tempfile, 'tempdir', self.tmp_out)
        patcher.start()
        self.addCleanup(patcher.stop)

    def left_over(self):
        return glob.glob(os.path.join(self.tmp_out, '*')) + glob.glob('/tmp/convert_*' + self.name.replace('.ts', '.mp4'))


class SameSecondFakeFfmpeg(Mp4SameSecondBase):
    def setUp(self):
        super().setUp()
        with open(os.path.join(self.rec_dir, 'cam1', self.name), 'wb') as f:
            f.write(b'ts-data')

    def test_two_downloads_in_the_same_second_both_get_an_mp4(self):
        url = '/api/recordings/convert-mp4/' + self.name
        with mock.patch.object(self.mod, 'datetime', _FrozenDatetime), \
                mock.patch.object(self.mod.subprocess, 'run', side_effect=fake_ffmpeg):
            first = self.client.get(url)    # not closed: the first user is still downloading
            second = self.client.get(url)
            for label, resp in (('first', first), ('second', second)):
                with self.subTest(request=label):
                    self.assertEqual(resp.status_code, 200, resp.get_data()[:300])
                    self.assertEqual(resp.data, b'fake-mp4-for-' + self.name.encode())
                    self.assertIn(self.name.replace('.ts', '.mp4'), resp.headers.get('Content-Disposition', ''))
                    self.assertEqual(resp.mimetype, 'video/mp4')
            self.assertEqual(self.left_over(), [], 'no temp file stays on disk once the answer is built')
            first.close()
            second.close()

    def test_a_failed_conversion_leaves_no_temp_file(self):
        def failing(args, **kwargs):
            return subprocess.CompletedProcess(args, 1, b'', b'boom')
        with mock.patch.object(self.mod.subprocess, 'run', side_effect=failing):
            resp = self.client.get('/api/recordings/convert-mp4/' + self.name)
        self.assertEqual(resp.status_code, 500)
        self.assertIn('Conversion failed', resp.get_data(as_text=True))
        self.assertEqual(self.left_over(), [])

    def test_a_timeout_answers_500_and_leaves_no_temp_file(self):
        def slow(args, **kwargs):
            raise subprocess.TimeoutExpired(args, 300)
        with mock.patch.object(self.mod.subprocess, 'run', side_effect=slow):
            resp = self.client.get('/api/recordings/convert-mp4/' + self.name)
        self.assertEqual(resp.status_code, 500)
        self.assertIn('timed out', resp.get_data(as_text=True))
        self.assertEqual(self.left_over(), [])

    def test_a_missing_recording_is_still_404(self):
        resp = self.client.get('/api/recordings/convert-mp4/nope.ts')
        self.assertEqual(resp.status_code, 404)


@unittest.skipUnless(shutil.which('ffmpeg'), 'ffmpeg is not installed on this machine')
class SameSecondRealFfmpeg(Mp4SameSecondBase):
    def setUp(self):
        super().setUp()
        made = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc=size=64x64:rate=10',
                               '-t', '1', '-c:v', 'mpeg2video', '-f', 'mpegts',
                               os.path.join(self.rec_dir, 'cam1', self.name)], capture_output=True)
        self.assertEqual(made.returncode, 0, made.stderr.decode())

    def test_real_ffmpeg_two_downloads_in_the_same_second(self):
        url = '/api/recordings/convert-mp4/' + self.name
        with mock.patch.object(self.mod, 'datetime', _FrozenDatetime):
            first = self.client.get(url)
            second = self.client.get(url)
            for label, resp in (('first', first), ('second', second)):
                with self.subTest(request=label):
                    self.assertEqual(resp.status_code, 200, resp.get_data()[:300])
                    self.assertEqual(resp.data[4:8], b'ftyp', 'the body is an MP4 file')
            self.assertEqual(self.left_over(), [], 'no temp file stays on disk once the answer is built')
            first.close()
            second.close()


if __name__ == '__main__':
    unittest.main()
