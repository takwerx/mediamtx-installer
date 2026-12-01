"""The Rocky Caddy site block plays a stream by its own name (ops #1560).

Before: the block kept the /hls and /webrtc prefix when it proxied. MediaMTX has no base path, so
https://DOMAIN/hls/cam1/index.m3u8 asked MediaMTX for a stream called "hls/cam1" and got
404 "no stream is available on path 'hls/cam1'". The WebRTC line had the same shape (the WHEP call
went to "webrtc/cam1"), and the script printed a WebRTC address (/webrtc/?stream=NAME) that is not
a MediaMTX address at all.

Now: the prefix is cut off, MediaMTX redirects get the prefix put back, and a 404 for the cut path
is tried once more with the original path, so an HLS stream that was named "hls/cam1" to get around
the old behaviour keeps playing at the address it had. WebRTC has no second try: the WHEP offer is a
POST, and the body cannot be sent twice (real MediaMTX got an empty offer). A stream named
"webrtc/cam1" is at /webrtc/webrtc/cam1/ after a re-run.

Two kinds of test:
  - text tests (always run): the rendered block and the printed addresses.
  - routing tests (run when a `caddy` program is found: on PATH or in CADDY_BIN): the rendered block
    runs in real Caddy in front of a stand-in for MediaMTX that answers the way MediaMTX 1.21 does
    (404 JSON for an unknown path, 302 with a Location that starts with "/", the cookie-check
    redirect for HLS, a WHEP answer that tells a known stream from an unknown one).

Run: python3 -I -m unittest discover -s tests -v
"""
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
ROCKY = os.path.join(ROOT, 'rocky-9', 'Rocky_9_Caddy_setup.sh')
DOMAIN = 'video.example.com'
CADDY = os.environ.get('CADDY_BIN') or shutil.which('caddy')

# The block the script wrote before this change (the v2.1.22 shape of the two stream lines).
OLD_STREAM_LINES = """    handle /hls/* {
        reverse_proxy localhost:8888
    }

    handle /webrtc/* {
        reverse_proxy localhost:8889
    }
"""

# Stream names the stand-in knows. "hls/legacy" and "webrtc/legacy" are the names an admin used to
# get around the old behaviour.
STREAMS = {'plainstream', 'hls/legacy', 'webrtc/legacy'}


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def render_block():
    """The site block the script builds for DOMAIN, with an editor installed (what a real run writes)."""
    with tempfile.TemporaryDirectory() as tmp:
        unit = os.path.join(tmp, 'unit')
        with open(unit, 'w') as f:
            f.write('x\n')
        env = dict(os.environ, EDITOR_UNIT_FILE=unit, EDITOR_SETTINGS=os.path.join(tmp, 'config'), DOMAIN=DOMAIN)
        text = read(ROCKY)
        helper = re.search(r'# >>> editor_local_only\n(.*?)# <<< editor_local_only\n', text, re.S).group(1)
        start = text.index('EDITOR_PORT=$(editor_port)')
        end = text.index('# Does the block we are about to replace')
        script = helper + text[start:end] + '\nprintf "%s\\n" "$MEDIAMTX_CADDY_BLOCK"\n'
        p = subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stderr
    return p.stdout


class Text(unittest.TestCase):
    def setUp(self):
        self.block = render_block()

    def test_the_prefix_is_cut_off_before_mediamtx_sees_the_path(self):
        self.assertRegex(self.block, r'handle_path /hls/\* \{\n        reverse_proxy localhost:8888 \{')
        self.assertRegex(self.block, r'handle_path /webrtc/\* \{\n        reverse_proxy localhost:8889 \{')
        self.assertNotRegex(self.block, r'(?m)^    handle /(hls|webrtc)/\*')

    def test_redirects_from_mediamtx_get_the_prefix_back(self):
        self.assertIn('header_down Location ^/ /hls/\n', self.block)
        self.assertIn('header_down Location ^/ /webrtc/\n', self.block)

    def test_a_404_or_401_for_the_cut_hls_path_is_tried_again_with_the_original_path(self):
        hls, webrtc = self.block.split('handle_path /webrtc/*')
        self.assertEqual(hls.count('@missing status 401 404'), 1)
        self.assertEqual(hls.count('rewrite * {http.request.orig_uri}'), 1)

    def test_webrtc_has_no_second_try(self):
        # The WHEP offer is a POST. A second try through handle_response sent an empty body to real MediaMTX.
        webrtc = self.block.split('handle_path /webrtc/*')[1]
        self.assertNotIn('handle_response', webrtc.split('# Metrics')[0])
        self.assertNotIn('request_buffers', self.block)

    def test_the_printed_webrtc_address_is_one_mediamtx_serves(self):
        script = read(ROCKY)
        self.assertIn('echo "  - HLS:     https://$DOMAIN/hls/[stream-name]/index.m3u8"', script)
        self.assertIn('echo "  - WebRTC:  https://$DOMAIN/webrtc/[stream-name]/"', script)
        self.assertNotIn('?stream=', script)

    def test_metrics_and_the_editor_route_are_as_before(self):
        self.assertIn('handle /metrics {\n        reverse_proxy localhost:9998', self.block)
        self.assertRegex(self.block, r'(?m)^    handle \{\n        reverse_proxy localhost:5000\n    \}$')


class StandIn(BaseHTTPRequestHandler):
    """Answers like MediaMTX 1.21 for the parts Caddy has to carry."""
    protocol_version = 'HTTP/1.1'
    server_version = 'mediamtx-standin'

    def log_message(self, *a):
        pass

    def send(self, code, body=b'', headers=()):
        self.send_response(code)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def no_stream(self, name):
        self.send(404, json.dumps({'status': 'error', 'error': "no stream is available on path '%s'" % name}).encode())

    def do_GET(self):
        path, _, query = self.path.partition('?')
        name = path.strip('/')
        if path.endswith('/video1_stream.m3u8'):
            name = path[1:-len('/video1_stream.m3u8')]
            if name not in STREAMS:       # MediaMTX checks the session cookie first: it belongs to another path
                return self.send(401, b'{"status":"error","error":"session not found"}')
            return self.send(200, b'#EXTM3U\n#EXT-X-VERSION:10\n')
        if path.endswith('/index.m3u8'):
            name = path[1:-len('/index.m3u8')]
            if name not in STREAMS:
                return self.no_stream(name)
            if 'cookieCheck=1' not in query:      # the cookie-check redirect MediaMTX sends first
                return self.send(302, headers=[('Location', '/%s/index.m3u8?cookieCheck=1' % name)])
            return self.send(200, b'#EXTM3U\n#EXT-X-VERSION:10\nvideo1_stream.m3u8\n')
        # The WebRTC page answers for any name, with a redirect first when the slash is missing.
        if not path.endswith('/'):
            return self.send(302, headers=[('Location', path + '/')])
        return self.send(200, ('page for ' + name).encode())

    def do_POST(self):
        n = int(self.headers.get('Content-Length') or 0)
        if n:
            self.rfile.read(n)
        path = self.path.partition('?')[0]
        name = path[1:-len('/whep')] if path.endswith('/whep') else path.strip('/')
        if name not in STREAMS:
            return self.no_stream(name)
        self.send(400, ('{"status":"error","error":"got %d bytes of offer"}' % n).encode())


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


@unittest.skipUnless(CADDY, 'caddy is not installed here (set CADDY_BIN to run the routing tests)')
class Routing(unittest.TestCase):
    """The block in real Caddy, in front of the stand-in."""
    stream_lines = None   # None: the block the script renders; text: replace the two stream handlers

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.servers = []
        ports = {}
        for key in ('hls', 'webrtc'):
            srv = ThreadingHTTPServer(('127.0.0.1', 0), StandIn)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            cls.servers.append(srv)
            ports[key] = srv.server_address[1]
        block = render_block()
        if cls.stream_lines is not None:
            block = re.sub(r'    # HLS streams.*?(?=    # Metrics)', cls.stream_lines + '\n', block, flags=re.S)
        block = block.replace('localhost:8888', 'localhost:%d' % ports['hls'])
        block = block.replace('localhost:8889', 'localhost:%d' % ports['webrtc'])
        block = block.replace('localhost:9998', 'localhost:%d' % ports['hls'])
        cls.port = free_port()
        # Everything that is not a stream goes to the "editor" (the HLS stand-in is enough here).
        block = block.replace('localhost:5000', 'localhost:%d' % ports['hls'])
        block = block.replace(DOMAIN + ' {', 'http://127.0.0.1:%d {' % cls.port)
        cfile = os.path.join(cls.tmp.name, 'Caddyfile')
        with open(cfile, 'w') as f:
            f.write('{\n    admin off\n    auto_https off\n}\n' + block)
        cls.caddy = subprocess.Popen([CADDY, 'run', '--config', cfile, '--adapter', 'caddyfile'],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        for _ in range(100):
            try:
                socket.create_connection(('127.0.0.1', cls.port), timeout=0.2).close()
                return
            except OSError:
                if cls.caddy.poll() is not None:
                    raise RuntimeError('caddy stopped: ' + cls.caddy.stderr.read().decode())
                time.sleep(0.1)
        raise RuntimeError('caddy did not start')

    @classmethod
    def tearDownClass(cls):
        cls.caddy.terminate()
        cls.caddy.wait(timeout=10)
        cls.caddy.stderr.close()
        for s in cls.servers:
            s.shutdown()
        cls.tmp.cleanup()

    def request(self, method, path, body=None, follow=True, hops=5):
        """(status, headers, body). Follows redirects the way a player does."""
        while True:
            c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
            c.request(method, path, body=body, headers={'Content-Type': 'application/sdp'} if body else {})
            r = c.getresponse()
            data = r.read()
            loc = r.getheader('Location')
            status, headers = r.status, dict(r.getheaders())
            c.close()
            if follow and status in (301, 302) and hops:
                hops -= 1
                path = loc
                continue
            return status, headers, data

    def test_hls_plays_by_the_stream_name(self):
        status, _, body = self.request('GET', '/hls/plainstream/index.m3u8')
        self.assertEqual(status, 200, body)
        self.assertTrue(body.startswith(b'#EXTM3U'), body)

    def test_a_stream_that_does_not_exist_is_still_404(self):
        status, _, body = self.request('GET', '/hls/nothing/index.m3u8')
        self.assertEqual(status, 404, body)
        self.assertIn(b'no stream is available', body)

    def test_the_variant_playlist_of_a_stream_named_with_the_old_prefix_plays(self):
        # MediaMTX answers 401 (session not found) for the cut path, not 404: the session belongs to "hls/legacy".
        status, _, body = self.request('GET', '/hls/legacy/video1_stream.m3u8')
        self.assertEqual(status, 200, body)

    def test_the_variant_playlist_by_the_stream_name_plays(self):
        status, _, body = self.request('GET', '/hls/plainstream/video1_stream.m3u8')
        self.assertEqual(status, 200, body)

    def test_a_stream_named_with_the_old_prefix_keeps_its_address(self):
        status, _, body = self.request('GET', '/hls/legacy/index.m3u8')
        self.assertEqual(status, 200, body)
        self.assertTrue(body.startswith(b'#EXTM3U'), body)

    def test_the_cookie_check_redirect_stays_under_the_prefix(self):
        status, headers, _ = self.request('GET', '/hls/plainstream/index.m3u8', follow=False)
        self.assertEqual(status, 302)
        self.assertEqual(headers['Location'], '/hls/plainstream/index.m3u8?cookieCheck=1')

    def test_the_webrtc_page_redirect_stays_under_the_prefix(self):
        status, headers, _ = self.request('GET', '/webrtc/plainstream', follow=False)
        self.assertEqual(status, 302)
        self.assertEqual(headers['Location'], '/webrtc/plainstream/')
        status, _, body = self.request('GET', '/webrtc/plainstream')
        self.assertEqual((status, body), (200, b'page for plainstream'))

    def test_the_whep_call_reaches_the_stream(self):
        status, _, body = self.request('POST', '/webrtc/plainstream/whep', body=b'v=0')
        self.assertEqual(status, 400, body)          # the stream was found; the stand-in dislikes the SDP
        self.assertIn(b'got 3 bytes of offer', body)

    def test_a_big_whep_offer_arrives_whole(self):
        offer = b'v=0\r\n' + b'a=candidate:1 1 UDP 2130706431 10.0.0.1 9 typ host\r\n' * 100
        status, _, body = self.request('POST', '/webrtc/plainstream/whep', body=offer)
        self.assertEqual(status, 400, body)
        self.assertIn(('got %d bytes of offer' % len(offer)).encode(), body)

    def test_a_webrtc_stream_named_with_the_old_prefix_moves_to_the_doubled_address(self):
        status, _, body = self.request('POST', '/webrtc/webrtc/legacy/whep', body=b'v=0')
        self.assertEqual(status, 400, body)
        status, _, body = self.request('POST', '/webrtc/legacy/whep', body=b'v=0')
        self.assertEqual(status, 404, body)

    def test_the_whep_call_for_a_stream_that_does_not_exist_is_404(self):
        status, _, body = self.request('POST', '/webrtc/nothing/whep', body=b'v=0')
        self.assertEqual(status, 404, body)

    def test_the_editor_route_still_gets_everything_else(self):
        status, _, body = self.request('GET', '/login/')
        self.assertEqual(status, 200, body)


@unittest.skipUnless(CADDY, 'caddy is not installed here (set CADDY_BIN to run the routing tests)')
class RoutingBeforeTheChange(Routing):
    """The same stand-in with the old two lines: shows the test harness sees the bug (red before the fix)."""
    stream_lines = OLD_STREAM_LINES

    def test_hls_plays_by_the_stream_name(self):
        status, _, body = self.request('GET', '/hls/plainstream/index.m3u8')
        self.assertEqual(status, 404, body)
        self.assertIn(b"no stream is available on path 'hls/plainstream'", body)

    def test_a_stream_named_with_the_old_prefix_keeps_its_address(self):
        status, _, _ = self.request('GET', '/hls/legacy/index.m3u8')
        self.assertEqual(status, 200)                # this was the only way it played

    def test_the_whep_call_reaches_the_stream(self):
        status, _, body = self.request('POST', '/webrtc/plainstream/whep', body=b'v=0')
        self.assertEqual(status, 404, body)
        self.assertIn(b"path 'webrtc/plainstream'", body)

    def test_a_webrtc_stream_named_with_the_old_prefix_moves_to_the_doubled_address(self):
        status, _, _ = self.request('POST', '/webrtc/legacy/whep', body=b'v=0')
        self.assertEqual(status, 400)               # old block: the old address is the one that works

    def test_a_big_whep_offer_arrives_whole(self):
        status, _, _ = self.request('POST', '/webrtc/plainstream/whep', body=b'v=0' * 100)
        self.assertEqual(status, 404)

    def test_a_stream_that_does_not_exist_is_still_404(self):
        status, _, _ = self.request('GET', '/hls/nothing/index.m3u8')
        self.assertEqual(status, 404)

    def test_the_variant_playlist_of_a_stream_named_with_the_old_prefix_plays(self):
        status, _, _ = self.request('GET', '/hls/legacy/video1_stream.m3u8')
        self.assertEqual(status, 200)

    def test_the_variant_playlist_by_the_stream_name_plays(self):
        status, _, _ = self.request('GET', '/hls/plainstream/video1_stream.m3u8')
        self.assertEqual(status, 401)               # old block: no stream, session not found

    def test_the_cookie_check_redirect_stays_under_the_prefix(self):
        status, headers, _ = self.request('GET', '/hls/plainstream/index.m3u8', follow=False)
        self.assertEqual(status, 404)                # old block: no stream, so no redirect to compare

    def test_the_webrtc_page_redirect_stays_under_the_prefix(self):
        status, headers, _ = self.request('GET', '/webrtc/plainstream', follow=False)
        self.assertEqual(headers['Location'], '/webrtc/plainstream/')


if __name__ == '__main__':
    unittest.main()
