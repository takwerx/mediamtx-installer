"""The vendored hls.js is the version we pinned, byte for byte (ops #1527).

Run: python3 -I -m unittest discover -s tests -v   (needs flask, ruamel.yaml, psutil)

The editor carries hls.js as a base64 string and serves it to every browser player: the Watch
pop-up, the watch page, share links and, on infra-TAK, the overlay pages. This test pins what is
inside the string, so a move of hls.js is always a deliberate change of three things together:
the string, HLS_JS_VERSION and HLS_JS_SHA256.

The expected values here come from the npm package hls.js@1.7.4 (dist/hls.min.js; the registry's
tarball checksum matched the file). To move to a newer hls.js, change EXPECTED_* below in the
same commit as the editor.
"""
import base64
import hashlib
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_download_pins import load_editor  # noqa: E402

EXPECTED_VERSION = '1.7.4'
EXPECTED_SHA256 = 'cfc70cc9e9fc63d071919e087670abc760c8fd1bc889b88588026e4d22193bbe'


class VendoredHlsJs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ed = load_editor(self.tmp.name)
        self.raw = base64.b64decode(self.ed.HLS_JS_B64)

    def test_version_constant_is_the_pinned_version(self):
        self.assertEqual(self.ed.HLS_JS_VERSION, EXPECTED_VERSION)

    def test_embedded_bytes_are_the_pinned_file(self):
        self.assertEqual(hashlib.sha256(self.raw).hexdigest(), EXPECTED_SHA256)
        self.assertEqual(self.ed.HLS_JS_SHA256, EXPECTED_SHA256)

    def test_the_library_says_it_is_the_pinned_version(self):
        # The minified file carries its own version string; a file of another version that
        # happened to be labelled 1.7.4 would fail here.
        self.assertTrue(('"%s"' % EXPECTED_VERSION).encode() in self.raw,
                        'the file does not carry its own version string %s' % EXPECTED_VERSION)

    def test_both_routes_serve_the_embedded_file(self):
        client = self.ed.app.test_client()
        for url in ('/static/hls.min.js', '/shared/hls.min.js'):
            r = client.get(url)
            self.assertEqual(r.status_code, 200, url)
            self.assertTrue(r.data == self.raw, '%s did not serve the embedded file' % url)
            self.assertIn('javascript', r.headers['Content-Type'], url)
            # No sign-in needed: a share link opens before any login.
            self.assertNotIn('Location', r.headers, url)


if __name__ == '__main__':
    unittest.main()
