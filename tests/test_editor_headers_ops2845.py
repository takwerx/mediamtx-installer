"""Web editor item 4 (ops #2845): browser safety headers, and a notice on a plain-HTTP page to an open address.

  - Every answer carries X-Content-Type-Options and Referrer-Policy.
  - A page (HTML) cannot be framed by another website, cannot change <base>, post a form elsewhere or load
    plug-in content. The public viewer pages (/shared/...) may be framed by the customer's own website.
  - The sign-in page warns when it came over plain HTTP to an address that is not on a private network.
    A LAN address, a VPN address, localhost and any HTTPS page get no warning.
  - Nothing that makes the console work is blocked: no script-src, no default-src (inline scripts, the
    video players and the other MediaMTX ports keep working).

Run: python3 -I -m unittest discover -s tests -p 'test_editor_headers_ops2845.py' -v
     (needs flask, ruamel.yaml, psutil, requests)
"""
import os
import tempfile
import unittest

from test_console_password_hashing import load_editor

HERE = os.path.dirname(os.path.abspath(__file__))
NOTICE = 'This page is not encrypted'


class HeaderCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix='mtx_h2845b_')
        cls.m = load_editor(cls._tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def get(self, path, host='192.168.1.20:5000', headers=None, base='http://'):
        client = self.m.app.test_client()
        return client.get(path, base_url=base + host, headers=headers or {})

    def csp(self, response):
        return dict((p.strip().split(' ', 1) + [''])[:2] for p in response.headers['Content-Security-Policy'].split(';') if p.strip())


class SafetyHeaders(HeaderCase):
    def test_login_page_cannot_be_framed_or_rebased(self):
        r = self.get('/login')
        self.assertEqual(r.status_code, 200)
        csp = self.csp(r)
        self.assertEqual(csp['frame-ancestors'], "'self'")
        self.assertEqual(csp['base-uri'], "'self'")
        self.assertEqual(csp['form-action'], "'self'")
        self.assertEqual(csp['object-src'], "'none'")
        self.assertEqual(r.headers['X-Frame-Options'], 'SAMEORIGIN')

    def test_nosniff_and_referrer_on_html_and_json(self):
        for path in ('/login', '/api/theme', '/nothing-here'):
            r = self.get(path)
            self.assertEqual(r.headers.get('X-Content-Type-Options'), 'nosniff', path)
            self.assertEqual(r.headers.get('Referrer-Policy'), 'same-origin', path)

    def test_csp_does_not_block_what_the_console_needs(self):
        # The console is one page with inline scripts and handlers, plays video from other ports and loads a font
        # style sheet. A script-src, default-src, connect-src, media-src or style-src would break one of them.
        csp = self.csp(self.get('/login'))
        for name in ('default-src', 'script-src', 'connect-src', 'media-src', 'style-src', 'font-src', 'img-src'):
            self.assertNotIn(name, csp)

    def test_public_viewer_pages_may_be_framed(self):
        self.assertTrue(self.m._FRAMEABLE_PREFIXES)
        for path in ('/shared/not-a-real-token', '/shared-hls/x/y.m3u8'):
            r = self.get(path)
            self.assertEqual(r.headers.get('X-Content-Type-Options'), 'nosniff', path)
            self.assertNotIn('X-Frame-Options', r.headers, path)
            if 'Content-Security-Policy' in r.headers:
                self.assertNotIn('frame-ancestors', r.headers['Content-Security-Policy'], path)

    def test_a_header_set_by_a_route_is_kept(self):
        with self.m.app.test_request_context('/login'):
            resp = self.m.app.make_response('x')
            resp.headers['X-Frame-Options'] = 'DENY'
            resp = self.m.add_browser_safety_headers(resp)
            self.assertEqual(resp.headers['X-Frame-Options'], 'DENY')


class PlainHttpNotice(HeaderCase):
    def test_public_address_over_http_shows_the_notice(self):
        for host in ('8.8.8.8:5000', '8.8.8.8', 'stream.example.com:5000', '[2606:4700:4700::1111]:5000'):
            self.assertIn(NOTICE, self.get('/login', host=host).get_data(as_text=True), host)

    def test_private_vpn_and_local_addresses_show_no_notice(self):
        for host in ('192.168.1.20:5000', '10.8.0.1:5000', '172.16.4.4:5000', '100.64.1.2:5000', '127.0.0.1:5000',
                     'localhost:5000', '[fd12:3456::1]:5000', '169.254.1.1:5000'):
            self.assertNotIn(NOTICE, self.get('/login', host=host).get_data(as_text=True), host)

    def test_https_shows_no_notice(self):
        r = self.get('/login', host='stream.example.com', base='https://')
        self.assertNotIn(NOTICE, r.get_data(as_text=True))

    def test_proxy_on_this_box_saying_https_shows_no_notice(self):
        client = self.m.app.test_client()
        r = client.get('/login', base_url='http://stream.example.com', headers={'X-Forwarded-Proto': 'https'},
                       environ_overrides={'REMOTE_ADDR': '127.0.0.1'})
        self.assertNotIn(NOTICE, r.get_data(as_text=True))

    def test_header_from_another_address_is_not_believed(self):
        client = self.m.app.test_client()
        r = client.get('/login', base_url='http://stream.example.com', headers={'X-Forwarded-Proto': 'https'},
                       environ_overrides={'REMOTE_ADDR': '198.51.100.7'})
        self.assertIn(NOTICE, r.get_data(as_text=True))


class InfraTakAndInstallerLines(unittest.TestCase):
    def test_listen_line_and_default_address_are_unchanged(self):
        # infra-TAK rewrites this exact text, and a stand-alone box on a LAN uses http://<ip>:5000 (ops #2845 item 4:
        # the default address is NOT changed; the Caddy script moves it to 127.0.0.1 once HTTPS works).
        with open(os.path.join(HERE, '..', 'config-editor', 'mediamtx_config_editor.py'), encoding='utf-8') as f:
            text = f.read()
        self.assertIn("app.run(host='0.0.0.0', port=5000, debug=False)", text)
        self.assertIn("DEFAULT_WEB_IP = '0.0.0.0'", text)


if __name__ == '__main__':
    unittest.main()
