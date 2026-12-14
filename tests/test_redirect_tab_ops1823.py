"""A form save never puts text from the browser into its redirect (ops #1823, CodeQL py/url-redirection).

Every console form sends the tab it came from (`current_tab`) and the redirect after the save
carries `tab=<that tab>`. The code now checks the value against the console's own tab names and
uses a fixed name of its own, so the redirect target is built only from fixed text.
These tests post a hostile tab to each form route and check the answer.

Run: python3 -I -m unittest discover -s tests -v
"""
import os
import sys
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_save_messages_ops1823 import ConsoleCase  # noqa: E402

HOSTILE = ['//evil.example/x', 'https://evil.example', '/\\evil.example', 'basic&x=1', 'basic\r\nSet-Cookie: a=b', '']

# (url, form without current_tab, tab the page returns to when none is sent)
ROUTES = [
    ('/change_password', {}, 'account'),
    ('/save_basic', {}, 'basic'),
    ('/save_protocols', {}, 'protocols'),
    ('/save_hls', {}, 'hls'),
    ('/save_yaml', {}, 'advanced'),
    ('/service/nonsense', {}, 'service'),
    ('/restore/no-such-backup', {}, 'service'),
]


def tab_of(resp):
    loc = resp.headers['Location']
    q = urllib.parse.parse_qs(urllib.parse.urlparse(loc).query)
    return loc, q.get('tab', [None])[0]


class CleanTab(unittest.TestCase):
    def test_every_tab_name_the_page_can_send_is_known(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'config-editor',
                               'mediamtx_config_editor.py'), encoding='utf-8') as f:
            src = f.read()
        import re
        shown = set(re.findall(r"showTab\(\\?'([a-z_-]+)\\?'", src))
        start = src.index('CONSOLE_TABS = (')
        known = set(re.findall(r"'([a-z_-]+)'", src[start:src.index(')', start)]))
        self.assertTrue(shown, 'no showTab() calls found: the check itself is broken')
        self.assertEqual(shown - known, set(), 'a tab the page can send is missing from CONSOLE_TABS')


class RedirectNeverCarriesBrowserText(ConsoleCase):
    def test_hostile_tab_gets_the_forms_own_tab(self):
        for url, form, default in ROUTES:
            for bad in HOSTILE:
                with self.subTest(url=url, tab=bad):
                    r = self.client.post(url, data=dict(form, current_tab=bad))
                    self.assertEqual(r.status_code, 302, url)
                    loc, tab = tab_of(r)
                    self.assertTrue(loc.startswith('/?message='), loc)
                    self.assertNotIn('evil', loc)
                    self.assertNotIn('Set-Cookie', loc)
                    self.assertEqual(tab, default, loc)

    def test_a_missing_tab_gets_the_forms_own_tab(self):
        for url, form, default in ROUTES:
            with self.subTest(url=url):
                self.assertEqual(tab_of(self.client.post(url, data=form))[1], default)

    def test_a_real_tab_is_kept(self):
        for url, form, _ in ROUTES:
            for real in ('dashboard', 'logs', 'recordings'):
                with self.subTest(url=url, tab=real):
                    self.assertEqual(tab_of(self.client.post(url, data=dict(form, current_tab=real)))[1], real)

    def test_clean_tab_returns_a_fixed_name(self):
        self.assertEqual(self.mod.clean_tab('hls', 'basic'), 'hls')
        self.assertEqual(self.mod.clean_tab('//evil.example', 'basic'), 'basic')
        self.assertEqual(self.mod.clean_tab(None, 'basic'), 'basic')
        self.assertIn(self.mod.clean_tab('hls', 'basic'), self.mod.CONSOLE_TABS)


if __name__ == '__main__':
    unittest.main()
