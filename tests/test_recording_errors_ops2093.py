"""Recording delete and player page: error answers carry no error detail, and the player page
writes only the name that is on disk (ops #2093, code-scan alerts 209 and 143).

What these tests hold:
  * delete: 200 and the file is gone for a real recording (also in a subfolder), 404 for a name
    that is not there, and a 500 whose body has no exception text (the detail goes to the log);
  * player page: a 500 whose body has no exception text; the page is text/html and its title and
    playlist URL come from the name in the folder listing.

Run: python3 -m pytest tests/test_recording_errors_ops2093.py -q   (needs flask, ruamel.yaml, psutil, requests)
"""
import contextlib
import io
import os
import sys
import unittest
from unittest import mock
from urllib.parse import quote

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_recording_playback_ops2093 import PlaybackCase, video_src  # noqa: E402

SECRET_DETAIL = '/secret/detail/ops2093-traceback-text'


class DeleteRecording(PlaybackCase):
    def test_delete_a_real_recording_is_200_and_the_file_is_gone(self):
        c = self.client('admin')
        for name, folder in (('clip1.ts', ''), ('alpha_2026-12-11_08-00-00-000000.ts', 'teams'),
                             ('cam one [Alpha] (north) 2026.12.11.mp4', '')):
            with self.subTest(name=name):
                path = os.path.join(self.mod.RECORDINGS_DIR, folder, name)
                self.assertTrue(os.path.exists(path))
                r = c.post('/api/recordings/delete/' + quote(name, safe=''))
                self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
                self.assertEqual(r.get_json(), {'success': True})
                self.assertFalse(os.path.exists(path))

    def test_delete_a_missing_recording_is_404(self):
        r = self.client('admin').post('/api/recordings/delete/nothere.ts')
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.get_json(), {'success': False, 'error': 'File not found'})

    def test_delete_error_answer_has_no_exception_text(self):
        out = io.StringIO()
        with mock.patch('os.remove', side_effect=PermissionError(13, 'Permission denied', SECRET_DETAIL)), \
                contextlib.redirect_stdout(out):
            r = self.client('admin').post('/api/recordings/delete/clip1.ts')
        body = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 500)
        self.assertNotIn(SECRET_DETAIL, body)
        self.assertNotIn('Permission denied', body)
        self.assertFalse(r.get_json()['success'])
        self.assertTrue(r.get_json()['error'])
        # the detail is still in the log for the operator
        self.assertIn(SECRET_DETAIL, out.getvalue())

    def test_delete_is_admin_only(self):
        r = self.client('viewer').post('/api/recordings/delete/clip1.ts')
        self.assertEqual(r.status_code, 403)
        self.assertTrue(os.path.exists(os.path.join(self.mod.RECORDINGS_DIR, 'clip1.ts')))


class PlayerPage(PlaybackCase):
    def test_player_error_answer_has_no_exception_text(self):
        out = io.StringIO()
        with mock.patch.object(self.mod, 'js_string', side_effect=RuntimeError(SECRET_DETAIL)), \
                contextlib.redirect_stdout(out):
            r = self.client('admin').get('/api/recordings/play/clip1.ts')
        self.assertEqual(r.status_code, 500)
        self.assertNotIn(SECRET_DETAIL, r.get_data(as_text=True))
        self.assertIn(SECRET_DETAIL, out.getvalue())

    def test_player_page_uses_the_name_from_the_folder_listing(self):
        # os.walk lists the file; the page must be built from that listed entry.
        listed = 'cam one [Alpha] (north) 2026.12.11.mp4'
        # The Recordings tab is an admin tab (ops #2819).
        for role in ('admin',):
            with self.subTest(role=role):
                r = self.client(role).get('/api/recordings/play/' + quote(listed, safe=''))
                self.assertEqual(r.status_code, 200)
                self.assertTrue(r.mimetype == 'text/html')
                text = r.get_data(as_text=True)
                self.assertIn('<title>cam one [Alpha] (north) 2026.12.11.mp4</title>', text)
                self.assertIn('/' + quote(listed, safe='') + '/index.m3u8', video_src(text))

    def test_find_recording_returns_the_listed_entry(self):
        listed = 'clip1.ts'
        entry = ''.join(['clip', '1.ts'])  # a different str object with the same text
        with mock.patch('os.walk', return_value=[(self.mod.RECORDINGS_DIR, [], [entry])]):
            with mock.patch('os.path.join', side_effect=lambda a, b: (a, b)):
                root, got = self.mod.find_recording(listed)
        self.assertIs(got, entry)


if __name__ == '__main__':
    unittest.main()
