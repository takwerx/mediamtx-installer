"""The signed-in Watch popup on an https console never asks the browser for http video.

MediaMTX serves plain http when mediamtx.yml holds no certificate (Rocky 9 Caddy script),
and a browser blocks that on an https page. The popup code is run in node, from the page
the console really renders.

Run: python3 -I -m unittest discover -s tests -p 'test_watch_popup_ops2950.py' -v
"""
import json
import os
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_save_messages_ops1823 import ConsoleCase, function_source  # noqa: E402

NODE = r"""
let written = '';
let alerts = [];
const screen = {width: 1920, height: 1080};
const window = {
  location: {protocol: %(protocol)s, origin: %(origin)s},
  open: () => ({document: {open() {}, write(s) { written += s; }, close() {}}}),
};
const alert = (m) => alerts.push(m);
const hlsViewerCredential = %(cred)s;
const playbackConfig = {mode: 'hls', webrtc_available: false};
console.log = () => {};
%(src)s
watchStream(%(url)s);
const value = (name) => {
  const m = written.match(new RegExp('var ' + name + ' = \'?([^\';]*)\'?;'));
  return m ? m[1] : null;
};
process.stdout.write(JSON.stringify({
  streamUrl: value('streamUrl'), useAuth: value('useAuth'),
  username: value('username'), password: value('password'), alerts,
}));
"""

CRED = {'username': 'hlsviewer', 'password': 'test-viewer-pw'}
HTTPS = 'https://video.example.test'


@unittest.skipUnless(shutil.which('node'), 'node is needed to run the page script')
class WatchPopupAddress(ConsoleCase):
    def popup(self, url, origin=HTTPS, cred=CRED):
        html = self.client.get('/').get_data(as_text=True)
        script = NODE % {
            'protocol': json.dumps(origin.split('//')[0]),
            'origin': json.dumps(origin),
            'cred': json.dumps(cred),
            'url': json.dumps(url),
            'src': function_source(html, 'watchStream'),
        }
        out = subprocess.run(['node', '-e', script], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_https_console_with_http_video_reads_through_the_console(self):
        got = self.popup('http://video.example.test:8888/drone1/index.m3u8')
        self.assertEqual(got['streamUrl'], HTTPS + '/watch-hls/drone1/index.m3u8')
        self.assertEqual((got['useAuth'], got['username'], got['password']), ('false', '', ''))

    def test_nested_stream_keeps_its_whole_path(self):
        got = self.popup('http://video.example.test:8888/live/drone1/index.m3u8')
        self.assertEqual(got['streamUrl'], HTTPS + '/watch-hls/live/drone1/index.m3u8')

    def test_viewer_credential_is_not_needed_through_the_console(self):
        got = self.popup('http://video.example.test:8888/drone1/index.m3u8', cred=None)
        self.assertEqual(got['alerts'], [])
        self.assertEqual(got['streamUrl'], HTTPS + '/watch-hls/drone1/index.m3u8')

    def test_https_video_address_is_unchanged(self):
        url = 'https://video.example.test:8888/drone1/index.m3u8'
        got = self.popup(url)
        self.assertEqual((got['streamUrl'], got['useAuth'], got['username']), (url, 'true', 'hlsviewer'))

    def test_http_console_is_unchanged(self):
        url = 'http://192.0.2.10:8888/drone1/index.m3u8'
        got = self.popup(url, origin='http://192.0.2.10:5000')
        self.assertEqual((got['streamUrl'], got['useAuth']), (url, 'true'))

    def test_proxied_address_is_unchanged(self):
        got = self.popup('/hls-proxy/drone1/index.m3u8')
        self.assertEqual((got['streamUrl'], got['useAuth']), (HTTPS + '/hls-proxy/drone1/index.m3u8', 'true'))


if __name__ == '__main__':
    unittest.main()
