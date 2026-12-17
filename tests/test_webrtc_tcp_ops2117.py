"""Protocols tab: WebRTC over TCP for networks that pass no UDP (mediamtx-installer #127, ops #2117).

Why: behind a gateway that carries no UDP (an Azure Application Gateway, for example) WebRTC signalling
works through the console's /whep/ proxy, but ICE never connects on UDP 8189 and the player always falls
back to HLS. MediaMTX can take ICE over TCP (`webrtcLocalTCPAddress`). Before this change an operator had
to add that line by hand in Advanced YAML and open the port in the host firewall by hand.

What is checked:
  - The Protocols page has the checkbox, ticked only when the line holds an address.
  - Ticked + saved: `webrtcLocalTCPAddress: :8189` is in mediamtx.yml (line replaced, or added when the
    file has none) and 8189/tcp is opened while WebRTC is on.
  - Unticked + saved on a box where it was on: the line goes back to upstream's default `''` and
    8189/tcp is closed. Unticked on a box where it was off: no TCP firewall call at all (on infra-TAK,
    CloudTAK's own media server can hold 8189/tcp and needs its rule).
  - A post without the field (not this form) changes nothing.
  - With WebRTC off, the save writes the line but leaves the firewall to the WebRTC switch, which then
    opens and closes 8189/tcp together with 8189/udp.
  - A value written by hand (another port) is kept, and that port is opened.
  - Refused, file unchanged: MediaMTX older than v1.3.0 (no such key, it would not start) and a port
    another program already holds (MediaMTX would not start, and every stream would stop).

Run: python3 -I -m pytest tests/test_webrtc_tcp_ops2117.py -q   (needs flask, ruamel.yaml, psutil, pytest)
Proof that it fails without the change: MTX_EDITOR_UNDER_TEST=/path/to/old/mediamtx_config_editor.py
"""
import os
import socket
import sys
from urllib.parse import unquote

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_download_pins  # noqa: E402
from test_download_pins import EditorTestCase  # noqa: E402

if os.environ.get('MTX_EDITOR_UNDER_TEST'):
    test_download_pins.EDITOR = os.environ['MTX_EDITOR_UNDER_TEST']

# The lines around the WebRTC listeners as our Ubuntu template writes them.
UBUNTU = """logLevel: info
rtspAddress: :8554
hlsAddress: :8888
srtAddress: :8890
webrtc: {webrtc}
webrtcAddress: 127.0.0.1:8889
webrtcEncryption: no
webrtcLocalUDPAddress: :8189
webrtcLocalTCPAddress: {tcp}
webrtcAdditionalHosts: []
pathDefaults:
  overridePublisher: yes
  srtPublishPassphrase:
  srtReadPassphrase:

paths:
  all_others:
"""
# infra-TAK style: no WebRTC listener lines at all.
BARE = """logLevel: info
webrtc: yes
webrtcAddress: 127.0.0.1:8889
pathDefaults:
  rtspDemuxMpegts: true

paths:
  all_others:
"""


def line_of(text, key):
    for line in text.splitlines():
        if line.startswith(key + ':'):
            return line.split(':', 1)[1].strip()
    return None


class WebRTCOverTCP(EditorTestCase):
    def setUp(self):
        super().setUp()
        self.mod.CONFIG_FILE = os.path.join(self._tmp.name, 'mediamtx.yml')
        self.mod.BACKUP_DIR = self._tmp.name
        self.mod.time.sleep = lambda *a, **k: None
        self.mod.mtx_restart_checked = lambda *a, **k: None
        self.mod.mtx_restart_warning = lambda *a, **k: ''
        self.fw = []
        self.mod.fw_apply = lambda changes: self.fw.extend(changes) or []
        self.mod.mtx_binary_version = lambda *a, **k: (1, 22, 1)
        self.mod.tcp_port_in_use = lambda port: False

    def put(self, text):
        with open(self.mod.CONFIG_FILE, 'w') as f:
            f.write(text)

    def cfg(self):
        with open(self.mod.CONFIG_FILE) as f:
            return f.read()

    def save(self, *choice, **extra):
        data = {'current_tab': 'protocols'}
        data.update(extra)
        if choice:
            data['webrtcLocalTCP'] = list(choice)
        resp = self.client.post('/save_protocols', data=data)
        self.assertEqual(resp.status_code, 302)
        return unquote(resp.headers['Location'])

    def tcp_rules(self):
        return [c for c in self.fw if c[2] == 'tcp']

    # --- the page --------------------------------------------------------------------------------

    def page(self):
        resp = self.client.get('/?tab=protocols')
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        i = html.index('name="webrtcLocalTCP" value="yes"')
        return html, html[i:html.index('>', i)]

    def test_page_has_the_checkbox_ticked_only_when_on(self):
        self.put(UBUNTU.format(webrtc='yes', tcp="''"))
        html, box = self.page()
        self.assertIn('Also allow WebRTC over TCP (port 8189)', html)
        self.assertIn('name="webrtcLocalTCP" value="no"', html)      # the hidden "no" so an unticked box posts
        self.assertNotIn('checked', box)
        self.assertIn('Starlink', html)                                 # the help text says when UDP is better
        self.put(UBUNTU.format(webrtc='yes', tcp=':8189'))
        self.assertIn('checked', self.page()[1])
        self.put(UBUNTU.format(webrtc='yes', tcp='""'))                # Rocky's upstream copy quotes it this way
        self.assertNotIn('checked', self.page()[1])

    # --- saving ----------------------------------------------------------------------------------

    def test_ticked_writes_the_listener_and_opens_8189_tcp(self):
        self.put(UBUNTU.format(webrtc='yes', tcp="''"))
        msg = self.save('no', 'yes')
        self.assertIn('saved', msg)
        self.assertEqual(line_of(self.cfg(), 'webrtcLocalTCPAddress'), ':8189')
        self.assertEqual(line_of(self.cfg(), 'webrtcLocalUDPAddress'), ':8189')   # UDP stays as it was
        self.assertEqual(self.tcp_rules(), [('allow', '8189', 'tcp')])
        self.assertEqual(self.mod.load_config()['webrtcLocalTCPAddress'], ':8189')

    def test_ticked_adds_the_line_when_the_file_has_none(self):
        self.put(BARE)
        self.save('no', 'yes')
        text = self.cfg()
        self.assertEqual(line_of(text, 'webrtcLocalTCPAddress'), ':8189')
        self.assertLess(text.index('webrtcLocalTCPAddress'), text.index('paths:'))
        self.assertEqual(self.mod.load_config()['webrtcLocalTCPAddress'], ':8189')
        self.assertEqual(self.tcp_rules(), [('allow', '8189', 'tcp')])

    def test_unticked_turns_it_off_and_closes_8189_tcp(self):
        self.put(UBUNTU.format(webrtc='yes', tcp=':8189'))
        self.save('no')
        self.assertEqual(line_of(self.cfg(), 'webrtcLocalTCPAddress'), "''")
        self.assertEqual(self.mod.load_config()['webrtcLocalTCPAddress'], '')
        self.assertEqual(self.tcp_rules(), [('delete', '8189', 'tcp')])

    def test_unticked_on_a_box_where_it_was_off_never_touches_8189_tcp(self):
        for tcp in ("''", '""'):
            with self.subTest(tcp=tcp):
                self.fw.clear()
                self.put(UBUNTU.format(webrtc='yes', tcp=tcp))
                before = self.cfg()
                self.save('no')
                self.assertEqual(self.cfg(), before)
                self.assertEqual(self.tcp_rules(), [])
        self.put(BARE)
        self.save('no')
        self.assertIsNone(line_of(self.cfg(), 'webrtcLocalTCPAddress'))   # no line is already off
        self.assertEqual(self.tcp_rules(), [])

    def test_a_post_without_the_field_changes_nothing(self):
        for tcp in ("''", ':8189'):
            with self.subTest(tcp=tcp):
                self.fw.clear()
                self.put(UBUNTU.format(webrtc='yes', tcp=tcp))
                self.save()
                self.assertEqual(line_of(self.cfg(), 'webrtcLocalTCPAddress'), tcp)
                self.assertEqual(self.tcp_rules(), [])

    def test_with_webrtc_off_the_line_is_saved_and_the_firewall_left_alone(self):
        self.put(UBUNTU.format(webrtc='no', tcp="''"))
        self.save('no', 'yes')
        self.assertEqual(line_of(self.cfg(), 'webrtcLocalTCPAddress'), ':8189')
        self.assertEqual(self.tcp_rules(), [])
        self.save('no')
        self.assertEqual(line_of(self.cfg(), 'webrtcLocalTCPAddress'), "''")
        self.assertEqual(self.tcp_rules(), [])

    def test_a_hand_written_port_is_kept_and_opened(self):
        self.put(UBUNTU.format(webrtc='yes', tcp=':8190'))
        html, box = self.page()
        self.assertIn('checked', box)
        self.save('no', 'yes')
        self.assertEqual(line_of(self.cfg(), 'webrtcLocalTCPAddress'), ':8190')
        self.assertEqual(self.tcp_rules(), [('allow', '8190', 'tcp')])
        self.fw.clear()
        self.save('no')
        self.assertEqual(self.tcp_rules(), [('delete', '8190', 'tcp')])

    # --- refused ---------------------------------------------------------------------------------

    def test_refused_on_mediamtx_older_than_1_3_0(self):
        self.mod.mtx_binary_version = lambda *a, **k: (1, 2, 1)
        self.put(UBUNTU.format(webrtc='yes', tcp="''"))
        before = self.cfg()
        msg = self.save('no', 'yes')
        self.assertIn('needs MediaMTX v1.3.0 or newer', msg)
        self.assertIn('v1.2.1', msg)
        self.assertEqual(self.cfg(), before)
        self.assertEqual(self.fw, [])
        self.mod.mtx_binary_version = lambda *a, **k: (1, 3, 0)
        self.save('no', 'yes')
        self.assertEqual(line_of(self.cfg(), 'webrtcLocalTCPAddress'), ':8189')

    def test_refused_when_another_program_holds_the_port(self):
        self.mod.tcp_port_in_use = lambda port: str(port) == '8189'
        self.put(UBUNTU.format(webrtc='no', tcp="''"))
        before = self.cfg()
        msg = self.save('no', 'yes')
        self.assertIn('8189/tcp is already used by another program', msg)
        self.assertEqual(self.cfg(), before)
        self.assertEqual(self.fw, [])
        # Already on: MediaMTX itself holds the port, so saving again is not refused.
        self.put(UBUNTU.format(webrtc='yes', tcp=':8189'))
        msg = self.save('no', 'yes')
        self.assertNotIn('already used', msg)

    def test_port_check_sees_a_real_listener(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        # Every address, like MediaMTX: a wildcard probe next to a loopback-only listener is refused
        # on Linux but allowed on macOS, so a loopback listener would make this test OS-dependent.
        s.bind(('', 0))
        s.listen(1)
        port = s.getsockname()[1]
        try:
            self.assertTrue(test_download_pins.load_editor(self._tmp.name + '/b').tcp_port_in_use(port))
        finally:
            s.close()
        self.assertFalse(test_download_pins.load_editor(self._tmp.name + '/c').tcp_port_in_use(port))

    def test_time_wait_on_the_port_does_not_refuse_the_option(self):
        """ops #2224: a viewer just closed a session on the port, so it only holds TIME_WAIT sockets for
        about 60 s. MediaMTX (Go, SO_REUSEADDR) still starts, so the tick must not be refused."""
        from test_protocol_switch_ports import make_time_wait
        port = make_time_wait()
        real = test_download_pins.load_editor(self._tmp.name + '/d')
        self.mod.tcp_port_in_use = real.tcp_port_in_use          # the real check, not the stub
        self.mod.WEBRTC_TCP_PORT = str(port)
        self.put(UBUNTU.format(webrtc='no', tcp="''"))
        msg = self.save('no', 'yes')
        self.assertNotIn('already used', msg)
        self.assertEqual(line_of(self.cfg(), 'webrtcLocalTCPAddress'), ':%d' % port)
        # A live listener on that port is still refused.
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(('', 0))
        s.listen(1)
        try:
            self.mod.WEBRTC_TCP_PORT = str(s.getsockname()[1])
            self.put(UBUNTU.format(webrtc='no', tcp="''"))
            before = self.cfg()
            self.assertIn('already used by another program', self.save('no', 'yes'))
            self.assertEqual(self.cfg(), before)
        finally:
            s.close()

    # --- the WebRTC switch -----------------------------------------------------------------------

    def toggle(self, enabled):
        resp = self.client.post('/api/protocols/toggle', json={'protocol': 'webrtc', 'enabled': enabled})
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))

    def test_webrtc_switch_opens_and_closes_8189_tcp_only_with_the_option(self):
        self.put(UBUNTU.format(webrtc='no', tcp=':8189'))
        self.toggle(True)
        self.assertIn(('allow', '8189', 'udp'), self.fw)
        self.assertIn(('allow', '8189', 'tcp'), self.fw)
        self.fw.clear()
        self.toggle(False)
        self.assertIn(('delete', '8189', 'udp'), self.fw)
        self.assertIn(('delete', '8189', 'tcp'), self.fw)
        self.fw.clear()
        self.put(UBUNTU.format(webrtc='no', tcp="''"))
        self.toggle(True)
        self.toggle(False)
        self.assertEqual(self.tcp_rules(), [])
        self.assertIn(('allow', '8189', 'udp'), self.fw)

    def test_firewall_tab_names_both_webrtc_ports(self):
        self.assertEqual(self.mod.KNOWN_PORTS['8189/udp'][0], 'WebRTC media')
        self.assertEqual(self.mod.KNOWN_PORTS['8189/tcp'][0], 'WebRTC media over TCP')
