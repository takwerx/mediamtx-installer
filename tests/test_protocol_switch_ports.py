"""Protocols tab switches: a port another program holds, and MediaMTX that does not stay up.

Why: on infra-TAK, CloudTAK's media container publishes 8189/udp and 8189/tcp, the same ports as
MediaMTX's WebRTC default. Turning WebRTC on wrote `webrtc: yes`, `systemctl restart` returned 0,
and the console said "WEBRTC enabled". MediaMTX then exited one second later
(`ERR listen udp :8189: bind: address already in use`) and systemd restarted it in a loop, so every
stream on the box stopped, not only WebRTC.

What is checked:
  - Every protocol (rtsp, rtmp, hls, webrtc, srt) goes on and off through the switch on the config the
    Ubuntu installer writes, and the file follows.
  - Turning a protocol on while another program holds one of its ports is refused: HTTP 409, the
    file unchanged, no firewall call, a message that names the port and what to do.
  - A protocol that is already on is not checked (MediaMTX itself holds its ports).
  - The real port check sees a real UDP and TCP listener.
  - When MediaMTX was running and does not stay up after the restart, the previous mediamtx.yml is
    put back, MediaMTX restarted, and the switch reports the failure instead of success. The firewall
    is not changed.
  - The WebRTC firewall rule follows webrtcLocalUDPAddress, so a box that moved WebRTC off 8189
    opens the port MediaMTX really uses.

Run: python3 -I -m pytest tests/test_protocol_switch_ports.py -q   (needs flask, ruamel.yaml, psutil, pytest)
Proof that it fails without the change: MTX_EDITOR_UNDER_TEST=/path/to/old/mediamtx_config_editor.py
"""
import os
import re
import socket
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_download_pins  # noqa: E402
from test_download_pins import EditorTestCase  # noqa: E402

if os.environ.get('MTX_EDITOR_UNDER_TEST'):
    test_download_pins.EDITOR = os.environ['MTX_EDITOR_UNDER_TEST']

INSTALLER = os.path.join(HERE, '..', 'ubuntu-22.04', 'Ubuntu_22.04_MediaMTX_install.sh')
PROTOCOLS = ('rtsp', 'rtmp', 'hls', 'webrtc', 'srt')


def ubuntu_template():
    """The mediamtx.yml the Ubuntu installer writes (the heredoc between the CONFIGEOF markers)."""
    with open(INSTALLER) as f:
        text = f.read()
    start = text.index("<< 'CONFIGEOF'\n") + len("<< 'CONFIGEOF'\n")
    return text[start:text.index('\nCONFIGEOF\n', start) + 1]


def line_of(text, key):
    m = re.search(rf'^{key}:\s*(.*)$', text, re.M)
    return m.group(1).strip() if m else None


def set_line(text, key, value):
    return re.sub(rf'^{key}:.*$', f'{key}: {value}', text, count=1, flags=re.M)


class ProtocolSwitch(EditorTestCase):
    def setUp(self):
        super().setUp()
        self.mod.CONFIG_FILE = os.path.join(self._tmp.name, 'mediamtx.yml')
        self.mod.BACKUP_DIR = self._tmp.name
        self.mod.time.sleep = lambda *a, **k: None
        self.restarts = []
        self.mod.mtx_restart_checked = lambda *a, **k: self.restarts.append('restart')
        self.mod.mtx_restart_warning = lambda *a, **k: self.restarts.append('restart') or ''
        self.fw = []
        self.mod.fw_apply = lambda changes: self.fw.extend(changes) or []
        self.mod.mtx_unit_state = lambda: 'active'
        self.stays_up = [True]
        self.mod.mtx_wait_active = lambda *a, **k: (self.stays_up.pop(0) if self.stays_up else True, 'x')
        self.held = set()     # (port, kind) another program holds
        self.mod.listener_in_use = lambda port, kind='tcp', host='': (str(port), kind) in self.held
        self.put(ubuntu_template())

    def put(self, text):
        with open(self.mod.CONFIG_FILE, 'w') as f:
            f.write(text)

    def cfg(self):
        with open(self.mod.CONFIG_FILE) as f:
            return f.read()

    def toggle(self, protocol, enabled):
        resp = self.client.post('/api/protocols/toggle', json={'protocol': protocol, 'enabled': enabled})
        return resp.status_code, resp.get_json()

    # --- every protocol on and off ---------------------------------------------------------------

    def test_every_protocol_goes_on_and_off(self):
        for protocol in PROTOCOLS:
            for enabled in (True, False, True, False):
                with self.subTest(protocol=protocol, enabled=enabled):
                    status, body = self.toggle(protocol, enabled)
                    self.assertEqual(status, 200, body)
                    self.assertTrue(body['success'], body)
                    self.assertEqual(line_of(self.cfg(), protocol), 'yes' if enabled else 'no')
                    self.assertEqual(self.mod.read_yaml_flag(protocol), enabled)

    # --- a port another program holds ------------------------------------------------------------

    def test_webrtc_refused_when_8189_udp_is_taken(self):
        self.held.add(('8189', 'udp'))
        before = self.cfg()
        status, body = self.toggle('webrtc', True)
        self.assertEqual(status, 409)
        self.assertFalse(body['success'])
        self.assertIn('8189/udp', body['error'])
        self.assertIn('webrtcLocalUDPAddress', body['error'])
        self.assertIn('CloudTAK', body['error'])
        self.assertIn('nothing was changed', body['error'])
        self.assertEqual(self.cfg(), before)
        self.assertEqual(self.fw, [])
        self.assertEqual(self.restarts, [])

    def test_webrtc_goes_on_after_the_udp_port_is_moved(self):
        self.held.add(('8189', 'udp'))
        self.put(set_line(ubuntu_template(), 'webrtcLocalUDPAddress', ':8190'))
        status, body = self.toggle('webrtc', True)
        self.assertEqual(status, 200, body)
        self.assertEqual(line_of(self.cfg(), 'webrtc'), 'yes')
        self.assertIn(('allow', '8190', 'udp'), self.fw)
        self.assertNotIn(('allow', '8189', 'udp'), self.fw)

    def test_webrtc_tcp_option_port_is_checked_too(self):
        self.held.add(('8189', 'tcp'))
        self.put(set_line(ubuntu_template(), 'webrtcLocalTCPAddress', ':8189'))
        status, body = self.toggle('webrtc', True)
        self.assertEqual(status, 409)
        self.assertIn('8189/tcp', body['error'])
        # Off (the template's ''), the TCP listener is not opened, so a held 8189/tcp does not matter.
        self.put(ubuntu_template())
        self.assertEqual(self.toggle('webrtc', True)[0], 200)

    def test_every_protocol_refused_on_its_own_port(self):
        ports = {'rtsp': ('8554', 'tcp'), 'rtmp': ('1935', 'tcp'), 'hls': ('8888', 'tcp'),
                 'webrtc': ('8889', 'tcp'), 'srt': ('8890', 'udp')}
        for protocol, held in ports.items():
            with self.subTest(protocol=protocol):
                self.put(set_line(ubuntu_template(), protocol, 'no'))
                before = self.cfg()
                self.held = {held}
                status, body = self.toggle(protocol, True)
                self.assertEqual(status, 409, body)
                self.assertIn(f'{held[0]}/{held[1]}', body['error'])
                self.assertEqual(self.cfg(), before)

    def test_a_protocol_already_on_is_not_checked(self):
        self.held.add(('8554', 'tcp'))            # MediaMTX itself holds it
        self.assertEqual(line_of(self.cfg(), 'rtsp'), 'yes')
        self.assertEqual(self.toggle('rtsp', True)[0], 200)

    def test_turning_off_is_never_refused(self):
        self.held = {('8554', 'tcp'), ('8890', 'udp'), ('8888', 'tcp')}
        for protocol in ('rtsp', 'srt', 'hls'):
            self.assertEqual(self.toggle(protocol, False)[0], 200)

    def test_rtsp_udp_listeners_are_checked_only_with_udp_transport(self):
        self.held.add(('8000', 'udp'))
        self.put(set_line(ubuntu_template(), 'rtsp', 'no'))           # template: rtspTransports: [tcp]
        self.assertEqual(self.toggle('rtsp', True)[0], 200)
        self.put(set_line(set_line(ubuntu_template(), 'rtsp', 'no'), 'rtspTransports', '[udp, tcp]'))
        status, body = self.toggle('rtsp', True)
        self.assertEqual(status, 409)
        self.assertIn('8000/udp', body['error'])

    def test_port_check_sees_real_listeners(self):
        mod = test_download_pins.load_editor(self._tmp.name + '/real')
        for kind, sock_type in (('udp', socket.SOCK_DGRAM), ('tcp', socket.SOCK_STREAM)):
            with self.subTest(kind=kind):
                s = socket.socket(socket.AF_INET, sock_type)
                s.bind(('', 0))
                if kind == 'tcp':
                    s.listen(1)
                port = s.getsockname()[1]
                try:
                    self.assertTrue(mod.listener_in_use(port, kind))
                finally:
                    s.close()
                self.assertFalse(mod.listener_in_use(port, kind))

    # --- MediaMTX does not stay up ---------------------------------------------------------------

    def test_rolls_back_when_mediamtx_does_not_stay_up(self):
        before = self.cfg()
        self.stays_up = [False, True]            # flaps after the change, comes back after the rollback
        status, body = self.toggle('webrtc', True)
        self.assertEqual(status, 500)
        self.assertFalse(body['success'])
        self.assertTrue(body['rolled_back'])
        self.assertIn('did not stay running with WEBRTC on', body['error'])
        self.assertIn('running again with the previous settings', body['error'])
        self.assertEqual(self.cfg(), before)
        self.assertEqual(len(self.restarts), 2)
        self.assertEqual(self.fw, [])

    def test_rollback_that_does_not_come_back_says_so(self):
        self.stays_up = [False, False]
        status, body = self.toggle('srt', False)
        self.assertEqual(status, 500)
        self.assertIn('did not come back up either', body['error'])
        self.assertEqual(line_of(self.cfg(), 'srt'), 'yes')

    def test_not_checked_when_mediamtx_was_not_running(self):
        self.mod.mtx_unit_state = lambda: 'inactive'
        self.stays_up = [False]
        status, body = self.toggle('webrtc', True)
        self.assertEqual(status, 200, body)
        self.assertEqual(line_of(self.cfg(), 'webrtc'), 'yes')
