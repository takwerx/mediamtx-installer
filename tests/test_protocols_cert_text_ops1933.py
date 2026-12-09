"""The Protocols tab tells the truth about certificates (ops #1933).

Why: on a box in infra-TAK's Custom Certificate mode, the RTSPS, HLS and RTMPS blocks all said
"Certificates Not Configured: Run the Caddy installer ... Let's Encrypt". That sent the user to a
fix that does not apply (there is no Let's Encrypt certificate in custom mode) and called HLS
broken when Caddy was already serving its HTTPS. Now:
  - RTSPS / RTMPS with a certificate set: the "no certificate" note is not on the page.
  - RTSPS / RTMPS with none: the note names what to do on infra-TAK and on a stand-alone box.
  - HLS with no certificate here: no "not configured" warning; it says Caddy serves the HTTPS.

Run: python3 -I -m pytest tests/test_protocols_cert_text_ops1933.py -q   (needs flask, ruamel.yaml, psutil)
Proof that it fails without the fix: MTX_EDITOR_UNDER_TEST=/path/to/old/mediamtx_config_editor.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_download_pins  # noqa: E402
from test_download_pins import EditorTestCase  # noqa: E402

if os.environ.get('MTX_EDITOR_UNDER_TEST'):
    test_download_pins.EDITOR = os.environ['MTX_EDITOR_UNDER_TEST']

BASE = """logLevel: info
rtspAddress: :8554
rtspsAddress: :8322
rtspEncryption: "optional"
rtmpEncryption: "optional"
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
CERT = '/usr/local/etc/mediamtx-certs/custom.crt'
KEY = '/usr/local/etc/mediamtx-certs/custom.key'
OLD_TEXT = 'Certificates Not Configured'
OLD_ADVICE = "Let's Encrypt certificates for"


class ProtocolsCertText(EditorTestCase):
    def setUp(self):
        super().setUp()
        self.mod.CONFIG_FILE = os.path.join(self._tmp.name, 'mediamtx.yml')
        self.mod.time.sleep = lambda *a, **k: None

    def page(self, extra=''):
        with open(self.mod.CONFIG_FILE, 'w') as f:
            f.write(BASE + extra)
        resp = self.client.get('/')
        self.assertEqual(resp.status_code, 200)
        return resp.get_data(as_text=True)

    def test_certificates_set_for_rtsp_and_rtmp_show_configured_and_no_warning(self):
        html = self.page(f'rtspServerCert: {CERT}\nrtspServerKey: {KEY}\n'
                         f'rtmpServerCert: {CERT}\nrtmpServerKey: {KEY}\n')
        self.assertNotIn('No certificate set for RTSPS', html)
        self.assertNotIn('No certificate set for RTMPS', html)
        self.assertGreaterEqual(html.count('Certificates Configured'), 2)

    def test_no_certificate_for_rtsp_and_rtmp_says_what_to_do_not_only_the_caddy_installer(self):
        html = self.page()
        for name in ('RTSPS', 'RTMPS'):
            self.assertIn('No certificate set for %s' % name, html)
        self.assertIn('uploaded as a custom certificate', html)
        self.assertIn('stand-alone box, run the Caddy installer', html)

    def test_hls_without_a_certificate_here_is_not_called_not_configured(self):
        # RTSP and RTMP wired, HLS not: the custom-certificate box after the console wired it
        html = self.page(f'rtspServerCert: {CERT}\nrtspServerKey: {KEY}\n'
                         f'rtmpServerCert: {CERT}\nrtmpServerKey: {KEY}\n')
        self.assertIn('HLS HTTPS is served by Caddy', html)
        self.assertNotIn(OLD_TEXT, html)
        self.assertNotIn(OLD_ADVICE, html)

    def test_hls_with_a_certificate_still_shows_configured(self):
        html = self.page(f'hlsServerCert: {CERT}\nhlsServerKey: {KEY}\nhlsEncryption: yes\n')
        self.assertNotIn('HLS HTTPS is served by Caddy', html)
        self.assertIn('Certificates Configured', html)
