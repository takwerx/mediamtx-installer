"""The RTSP remote push sends AAC audio that a far MediaMTX can record and make HLS from (ops #2833).

The push uses GStreamer (rtspclientsink). That element picks the RTP payloader for AAC by rank.
The LATM payloader (rtpmp4apay) wins, and its StreamMuxConfig is one MediaMTX 1.22 and 1.23 cannot
read: the far server logs "unsupported frameLengthType 2" about every 2 seconds, its HLS muxer
crashes and its recorder writes no file. The RFC 3640 payloader (rtpmp4gpay) is the format ffmpeg
sends and MediaMTX reads. The fix: the push process starts with GST_PLUGIN_FEATURE_RANK turning
rtpmp4apay off (a payloader added by hand does not link in GStreamer 1.20).

The rules this file keeps:
  - gst_env(rfc3640_audio=True) sets GST_PLUGIN_FEATURE_RANK to rtpmp4apay:NONE, after any rank
    list the operator already set; plain gst_env() leaves the variable alone.
  - The RTSP push starts the GStreamer process with that environment.
  - The SRT push and the FFmpeg fallback are not changed (no GStreamer, no rank variable needed).

Run: python3 -I -m unittest discover -s tests -p 'test_rtsp_push_audio_ops2833.py' -v
     (needs flask, ruamel.yaml, psutil, requests)
Run against another editor file:
     MTX_EDITOR_UNDER_TEST=/path/to/mediamtx_config_editor.py python3 -I -m unittest discover -s tests -p 'test_rtsp_push_audio_ops2833.py'
"""
import os
import subprocess
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_download_pins  # noqa: E402
import test_route_access_ops2819 as base  # noqa: E402

if os.environ.get('MTX_EDITOR_UNDER_TEST'):
    test_download_pins.EDITOR = os.environ['MTX_EDITOR_UNDER_TEST']

RANK = 'rtpmp4apay:NONE'


class GstEnvTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.mod = test_download_pins.load_editor(self._tmp.name)

    def test_push_env_turns_off_the_latm_payloader(self):
        env = self.mod.gst_env({'PATH': '/usr/bin'}, rfc3640_audio=True)
        self.assertEqual(env['GST_PLUGIN_FEATURE_RANK'], RANK)
        self.assertEqual(env['PATH'], '/usr/bin')

    def test_an_operator_rank_list_stays(self):
        env = self.mod.gst_env({'GST_PLUGIN_FEATURE_RANK': 'x264enc:PRIMARY'}, rfc3640_audio=True)
        self.assertEqual(env['GST_PLUGIN_FEATURE_RANK'], 'x264enc:PRIMARY,' + RANK)

    def test_plain_env_does_not_set_the_rank(self):
        env = self.mod.gst_env({'PATH': '/usr/bin'})
        self.assertNotIn('GST_PLUGIN_FEATURE_RANK', env)

    def test_the_caller_dict_is_not_changed(self):
        given = {'PATH': '/usr/bin'}
        self.mod.gst_env(given, rfc3640_audio=True)
        self.assertEqual(given, {'PATH': '/usr/bin'})


class PushEnvTest(base.Base):
    """The start route hands the rank to the process it starts."""

    def setUp(self):
        super().setUp()
        self.admin = self.client('admin')
        self.envs = []

        def recording_popen(cmd, *a, **kw):
            self.envs.append(kw.get('env'))
            self.started.append(cmd)
            return base.FakeProc(cmd)

        self.patch(mock.patch.object(subprocess, 'Popen', recording_popen))

    def start(self, protocol, gst):
        self.patch(mock.patch.object(self.mod, '_gst_launch_bin',
                                     return_value='/usr/bin/gst-launch-1.0' if gst else None))
        body = {'filename': 'clip.ts', 'protocol': protocol, 'host': 'far.example.test', 'port': '8554',
                'path': 'cam1', 'transport': 'tcp', 'conn_timeout': 5}
        r = self.admin.post('/api/test/remote/start', json=body)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertEqual(len(self.started), 1)
        return r.get_json()['target']

    def test_rtsp_push_with_gstreamer_turns_off_the_latm_payloader(self):
        target = self.start('rtsp', gst=True)
        self.assertEqual(target['engine'], 'gstreamer')
        self.assertIn('rtspclientsink', self.started[0])
        self.assertEqual(self.envs[0].get('GST_PLUGIN_FEATURE_RANK'), RANK)

    def test_rtsp_push_with_gstreamer_keeps_an_operator_rank_list(self):
        with mock.patch.dict(os.environ, {'GST_PLUGIN_FEATURE_RANK': 'x264enc:PRIMARY'}):
            self.start('rtsp', gst=True)
        self.assertEqual(self.envs[0]['GST_PLUGIN_FEATURE_RANK'], 'x264enc:PRIMARY,' + RANK)

    def test_rtsp_push_without_gstreamer_still_runs_ffmpeg(self):
        target = self.start('rtsp', gst=False)
        self.assertEqual(target['engine'], 'ffmpeg')
        self.assertEqual(self.started[0][0], 'ffmpeg')

    def test_srt_push_still_runs_ffmpeg_copy(self):
        body = {'filename': 'clip.ts', 'protocol': 'srt', 'host': 'far.example.test', 'port': '8890',
                'streamid': 'publish:cam1', 'passphrase': 'a-long-passphrase', 'conn_timeout': 5}
        r = self.admin.post('/api/test/remote/start', json=body)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        cmd = self.started[0]
        self.assertEqual(cmd[0], 'ffmpeg')
        self.assertIn('copy', cmd)


if __name__ == '__main__':
    unittest.main()
