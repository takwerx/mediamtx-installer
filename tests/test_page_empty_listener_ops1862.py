"""The console page still renders when a listener line in mediamtx.yml has no value (ops #1862).

Why: a line such as `rtspAddress:` is None in YAML. The page template did `':' in config.rtspAddress`,
which raised TypeError, so the whole console answered HTTP 500 and every tab failed. The user could
not fix it in the console and had to edit the file over ssh. The page now shows the MediaMTX default
port for a listener line that is empty, missing or not text, and never changes the file.

Run: python3 -I -m pytest tests/test_page_empty_listener_ops1862.py -q   (needs flask, ruamel.yaml, psutil)
Proof that it fails without the fix: run it against the editor file of the base branch with
     MTX_EDITOR_UNDER_TEST=/path/to/old/mediamtx_config_editor.py   (see load_editor below)
"""
import os
import re
import sys
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_download_pins  # noqa: E402
from test_download_pins import EditorTestCase  # noqa: E402

# Lets the proof run against the editor file of the base branch.
if os.environ.get('MTX_EDITOR_UNDER_TEST'):
    test_download_pins.EDITOR = os.environ['MTX_EDITOR_UNDER_TEST']

BASE = """logLevel: info
rtspAddress: :8554
rtspsAddress: :8322
hlsAddress: :8888
srtAddress: :8890
webrtcAddress: :8889
authInternalUsers:
- user: any
  pass: ''
  ips: ['127.0.0.1']
  permissions:
  - action: publish
"""

# key -> (input name on the page, default port shown)
LISTENERS = {
    'rtspAddress': '8554',
    'rtspsAddress': '8322',
    'hlsAddress': '8888',
    'srtAddress': '8890',
    'webrtcAddress': '8889',
}


def with_line(text, key, line):
    """`text` with the `key` line replaced by `line`; line None removes it."""
    lines = [l for l in text.splitlines() if not l.startswith(key + ':')]
    if line is not None:
        lines.insert(0, line)
    return '\n'.join(lines) + '\n'


class PageRendersWithEmptyListener(EditorTestCase):
    def setUp(self):
        super().setUp()
        self.mod.CONFIG_FILE = os.path.join(self._tmp.name, 'mediamtx.yml')
        self.mod.time.sleep = lambda *a, **k: None

    def put(self, text):
        with open(self.mod.CONFIG_FILE, 'w') as f:
            f.write(text)

    def cfg(self):
        with open(self.mod.CONFIG_FILE) as f:
            return f.read()

    def shown_port(self, html, key):
        m = re.search(r'name="%s" value="([^"]*)"' % key, html)
        self.assertIsNotNone(m, 'no %s input on the page' % key)
        return m.group(1)

    def get_page(self):
        resp = self.client.get('/')
        self.assertEqual(resp.status_code, 200)
        return resp.get_data(as_text=True)

    def test_each_listener_line_empty_shows_the_default_port(self):
        for key, default in LISTENERS.items():
            with self.subTest(key=key):
                self.put(with_line(BASE, key, key + ':'))
                self.assertEqual(self.shown_port(self.get_page(), key), default)

    def test_each_listener_line_null_blank_or_missing_shows_the_default_port(self):
        for key, default in LISTENERS.items():
            for label, line in (('tilde', key + ': ~'), ('null', key + ': null'), ('blank', key + ': " "'), ('missing', None)):
                with self.subTest(key=key, line=label):
                    self.put(with_line(BASE, key, line))
                    self.assertEqual(self.shown_port(self.get_page(), key), default)

    def test_all_five_empty_at_once(self):
        text = BASE
        for key in LISTENERS:
            text = with_line(text, key, key + ':')
        self.put(text)
        html = self.get_page()
        for key, default in LISTENERS.items():
            self.assertEqual(self.shown_port(html, key), default, key)

    def test_a_listener_line_that_is_not_text_does_not_crash_the_page(self):
        for key, default in LISTENERS.items():
            for label, line in (('number', key + ': 9000'), ('list', key + ': [1, 2]'), ('yes', key + ': yes')):
                with self.subTest(key=key, line=label):
                    self.put(with_line(BASE, key, line))
                    self.get_page()

    def test_a_set_listener_line_still_shows_its_own_port(self):
        for key in LISTENERS:
            for line, want in ((key + ': :9100', '9100'), (key + ': 127.0.0.1:9200', '9200')):
                with self.subTest(key=key, line=line):
                    self.put(with_line(BASE, key, line))
                    self.assertEqual(self.shown_port(self.get_page(), key), want)

    def test_the_page_never_changes_the_file(self):
        text = BASE
        for key in LISTENERS:
            text = with_line(text, key, key + ':')
        self.put(text)
        before = self.cfg()
        self.get_page()
        self.assertEqual(self.cfg(), before)

    def test_the_advanced_yaml_still_shows_the_file_as_it_is(self):
        self.put(with_line(BASE, 'rtspAddress', 'rtspAddress:'))
        self.assertIn('rtspAddress:\n', self.get_page())


if __name__ == '__main__':
    unittest.main()
