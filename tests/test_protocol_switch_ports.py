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
  - On infra-TAK (ops #2123, #2266) CloudTAK Go Live holds 8189 until infra-TAK sees `webrtc: yes` in
    mediamtx.yml (or the signal file `mediamtx-webrtc-wanted`) and moves Go Live to 8190. There the
    switch makes the signal file, waits for 8189 to be free, writes `webrtc: yes` and restarts MediaMTX.
    An infra-TAK that ignores the signal file gets `webrtc: yes` after 30 s, but with MediaMTX stopped
    first: MediaMTX reloads its file by itself and exits when 8189 is held (ops #2224). It starts again
    when 8189 is free, or at once on the old file when it never is. Any other port in the way is
    refused at once, as on any box.
  - A port that only has TIME_WAIT sockets left (a viewer or publisher just closed a connection the
    server side closed first) is free: MediaMTX (Go) sets SO_REUSEADDR and starts, so the check must
    not refuse (ops #2224). Real sockets, every switch that listens on TCP, and a live listener of
    every kind (plain, SO_REUSEADDR, dual-stack) is still found.
  - The WebRTC firewall rule follows webrtcLocalUDPAddress, so a box that moved WebRTC off 8189
    opens the port MediaMTX really uses.

Run: python3 -I -m pytest tests/test_protocol_switch_ports.py -q   (needs flask, ruamel.yaml, psutil, pytest)
Proof that it fails without the change: MTX_EDITOR_UNDER_TEST=/path/to/old/mediamtx_config_editor.py
"""
import errno
import os
import re
import socket
import subprocess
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


def make_time_wait(port=0):
    """Leave `port` (0 = pick one) on 127.0.0.1 with only a TIME_WAIT socket, as after a viewer
    closed: a client connects, the SERVER side closes first (that side gets TIME_WAIT), nothing
    listens afterwards. Returns the port. Proves the state first: a plain bind must still fail."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(('127.0.0.1', port))
    srv.listen(1)
    port = srv.getsockname()[1]
    cli = socket.create_connection(('127.0.0.1', port))
    conn, _ = srv.accept()
    conn.close()                    # server closes first -> TIME_WAIT on the server's port
    cli.recv(1)                     # sees the close
    cli.close()
    srv.close()
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)     # no SO_REUSEADDR: what the old check did
    try:
        probe.bind(('', port))
    except OSError as e:
        assert e.errno == errno.EADDRINUSE, e
    else:
        raise AssertionError('test setup: no TIME_WAIT left on port %d' % port)
    finally:
        probe.close()
    return port


def free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


class SwitchBase(EditorTestCase):
    """Shared setup: no tests here."""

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



class ProtocolSwitch(SwitchBase):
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


class TimeWaitIsNotInUse(SwitchBase):
    """ops #2224: after a viewer disconnected, the port is only in TIME_WAIT for about 60 s. MediaMTX
    still starts (Go sets SO_REUSEADDR), so the console must not say "already used by another program"."""

    def setUp(self):
        super().setUp()
        self.real = test_download_pins.load_editor(self._tmp.name + '/real')
        self.mod.listener_in_use = self.real.listener_in_use       # the real check, not the stub

    def test_time_wait_is_free_for_every_way_of_asking(self):
        port = make_time_wait()
        for host in ('', '0.0.0.0', '127.0.0.1', '::'):
            with self.subTest(host=host):
                self.assertFalse(self.real.listener_in_use(port, 'tcp', host))
        self.assertFalse(self.real.tcp_port_in_use(port))

    def test_a_live_listener_of_every_kind_is_still_found(self):
        def live(family, reuse, v6only=None, host=''):
            s = socket.socket(family, socket.SOCK_STREAM)
            if reuse:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if v6only is not None:
                s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, v6only)
            s.bind((host, 0))
            s.listen(1)
            return s
        kinds = [('plain', lambda: live(socket.AF_INET, False)),
                 ('reuseaddr (like Go)', lambda: live(socket.AF_INET, True)),
                 ('loopback only', lambda: live(socket.AF_INET, True, host='127.0.0.1'))]
        try:
            socket.socket(socket.AF_INET6, socket.SOCK_STREAM).close()
            kinds += [('dual-stack', lambda: live(socket.AF_INET6, True, 0, '::')),
                      ('ipv6 only', lambda: live(socket.AF_INET6, True, 1, '::'))]
        except OSError:
            pass                                    # no IPv6 on this machine
        for name, make in kinds:
            with self.subTest(listener=name):
                try:
                    s = make()
                except OSError:
                    continue                        # this machine cannot make that kind
                try:
                    port = s.getsockname()[1]
                    host = '127.0.0.1' if name == 'loopback only' else ''
                    if name == 'ipv6 only':
                        host = '::'
                    self.assertTrue(self.real.listener_in_use(port, 'tcp', host))
                finally:
                    s.close()

    def test_a_live_listener_on_a_port_that_also_has_time_wait_is_found(self):
        port = make_time_wait()
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(('127.0.0.1', port))
        s.listen(1)
        try:
            self.assertTrue(self.real.listener_in_use(port, 'tcp', '127.0.0.1'))
            if sys.platform.startswith('linux'):
                # A wildcard bind next to a loopback listener is refused on Linux (the servers we
                # ship on); macOS allows it, so this line is checked on Linux only.
                self.assertTrue(self.real.listener_in_use(port, 'tcp', ''))
        finally:
            s.close()

    def test_udp_is_not_shared(self):
        a = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        a.bind(('', 0))
        try:
            self.assertTrue(self.real.listener_in_use(a.getsockname()[1], 'udp'))
        finally:
            a.close()

    def test_every_tcp_switch_turns_on_over_time_wait(self):
        """rtsp, rtmp, hls and webrtc: each TCP listener it opens has TIME_WAIT left on its port."""
        fields = {'rtsp': ['rtspAddress'], 'rtmp': ['rtmpAddress'], 'hls': ['hlsAddress'],
                  'webrtc': ['webrtcAddress', 'webrtcLocalTCPAddress']}
        for protocol, keys in fields.items():
            with self.subTest(protocol=protocol):
                text = set_line(ubuntu_template(), protocol, 'no')
                ports = {}
                for key in keys:
                    ports[key] = make_time_wait()
                    text = set_line(text, key, ':%d' % ports[key])
                if protocol == 'webrtc':
                    text = set_line(text, 'webrtcLocalUDPAddress', ':%d' % free_port())
                self.put(text)
                status, body = self.toggle(protocol, True)
                self.assertEqual(status, 200, body)
                self.assertTrue(body['success'], body)
                self.assertEqual(line_of(self.cfg(), protocol), 'yes')

    def test_the_check_still_refuses_a_live_holder_next_to_time_wait(self):
        text = set_line(ubuntu_template(), 'webrtc', 'no')
        tw = make_time_wait()
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(('', 0))
        s.listen(1)
        try:
            text = set_line(text, 'webrtcAddress', ':%d' % tw)
            text = set_line(text, 'webrtcLocalTCPAddress', ':%d' % s.getsockname()[1])
            text = set_line(text, 'webrtcLocalUDPAddress', ':%d' % free_port())
            self.put(text)
            before = self.cfg()
            status, body = self.toggle('webrtc', True)
            self.assertEqual(status, 409, body)
            self.assertIn('/tcp (webrtcLocalTCPAddress)', body['error'])
            self.assertEqual(self.cfg(), before)
        finally:
            s.close()


class InfraTakGoLiveHandoff(SwitchBase):
    """infra-TAK box: WebRTC on while CloudTAK Go Live holds 8189."""

    def setUp(self):
        super().setUp()
        self.mod.infra_tak_unit = lambda: True
        self.polls = []      # what infra-TAK could see at each look: (webrtc in mediamtx.yml, signal file there)
        self.unit = ['active']          # MediaMTX as systemd sees it
        self.systemctl = []             # stop / start calls
        self.unit_polls = []            # (webrtc in mediamtx.yml, MediaMTX state) at each look at 8189
        self.stop_fails = False

        def systemctl(action):
            self.systemctl.append(action)
            if action == 'stop' and self.stop_fails:
                return subprocess.CompletedProcess(['systemctl'], 1, b'', b'Access denied')
            self.unit[0] = 'active' if action == 'start' else 'inactive'
            return subprocess.CompletedProcess(['systemctl'], 0, b'', b'')
        self.mod.mtx_systemctl = systemctl

        def restart(*a, **k):
            self.restarts.append('restart')
            self.unit[0] = 'active'
        self.mod.mtx_restart_checked = restart
        self.mod.mtx_restart_warning = lambda *a, **k: restart() or ''

        def held_until(polls_left):
            def in_use(port, kind='tcp', host=''):
                if (str(port), kind) != ('8189', 'udp'):
                    return (str(port), kind) in self.held
                self.polls.append((line_of(self.cfg(), 'webrtc'), self.wanted()))
                self.unit_polls.append((line_of(self.cfg(), 'webrtc'), self.unit[0]))
                return len(self.polls) <= polls_left
            return in_use
        self.held_until = held_until

    def wanted(self):
        return os.path.exists(self.mod.webrtc_wanted_path())

    def test_signal_file_first_then_webrtc_on_without_a_crash(self):
        self.mod.listener_in_use = self.held_until(4)       # free after infra-TAK moves Go Live
        status, body = self.toggle('webrtc', True)
        self.assertEqual(status, 200, body)
        self.assertTrue(body['success'])
        # While 8189 was taken, mediamtx.yml still said no (MediaMTX reloads it by itself), and the
        # signal file asked infra-TAK to move Go Live.
        self.assertEqual(set(self.polls[1:]), {('no', True)})
        self.assertEqual(line_of(self.cfg(), 'webrtc'), 'yes')
        self.assertFalse(self.wanted())                     # the flag in the file carries it from here
        self.assertEqual(self.restarts, ['restart'])       # one restart, after the port was free
        self.assertIn(('allow', '8189', 'udp'), self.fw)

    def test_older_infra_tak_gets_the_flag_in_mediamtx_yml_after_30s(self):
        signal_polls = int(self.mod.WEBRTC_HANDOFF_SIGNAL_WAIT // self.mod.WEBRTC_HANDOFF_STEP) + 1
        self.mod.listener_in_use = self.held_until(signal_polls + 3)
        status, body = self.toggle('webrtc', True)
        self.assertEqual(status, 200, body)
        self.assertEqual(set(self.polls[1:signal_polls + 1]), {('no', True)})
        self.assertEqual(self.polls[signal_polls + 1][0], 'yes')
        self.assertEqual(line_of(self.cfg(), 'webrtc'), 'yes')
        self.assertFalse(self.wanted())

    def test_signal_file_cannot_be_made_falls_back_to_mediamtx_yml(self):
        self.mod.WEBRTC_WANTED_NAME = os.path.join('no-such-folder', 'mediamtx-webrtc-wanted')
        self.mod.listener_in_use = self.held_until(4)
        status, body = self.toggle('webrtc', True)
        self.assertEqual(status, 200, body)
        self.assertEqual(self.polls[1][0], 'yes')

    # --- an infra-TAK that ignores the signal file (ops #2224) ------------------------------------

    def test_flag_in_mediamtx_yml_never_meets_a_running_mediamtx_while_go_live_holds_8189(self):
        signal_polls = int(self.mod.WEBRTC_HANDOFF_SIGNAL_WAIT // self.mod.WEBRTC_HANDOFF_STEP) + 1
        self.mod.listener_in_use = self.held_until(signal_polls + 3)
        status, body = self.toggle('webrtc', True)
        self.assertEqual(status, 200, body)
        yes_polls = [p for p in self.unit_polls if p[0] == 'yes']
        self.assertTrue(yes_polls)                          # the older infra-TAK did see the flag
        # MediaMTX reloads mediamtx.yml by itself: with `webrtc: yes` in it and 8189 held it exits and
        # systemd restarts it in a loop. So it must be stopped for every look that sees the flag.
        self.assertEqual({p[1] for p in yes_polls}, {'inactive'}, self.unit_polls)
        self.assertEqual(self.systemctl, ['stop'])
        self.assertEqual(self.unit, ['active'])             # started again by the restart
        self.assertEqual(self.restarts, ['restart'])

    def test_no_stop_when_go_live_moves_on_the_signal_file(self):
        self.mod.listener_in_use = self.held_until(4)
        status, body = self.toggle('webrtc', True)
        self.assertEqual(status, 200, body)
        self.assertEqual(self.systemctl, [])

    def test_no_stop_when_mediamtx_was_not_running(self):
        self.mod.mtx_unit_state = lambda: 'inactive'
        signal_polls = int(self.mod.WEBRTC_HANDOFF_SIGNAL_WAIT // self.mod.WEBRTC_HANDOFF_STEP) + 1
        self.mod.listener_in_use = self.held_until(signal_polls + 3)
        status, body = self.toggle('webrtc', True)
        self.assertEqual(status, 200, body)
        self.assertEqual(self.systemctl, [])

    def test_stop_refused_changes_nothing(self):
        self.stop_fails = True
        self.mod.listener_in_use = self.held_until(10 ** 6)
        before = self.cfg()
        status, body = self.toggle('webrtc', True)
        self.assertEqual(status, 500)
        self.assertIn('Could not pause MediaMTX', body['error'])
        self.assertIn('Nothing was changed', body['error'])
        self.assertEqual(self.cfg(), before)
        self.assertFalse(self.wanted())
        self.assertEqual(self.unit, ['active'])
        self.assertEqual(self.fw, [])

    def test_error_while_paused_starts_mediamtx_again(self):
        self.mod.listener_in_use = self.held_until(10 ** 6)
        real, calls = self.mod.wait_for_ports_free, []

        def wait(*a, **k):
            calls.append(1)
            if len(calls) == 2:           # the second wait runs while MediaMTX is stopped
                raise RuntimeError('boom')
            return real(*a, **k)
        self.mod.wait_for_ports_free = wait
        status, body = self.toggle('webrtc', True)
        self.assertEqual(status, 500)
        self.assertEqual(self.systemctl, ['stop', 'start'])
        self.assertEqual(self.unit, ['active'])             # never left stopped
        self.assertFalse(self.wanted())

    def test_go_live_never_moves_file_goes_back_and_mediamtx_runs_again_at_once(self):
        self.mod.listener_in_use = self.held_until(10 ** 6)
        before = self.cfg()
        status, body = self.toggle('webrtc', True)
        self.assertEqual(status, 409)
        self.assertIn('CloudTAK Go Live still holds port 8189', body['error'])
        self.assertIn('Update infra-TAK', body['error'])
        self.assertIn('wait two minutes', body['error'])
        # The text says what happened to MediaMTX: paused for the wait, running again.
        self.assertIn('MediaMTX was paused for up to 60 seconds', body['error'])
        self.assertIn('running again with the old settings', body['error'])
        self.assertNotIn('kept running', body['error'])
        self.assertEqual(self.cfg(), before)
        self.assertFalse(self.wanted())                     # Go Live may go back to 8189
        self.assertEqual(self.systemctl, ['stop'])
        self.assertEqual(self.restarts, ['restart'])        # started again on the old file, once
        self.assertEqual(self.unit, ['active'])
        self.assertEqual({p[1] for p in self.unit_polls if p[0] == 'yes'}, {'inactive'})
        self.assertEqual(self.fw, [])
        self.assertLessEqual(len(self.polls), int(self.mod.WEBRTC_HANDOFF_WAIT // self.mod.WEBRTC_HANDOFF_STEP) + 3)

    def test_mediamtx_does_not_stay_up_removes_the_signal_file_too(self):
        self.mod.listener_in_use = self.held_until(2)
        self.stays_up = [False, True]
        before = self.cfg()
        status, body = self.toggle('webrtc', True)
        self.assertEqual(status, 500)
        self.assertTrue(body['rolled_back'])
        self.assertEqual(self.cfg(), before)
        self.assertFalse(self.wanted())

    def test_another_port_in_the_way_is_refused_at_once(self):
        self.held.add(('8889', 'tcp'))
        self.mod.listener_in_use = self.held_until(10 ** 6)
        status, body = self.toggle('webrtc', True)
        self.assertEqual(status, 409)
        self.assertIn('8889/tcp', body['error'])
        self.assertEqual(self.restarts, [])

    def test_not_infra_tak_is_refused_at_once(self):
        self.mod.infra_tak_unit = lambda: False
        self.mod.listener_in_use = self.held_until(10 ** 6)
        status, body = self.toggle('webrtc', True)
        self.assertEqual(status, 409)
        self.assertIn('8189/udp', body['error'])
        self.assertLessEqual(len(self.polls), 1)
        self.assertFalse(self.wanted())

    def test_turning_webrtc_off_needs_no_wait(self):
        self.put(set_line(ubuntu_template(), 'webrtc', 'yes'))
        self.mod.listener_in_use = self.held_until(10 ** 6)
        status, body = self.toggle('webrtc', False)
        self.assertEqual(status, 200, body)
        self.assertEqual(self.polls, [])
