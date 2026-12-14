"""Viewer counts use readerCount (MediaMTX 1.22.0+), and the editor warns about 1.22 config rules (ops #1648).

Run: python3 -m pytest tests -q   (needs flask, ruamel.yaml, requests, psutil, pytest)

MediaMTX 1.22.0 deprecates the `readers` list on /v3/paths/list and /v3/paths/get and adds
`readerCount`; /v3/paths/readers/list gives the readers on demand. 1.22.0 still sends both, but
upstream plans to drop `readers`. The editor's stream list and its dashboard counted `len(readers)`,
so on a MediaMTX that stops sending `readers` every stream would show 0 viewers.

MediaMTX 1.22.0 also refuses a `sourceRedirect` or `fallback` with user:password@ in it and a redirect
with an upper case scheme. The editor's raw YAML save now warns about both (the save still goes through).
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from urllib.parse import parse_qs, unquote, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_download_pins import load_editor  # noqa: E402


class FakeResp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status
        self.text = json.dumps(payload)

    def json(self):
        return self._payload


def mediamtx_api(paths, readers_list=None, calls=None):
    """A fake MediaMTX API. `paths` maps name -> the dict MediaMTX sends for that path."""
    def get(url, *a, params=None, **kw):
        if calls is not None:
            calls.append((url, params))
        if url.endswith('/v3/paths/list'):
            return FakeResp({'itemCount': len(paths), 'pageCount': 1,
                             'items': [dict(p, name=n) for n, p in paths.items()]})
        if '/v3/paths/readers/list' in url:
            path = unquote(parse_qs(urlparse(url).query)['path'][0])
            items = (readers_list or {}).get(path, [])
            return FakeResp({'itemCount': len(items), 'pageCount': 1, 'items': items})
        prefix = '/v3/paths/get/'
        if prefix in url:
            name = url.split(prefix, 1)[1]
            if name in paths:
                return FakeResp(dict(paths[name], name=name))
        return FakeResp({'error': 'path not found'}, 404)
    return get


def reader(kind):
    return {'id': kind + '-1', 'type': kind}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.mod = load_editor(self._tmp.name)
        self.mod.app.config['TESTING'] = True
        self.client = self.mod.app.test_client()
        with self.client.session_transaction() as s:
            s['logged_in'] = True
            s['role'] = 'admin'
            s['username'] = 'admin'

    def streams(self, paths, readers_list=None, calls=None):
        with mock.patch('requests.get', mediamtx_api(paths, readers_list, calls)):
            r = self.client.get('/api/streams')
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        return {s['name']: s for s in r.get_json()['streams']}

    def metrics(self, paths):
        listing = json.dumps({'items': [dict(p, name=n) for n, p in paths.items()]})
        real_run = subprocess.run

        def fake_run(cmd, *a, **kw):
            if cmd and cmd[0] == 'curl' and cmd[-1].endswith('/v3/paths/list'):
                return subprocess.CompletedProcess(cmd, 0, stdout=listing, stderr='')
            return real_run(cmd, *a, **kw)
        with mock.patch.object(self.mod.subprocess, 'run', fake_run):
            r = self.client.get('/api/dashboard/metrics')
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        return r.get_json()


class ReaderCountHelperTest(Base):
    def test_readercount_wins_when_present(self):
        self.assertEqual(self.mod.path_reader_count({'readerCount': 4, 'readers': [reader('hlsSession')]}), 4)
        self.assertEqual(self.mod.path_reader_count({'readerCount': 0, 'readers': [reader('hlsSession')]}), 0)

    def test_falls_back_to_readers_list_or_number(self):
        self.assertEqual(self.mod.path_reader_count({'readers': [reader('rtspSession'), reader('hlsMuxer')]}), 2)
        self.assertEqual(self.mod.path_reader_count({'readers': 3}), 3)
        self.assertEqual(self.mod.path_reader_count({'readers': None}), 0)
        self.assertEqual(self.mod.path_reader_count({}), 0)
        self.assertEqual(self.mod.path_reader_count(None), 0)

    def test_odd_values_count_as_zero(self):
        self.assertEqual(self.mod.path_reader_count({'readerCount': 'many'}), 0)
        self.assertEqual(self.mod.path_reader_count({'readerCount': True}), 0)
        self.assertEqual(self.mod.path_reader_count({'readerCount': -2}), 0)

    def test_type_names_for_both_mediamtx_generations(self):
        names = self.mod.reader_type_name
        self.assertEqual([names('hlsMuxer'), names('hlsSession')], ['HLS', 'HLS'])
        self.assertEqual([names('rtspSession'), names('rtspConn')], ['RTSP', 'RTSP'])
        self.assertEqual(names('webRTCSession'), 'WebRTC')
        self.assertEqual(names('srtConn'), 'SRT')
        self.assertEqual(names('somethingNew'), 'SOMETHINGNEW')


class StreamListTest(Base):
    def test_mediamtx_without_readers_list_shows_the_viewers(self):
        """The base failure: a MediaMTX that has dropped `readers` gave 0 viewers on every stream."""
        paths = {'cam1': {'ready': True, 'readerCount': 3}}
        listing = {'cam1': [reader('hlsSession'), reader('hlsSession'), reader('webRTCSession')]}
        got = self.streams(paths, listing)
        self.assertEqual(got['cam1']['readers'], 3)
        self.assertEqual(got['cam1']['reader_breakdown'], {'HLS': 2, 'WebRTC': 1})

    def test_mediamtx_1_22_sending_both_fields(self):
        calls = []
        paths = {'cam1': {'ready': True, 'readerCount': 2,
                          'readers': [reader('rtspSession'), reader('hlsSession')]}}
        got = self.streams(paths, calls=calls)
        self.assertEqual(got['cam1']['readers'], 2)
        self.assertEqual(got['cam1']['reader_breakdown'], {'RTSP': 1, 'HLS': 1})
        self.assertFalse([c for c in calls if '/readers/list' in c[0]],
                         'the readers list in the answer is enough, no second call')

    def test_mediamtx_1_21_readers_list_only(self):
        paths = {'cam1': {'ready': True, 'readers': [reader('hlsMuxer'), reader('rtspSession')]}}
        got = self.streams(paths)
        self.assertEqual(got['cam1']['readers'], 2)
        self.assertEqual(got['cam1']['reader_breakdown'], {'HLS': 1, 'RTSP': 1})

    def test_no_viewers_makes_no_extra_call(self):
        calls = []
        got = self.streams({'cam1': {'ready': True, 'readerCount': 0}}, calls=calls)
        self.assertEqual(got['cam1']['readers'], 0)
        self.assertEqual(got['cam1']['reader_breakdown'], {})
        self.assertFalse([c for c in calls if '/readers/list' in c[0]])

    def test_readers_endpoint_asked_for_the_right_path(self):
        calls = []
        self.streams({'cam1': {'ready': True, 'readerCount': 1}}, {'cam1': [reader('srtConn')]}, calls)
        asked = [c for c in calls if '/v3/paths/readers/list' in c[0]]
        self.assertEqual(len(asked), 1)
        self.assertEqual(parse_qs(urlparse(asked[0][0]).query)['path'], ['cam1'])

    def test_readers_endpoint_down_keeps_the_count(self):
        paths = {'cam1': {'ready': True, 'readerCount': 2}}
        base_get = mediamtx_api(paths)

        def get(url, *a, **kw):
            if '/readers/list' in url:
                raise OSError('connection refused')
            return base_get(url, *a, **kw)
        with mock.patch('requests.get', get):
            r = self.client.get('/api/streams')
        stream = r.get_json()['streams'][0]
        self.assertEqual(stream['readers'], 2)
        self.assertEqual(stream['reader_breakdown'], {})

    def test_live_path_viewers_minus_the_internal_ffmpeg_reader(self):
        paths = {'cam1': {'ready': True, 'readerCount': 1},
                 'live/cam1': {'ready': True, 'readerCount': 3}}
        listing = {'cam1': [reader('rtspSession')],
                   'live/cam1': [reader('hlsSession'), reader('webRTCSession'), reader('rtspSession')]}
        got = self.streams(paths, listing)
        self.assertEqual(got['cam1']['readers'], 1 + 2)
        self.assertEqual(got['cam1']['reader_breakdown'], {'RTSP': 1, 'HLS': 1, 'WebRTC': 1})


class DashboardMetricsTest(Base):
    def test_total_viewers_from_readercount(self):
        got = self.metrics({'cam1': {'ready': True, 'readerCount': 2, 'sourceType': 'rtspSession'},
                            'cam2': {'ready': True, 'readerCount': 5, 'sourceType': 'srtConn'}})
        self.assertEqual(got['total_viewers'], 7)
        self.assertEqual(got['active_streams'], 2)
        self.assertEqual({s['name']: s['readers'] for s in got['streams']}, {'cam1': 2, 'cam2': 5})

    def test_total_viewers_from_old_readers_list(self):
        got = self.metrics({'cam1': {'ready': True, 'readers': [reader('hlsMuxer')] * 3}})
        self.assertEqual(got['total_viewers'], 3)

    def test_live_path_minus_ffmpeg(self):
        got = self.metrics({'cam1': {'ready': True, 'readerCount': 1},
                            'live/cam1': {'ready': True, 'readerCount': 3}})
        self.assertEqual({s['name']: s['readers'] for s in got['streams']}['cam1'], 3)


class Config122WarningsTest(Base):
    def warnings(self, yaml_text):
        from io import StringIO
        return self.mod.mediamtx_122_config_warnings(self.mod.yaml.load(StringIO(yaml_text)))

    def test_credentials_in_source_redirect_and_fallback(self):
        got = self.warnings('paths:\n  cam1:\n    sourceRedirect: rtsp://bob:pw@10.0.0.5:8554/x\n'
                            '  cam2:\n    fallback: rtsp://bob@10.0.0.5/y\n')
        self.assertEqual(len(got), 2)
        self.assertIn('cam1: sourceRedirect', got[0])
        self.assertIn('cam2: fallback', got[1])

    def test_upper_case_scheme(self):
        got = self.warnings('paths:\n  cam1:\n    sourceRedirect: RTSP://10.0.0.5:8554/x\n')
        self.assertEqual(len(got), 1)
        self.assertIn('upper case scheme', got[0])

    def test_path_defaults_are_checked_too(self):
        got = self.warnings('pathDefaults:\n  fallback: rtsp://u:p@host/x\n')
        self.assertIn('pathDefaults: fallback', got[0])

    def test_clean_configs_give_no_warning(self):
        self.assertEqual(self.warnings('paths:\n  cam1:\n    sourceRedirect: rtsp://10.0.0.5:8554/x\n'
                                       '  cam2:\n    fallback: /cam1\n    source: rtsp://u:p@host/x\n'
                                       '  all_others:\n'), [])
        self.assertEqual(self.warnings('paths:\n  cam3:\n    sourceRedirect: rtsp://host/a@b\n'), [])
        self.assertEqual(self.warnings('logLevel: info\n'), [])
        self.assertEqual(self.mod.mediamtx_122_config_warnings(None), [])

    def test_a_source_with_credentials_is_normal(self):
        """`source:` may carry credentials: only sourceRedirect and fallback are refused."""
        self.assertEqual(self.warnings('paths:\n  cam1:\n    source: rtsp://u:p@host/x\n'), [])


class SaveYamlWarningTest(Base):
    def save(self, text):
        os.makedirs(self.mod.BACKUP_DIR, exist_ok=True)
        with open(self.mod.CONFIG_FILE, 'w') as f:
            f.write('logLevel: info\n')
        real_run = subprocess.run

        def fake_run(cmd, *a, **kw):
            if cmd and cmd[0] == 'cp':
                return subprocess.CompletedProcess(cmd, 0)
            return real_run(cmd, *a, **kw)
        with mock.patch.object(self.mod.subprocess, 'run', fake_run):
            r = self.client.post('/save_yaml', data={'yaml_content': text, 'current_tab': 'advanced'})
        self.assertEqual(r.status_code, 302)
        q = parse_qs(urlparse(r.headers['Location']).query)
        with open(self.mod.CONFIG_FILE) as f:
            return q['message'][0], q['message_type'][0], f.read()

    def test_save_with_credentials_warns_and_still_saves(self):
        text = 'paths:\n  cam1:\n    sourceRedirect: rtsp://bob:pw@10.0.0.5:8554/x\n'
        message, kind, written = self.save(text)
        self.assertEqual(kind, 'warning')
        self.assertIn('YAML saved, but', message)
        self.assertIn('cam1: sourceRedirect', message)
        self.assertNotIn('bob:pw', message, 'the warning must not repeat the password')
        self.assertEqual(written, text)

    def test_clean_save_is_a_plain_success(self):
        message, kind, written = self.save('logLevel: debug\n')
        self.assertEqual(kind, 'success')
        self.assertTrue(message.startswith('YAML saved to mediamtx.yml.'), message)  # wording: ops #1823
        self.assertEqual(written, 'logLevel: debug\n')

    def test_broken_yaml_is_still_refused(self):
        message, kind, written = self.save('paths: [unclosed\n')
        self.assertEqual(kind, 'danger')
        self.assertEqual(written, 'logLevel: info\n')


if __name__ == '__main__':
    unittest.main()
