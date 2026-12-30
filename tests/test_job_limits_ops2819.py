"""Limits on the jobs the editor starts for the recordings and the log page (ops #2819).

What these tests hold:
  * MP4 download: MP4_CONVERT_MAX conversions run at one time; the next request gets a plain
    "wait" answer and no ffmpeg; a conversion that ends (good or bad) gives its place back;
  * recording playback: the playback files are served only for a session the player page made,
    and only for the recording of that session; HLS_SESSION_MAX sessions are kept; a session that
    nothing used for HLS_SESSION_IDLE_SECONDS is removed with its folder; HLS_CONVERT_MAX playback
    conversions run at one time and each one has a time limit;
  * live log view: LOG_STREAM_MAX views are open at one time; the next one gets one line that says
    so and starts no journalctl; a view that closes gives its place back.

Run: python3 -m pytest tests/test_job_limits_ops2819.py -q   (needs flask, ruamel.yaml, psutil, requests)
Run against another editor file:
     MTX_EDITOR_UNDER_TEST=/path/to/mediamtx_config_editor.py python3 -m pytest tests/test_job_limits_ops2819.py -q

No real ffmpeg or journalctl runs: stand-ins take their place.
"""
import os
import subprocess
import sys
import time
import unittest
import uuid
from urllib.parse import quote

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_download_pins  # noqa: E402
import test_recording_playback_ops2093 as playback  # noqa: E402

if os.environ.get('MTX_EDITOR_UNDER_TEST'):
    test_download_pins.EDITOR = os.environ['MTX_EDITOR_UNDER_TEST']


def free_places(semaphore):
    """How many places a semaphore has free now."""
    taken = 0
    while semaphore.acquire(blocking=False):
        taken += 1
    for _ in range(taken):
        semaphore.release()
    return taken


class JobCase(playback.PlaybackCase):
    def setUp(self):
        super().setUp()
        self.runs = []          # (command, keyword arguments) of each subprocess.run
        self.mp4_result = 0     # return code of the MP4 stand-in, or an exception to raise

        def fake_run(cmd, *args, **kwargs):
            self.runs.append((list(cmd), dict(kwargs)))
            if cmd and cmd[0] == 'ffmpeg' and str(cmd[-1]).endswith('index.m3u8'):
                folder = os.path.dirname(cmd[-1])
                for seg in playback.SEGMENTS:
                    with open(os.path.join(folder, seg), 'wb') as f:
                        f.write(b'G' + seg.encode())
                with open(cmd[-1], 'w') as f:
                    f.write(playback.PLAYLIST)
                return subprocess.CompletedProcess(cmd, 0, stdout=b'', stderr=b'')
            if isinstance(self.mp4_result, BaseException):
                raise self.mp4_result
            if self.mp4_result == 0:
                with open(cmd[-1], 'wb') as f:
                    f.write(b'mp4 data')
            return subprocess.CompletedProcess(cmd, self.mp4_result, stdout=b'', stderr=b'stand-in said no')
        self.patch('subprocess.run', side_effect=fake_run)
        self.patch('time.sleep', new=lambda seconds: None)
        self.admin = self.client('admin')

    def ffmpeg_runs(self):
        return [cmd for cmd, _ in self.runs if cmd and cmd[0] == 'ffmpeg']

    def play_page(self, name='clip1.ts'):
        """Open the player page; return (session id, playlist URL). The playlist is not asked for."""
        page = self.admin.get('/api/recordings/play/' + quote(name, safe=''))
        self.assertEqual(page.status_code, 200, page.get_data(as_text=True)[:200])
        src = playback.video_src(page.get_data(as_text=True))
        return src.split('/')[4], src

    def get(self, url):
        r = self.admin.get(url)
        got = (r.status_code, r.get_data())
        r.close()
        return got


class Mp4DownloadLimit(JobCase):
    URL = '/api/recordings/convert-mp4/clip1.ts'

    def take_every_place(self):
        slots = self.mod.MP4_CONVERT_SLOTS
        for _ in range(self.mod.MP4_CONVERT_MAX):
            self.assertTrue(slots.acquire(blocking=False))
            self.addCleanup(slots.release)

    def leftover_files(self):
        return [n for n in os.listdir(self.temp) if n.startswith('convert_')]

    def test_one_download_works_and_gives_its_place_back(self):
        for _ in range(self.mod.MP4_CONVERT_MAX + 2):
            r = self.admin.get(self.URL)
            self.assertEqual(r.status_code, 200, r.get_data(as_text=True)[:200])
            self.assertEqual(r.mimetype, 'video/mp4')
            self.assertEqual(r.get_data(), b'mp4 data')
            self.assertIn('clip1.mp4', r.headers.get('Content-Disposition', ''))
            r.close()
        self.assertEqual(free_places(self.mod.MP4_CONVERT_SLOTS), self.mod.MP4_CONVERT_MAX)
        self.assertEqual(self.leftover_files(), [])

    def test_when_every_place_is_taken_the_next_request_waits_and_starts_nothing(self):
        self.take_every_place()
        r = self.admin.get(self.URL)
        self.assertEqual(r.status_code, 429, r.get_data(as_text=True)[:200])
        self.assertEqual(r.get_json(), {'error': self.mod.MP4_CONVERT_BUSY_ERROR})
        self.assertEqual(self.runs, [], 'ffmpeg was started with no place free')
        self.assertEqual(self.leftover_files(), [])
        # one place free again: the download works
        self.mod.MP4_CONVERT_SLOTS.release()
        self.addCleanup(self.mod.MP4_CONVERT_SLOTS.acquire, False)
        status, body = self.get(self.URL)
        self.assertEqual((status, body), (200, b'mp4 data'))

    def test_a_conversion_that_fails_gives_its_place_back(self):
        for result, want in ((1, 'Conversion failed'),
                             (subprocess.TimeoutExpired('ffmpeg', 300), 'Conversion timed out (file too large)'),
                             (OSError('stand-in broke'), 'stand-in broke')):
            with self.subTest(result=repr(result)):
                self.mp4_result = result
                r = self.admin.get(self.URL)
                self.assertEqual(r.status_code, 500)
                self.assertEqual(r.get_json()['error'], want)
                self.assertEqual(free_places(self.mod.MP4_CONVERT_SLOTS), self.mod.MP4_CONVERT_MAX)
                self.assertEqual(self.leftover_files(), [])

    def test_a_name_that_is_not_a_recording_gives_its_place_back(self):
        r = self.admin.get('/api/recordings/convert-mp4/nope.ts')
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.get_json(), {'error': 'File not found'})
        self.assertEqual(self.runs, [])
        self.assertEqual(free_places(self.mod.MP4_CONVERT_SLOTS), self.mod.MP4_CONVERT_MAX)


class PlaybackSessions(JobCase):
    def test_playback_files_are_only_for_a_session_the_player_page_made(self):
        session_id = str(uuid.uuid4())
        for tail in ('index.m3u8', 'index0.ts'):
            with self.subTest(tail=tail):
                status, body = self.get(f'/api/recordings/hls/{session_id}/clip1.ts/{tail}')
                self.assertEqual((status, body), (404, b'File not found'))
        self.assertEqual(os.listdir(self.temp), [], 'a folder was made for a session the page did not make')
        self.assertEqual(self.runs, [], 'ffmpeg was started for a session the page did not make')

    def test_a_session_plays_only_its_own_recording(self):
        session_id, src = self.play_page('clip1.ts')
        other = quote('alpha_2026-12-11_08-00-00-000000.ts', safe='')
        status, body = self.get(f'/api/recordings/hls/{session_id}/{other}/index.m3u8')
        self.assertEqual((status, body), (404, b'File not found'))
        self.assertEqual(self.runs, [])
        # ... and its own recording plays
        status, body = self.get(src)
        self.assertEqual((status, body.decode()), (200, playback.PLAYLIST))
        self.assertEqual(len(self.ffmpeg_runs()), 1)

    def test_a_session_from_before_an_editor_restart_is_not_known(self):
        _, src = self.play_page()
        self.mod.HLS_SESSIONS.clear()
        self.assertEqual(self.get(src), (404, b'File not found'))
        self.assertEqual(self.runs, [])

    def test_only_the_newest_sessions_are_kept(self):
        made = []
        for _ in range(self.mod.HLS_SESSION_MAX + 3):
            session_id, src = self.play_page()
            self.assertEqual(self.get(src)[0], 200)
            made.append((session_id, src))
            self.assertLessEqual(len(self.mod.HLS_SESSIONS), self.mod.HLS_SESSION_MAX)
        kept = made[-self.mod.HLS_SESSION_MAX:]
        self.assertEqual(sorted(self.mod.HLS_SESSIONS), sorted(sid for sid, _ in kept))
        self.assertEqual(sorted(os.listdir(self.temp)), sorted('mediamtx_hls_' + sid for sid, _ in kept))
        for session_id, src in made[:3]:
            self.assertEqual(self.get(src), (404, b'File not found'), 'a removed session was served')
        before = len(self.ffmpeg_runs())
        for session_id, src in kept:
            self.assertEqual(self.get(src.rsplit('/', 1)[0] + '/index3.ts'), (200, b'Gindex3.ts'))
        self.assertEqual(len(self.ffmpeg_runs()), before)

    def test_the_session_that_was_used_last_stays(self):
        first, first_src = self.play_page()
        self.assertEqual(self.get(first_src)[0], 200)
        others = []
        for _ in range(self.mod.HLS_SESSION_MAX - 1):
            session_id, src = self.play_page()
            self.assertEqual(self.get(src)[0], 200)
            others.append(session_id)
        # Put the clock of each session in a known order: the first one was used last.
        for age, session_id in enumerate([first] + others[::-1]):
            self.mod.HLS_SESSIONS[session_id]['used'] = time.time() - age
        self.play_page()
        self.assertIn(first, self.mod.HLS_SESSIONS)
        self.assertNotIn(others[0], self.mod.HLS_SESSIONS)
        self.assertFalse(os.path.exists(self.session_folder(others[0])))
        self.assertTrue(os.path.isdir(self.session_folder(first)))

    def test_a_session_nothing_used_for_a_long_time_is_removed(self):
        old, old_src = self.play_page()
        self.assertEqual(self.get(old_src)[0], 200)
        young, young_src = self.play_page()
        self.assertEqual(self.get(young_src)[0], 200)
        self.mod.HLS_SESSIONS[old]['used'] -= self.mod.HLS_SESSION_IDLE_SECONDS + 5
        self.mod.HLS_SESSIONS[young]['used'] -= self.mod.HLS_SESSION_IDLE_SECONDS - 60
        self.play_page()
        self.assertNotIn(old, self.mod.HLS_SESSIONS)
        self.assertFalse(os.path.exists(self.session_folder(old)), 'the folder of the old session is still there')
        self.assertEqual(self.get(old_src), (404, b'File not found'))
        self.assertIn(young, self.mod.HLS_SESSIONS)
        self.assertEqual(self.get(young_src)[0], 200)

    def test_a_session_whose_conversion_runs_is_not_removed(self):
        busy, _ = self.play_page()
        os.makedirs(self.session_folder(busy))
        self.mod.HLS_SESSIONS[busy]['busy'] = True
        self.mod.HLS_SESSIONS[busy]['used'] -= self.mod.HLS_SESSION_IDLE_SECONDS + 5
        for _ in range(self.mod.HLS_SESSION_MAX + 1):
            self.play_page()
        self.assertIn(busy, self.mod.HLS_SESSIONS)
        self.assertTrue(os.path.isdir(self.session_folder(busy)))
        self.assertLessEqual(len(self.mod.HLS_SESSIONS), self.mod.HLS_SESSION_MAX + 1)

    def test_old_folders_from_an_earlier_run_are_removed_and_nothing_else(self):
        long_ago = time.time() - self.mod.HLS_SESSION_IDLE_SECONDS - 60
        old = os.path.join(self.temp, 'mediamtx_hls_' + str(uuid.uuid4()))
        new = os.path.join(self.temp, 'mediamtx_hls_' + str(uuid.uuid4()))
        other_name = os.path.join(self.temp, 'mediamtx_hls_notes')
        other_folder = os.path.join(self.temp, 'someone-else')
        elsewhere = os.path.join(self._tmp.name, 'elsewhere')
        link = os.path.join(self.temp, 'mediamtx_hls_' + str(uuid.uuid4()))
        for folder in (old, new, other_name, other_folder, elsewhere):
            os.makedirs(folder)
            with open(os.path.join(folder, 'index0.ts'), 'w') as f:
                f.write('x')
        os.symlink(elsewhere, link)
        for folder in (old, other_name, other_folder, elsewhere):
            os.utime(folder, (long_ago, long_ago))
        os.utime(link, (long_ago, long_ago), follow_symlinks=False)
        self.play_page()
        self.assertFalse(os.path.exists(old), 'an old playback folder was left')
        self.assertTrue(os.path.isdir(new), 'a new playback folder was removed')
        self.assertTrue(os.path.isdir(other_name))
        self.assertTrue(os.path.isdir(other_folder))
        self.assertTrue(os.path.exists(os.path.join(elsewhere, 'index0.ts')), 'a link was followed')


class PlaybackConversions(JobCase):
    def test_the_conversion_has_a_time_limit(self):
        _, src = self.play_page()
        self.assertEqual(self.get(src)[0], 200)
        cmd, kwargs = self.runs[-1]
        self.assertEqual(cmd[0], 'ffmpeg')
        self.assertEqual(kwargs.get('timeout'), self.mod.HLS_CONVERT_TIMEOUT)
        self.assertGreater(self.mod.HLS_CONVERT_TIMEOUT, 0)

    def test_a_conversion_that_ends_frees_its_place(self):
        for _ in range(self.mod.HLS_CONVERT_MAX + 2):
            session_id, src = self.play_page()
            self.assertEqual(self.get(src)[0], 200)
            self.assertFalse(self.mod.HLS_SESSIONS[session_id]['busy'])
        self.assertEqual(len(self.ffmpeg_runs()), self.mod.HLS_CONVERT_MAX + 2)

    def test_a_conversion_that_hits_the_time_limit_frees_its_place(self):
        session_id, src = self.play_page()

        def too_long(cmd, *args, **kwargs):
            raise subprocess.TimeoutExpired(cmd, kwargs.get('timeout'))
        self.patch('subprocess.run', side_effect=too_long)
        status, _ = self.get(src)
        self.assertEqual(status, 404)
        self.assertFalse(self.mod.HLS_SESSIONS[session_id]['busy'])

    def test_when_every_place_is_taken_the_next_playback_waits_and_starts_nothing(self):
        busy = [self.play_page()[0] for _ in range(self.mod.HLS_CONVERT_MAX)]
        for session_id in busy:
            self.mod.HLS_SESSIONS[session_id]['busy'] = True
        _, src = self.play_page()
        status, body = self.get(src)
        self.assertEqual((status, body.decode()), (503, self.mod.HLS_CONVERT_BUSY_ERROR))
        self.assertEqual(self.runs, [], 'ffmpeg was started with no place free')
        # one conversion ends: the same playback starts
        self.mod.hls_convert_end(busy[0])
        status, body = self.get(src)
        self.assertEqual((status, body.decode()), (200, playback.PLAYLIST))
        self.assertEqual(len(self.ffmpeg_runs()), 1)

    def test_a_session_whose_conversion_runs_starts_no_second_one(self):
        session_id, src = self.play_page()
        self.mod.HLS_SESSIONS[session_id]['busy'] = True
        status, body = self.get(src)
        self.assertEqual((status, body), (404, b'File not ready'))
        self.assertEqual(self.runs, [])

    def test_the_limits_fit_together(self):
        self.assertGreaterEqual(self.mod.HLS_CONVERT_MAX, 1)
        self.assertGreater(self.mod.HLS_SESSION_MAX, self.mod.HLS_CONVERT_MAX)
        self.assertGreaterEqual(self.mod.HLS_SESSION_IDLE_SECONDS, 10 * 60)
        self.assertGreaterEqual(self.mod.MP4_CONVERT_MAX, 1)
        self.assertGreaterEqual(self.mod.LOG_STREAM_MAX, 2)


class FakeJournal:
    """journalctl stand-in with real pipes (the log route waits on them with select)."""

    def __init__(self, case):
        self.terminated = 0
        self._write_ends = []
        self.stdout = self._pipe(case)
        self.stderr = self._pipe(case)

    def _pipe(self, case):
        read_fd, write_fd = os.pipe()
        reader = os.fdopen(read_fd, 'r')
        case.addCleanup(reader.close)
        case.addCleanup(os.close, write_fd)
        self._write_ends.append(write_fd)
        return reader

    def poll(self):
        return None

    def terminate(self):
        self.terminated += 1

    def wait(self, timeout=None):
        return 0

    def kill(self):
        pass


class LogViewLimit(JobCase):
    def setUp(self):
        super().setUp()
        self.journals = []

        def fake_popen(cmd, *args, **kwargs):
            self.assertEqual(list(cmd[:2]), ['journalctl', '-u'])
            journal = FakeJournal(self)
            self.journals.append(journal)
            return journal
        self.patch('subprocess.Popen', side_effect=fake_popen)

    def open_view(self):
        """Open the log view; return (response, first text it sent)."""
        r = self.admin.get('/stream_logs', buffered=False)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.mimetype, 'text/event-stream')
        chunks = iter(r.response)
        first = next(chunks)
        return r, chunks, first.decode() if isinstance(first, bytes) else first

    def test_a_view_opens_and_gives_its_place_back_when_it_closes(self):
        slots, most = self.mod.LOG_STREAM_SLOTS, self.mod.LOG_STREAM_MAX
        for _ in range(most + 2):
            before = len(self.journals)
            r, _, first = self.open_view()
            self.assertEqual(first, ': open\n\n')
            self.assertEqual(len(self.journals), before + 1)
            self.assertEqual(free_places(slots), most - 1)
            r.close()
            self.assertEqual(free_places(slots), most, 'a closed log view kept its place')
            self.assertEqual(self.journals[-1].terminated, 1, 'journalctl was left running')

    def test_when_every_place_is_taken_the_next_view_says_so_and_starts_nothing(self):
        slots, most = self.mod.LOG_STREAM_SLOTS, self.mod.LOG_STREAM_MAX
        open_views = [self.open_view()[0] for _ in range(most)]
        for r in open_views:
            self.addCleanup(r.close)
        self.assertEqual(len(self.journals), most)
        self.assertEqual(free_places(slots), 0)
        r, chunks, first = self.open_view()
        self.assertEqual(first, 'data: [log viewer] Too many log views are open. Close one and try again.\n\n')
        self.assertEqual(list(chunks), [], 'the answer did not end')
        r.close()
        self.assertEqual(len(self.journals), most, 'journalctl was started with no place free')
        self.assertEqual(free_places(slots), 0, 'the refused view changed the count')
        # one view closes: a new one opens
        open_views[0].close()
        r, _, first = self.open_view()
        self.assertEqual(first, ': open\n\n')
        r.close()


if __name__ == '__main__':
    unittest.main()
