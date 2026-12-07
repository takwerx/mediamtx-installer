"""Every console Save, with every value empty, missing and set (ops #1819).

Why: on Sat Dec 5 a user could not save an SRT passphrase or turn on secure RTSP. The Protocols save
crashed on a `rtspServerKey:` line with no value (YAML gives None, and None has no .strip()). Nothing
in the tests posted that form against that file. The tests that existed posted a few good values.

This file posts every field of each save that commit 6fd623c (Nov 10, "Harden the web console")
changed, against a mediamtx.yml where each optional line is MISSING, EMPTY (`key:`) or SET, and checks:
  - the answer says saved (or says plainly why not), never a Python error,
  - what was saved reads back from mediamtx.yml (and through the console's own reader),
  - a refused save leaves the file as it was,
  - the whole console page still renders for every one of those files.

Handlers covered (the list is in the PR): save_basic, save_protocols (+ set_listen_address),
save_hls, toggle_protocol, login, register, reset_password, change_password, add web user,
ku-band simulator on-for-source (+ the two root scripts), and the Install script's first login.
Also the Recording and Users tabs, which the issue asked for.

KNOWN_BUG tests: a case that fails on dev today is written as the test it should be, marked
`expectedFailure`, and names the ops issue that fixes it. When the fix lands the test passes and
unittest reports "unexpected success": take the marker off then.

Run: python3 -I -m pytest tests/test_settings_matrix_ops1819.py -q   (needs flask, ruamel.yaml, psutil)
"""
import json
import os
import re
import socket
import sys
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_download_pins import EditorTestCase  # noqa: E402
from test_console_security import run_sim_script  # noqa: E402

from ruamel.yaml import YAML  # noqa: E402

# Ops issues that own the bugs these tests expose (see KNOWN_BUG).
OPS_RTSPS_EMPTY_CERT = 'ops #1818'
OPS_PAGE_EMPTY_ADDRESS = 'ops #1862'
OPS_SILENT_NO_WRITE = 'ops #1863'

# A complete config: every key the three forms save is present.
BASE = """logLevel: info
readTimeout: 10s
writeTimeout: 10s
rtspAddress: :8554
rtspTransports: [tcp]
rtspEncryption: "no"
rtspsAddress: :8322
rtmpAddress: :1935
rtmpEncryption: "no"
rtmpsAddress: :1936
hls: yes
hlsAddress: :8888
hlsVariant: mpegts
hlsSegmentCount: 7
hlsSegmentDuration: 1s
hlsPartDuration: 200ms
hlsSegmentMaxSize: 50M
hlsAlwaysRemux: no
hlsMuxerCloseAfter: 60s
writeQueueSize: 512
srtAddress: :8890
webrtcAddress: :8889
webrtcEncryption: no
rtsp: yes
rtmp: yes
srt: yes
webrtc: yes
authInternalUsers:
- user: any
  pass: ''
  ips: ['127.0.0.1']
  permissions:
  - action: publish
pathDefaults:
  overridePublisher: yes
  maxReaders: 0
  srtPublishPassphrase:
  srtReadPassphrase:
  rtspDemuxMpegts: false
  record: no
  recordPath: /tmp/rec/%path_%Y-%m-%d_%H-%M-%S-%f
  recordFormat: mpegts
  recordDeleteAfter: 168h
paths:
  all_others:
"""

STATES = ('missing', 'empty', 'set')


def flash(resp):
    """(message, message_type) of a form redirect."""
    q = urllib.parse.parse_qs(urllib.parse.urlparse(resp.headers['Location']).query)
    return q.get('message', [''])[0], q.get('message_type', [''])[0]


def known_bug(issue):
    """The test is right and the console is wrong today; `issue` owns the fix."""
    def wrap(fn):
        fn.__doc__ = 'KNOWN BUG, fixed in %s. %s' % (issue, fn.__doc__ or '')
        return unittest.expectedFailure(fn)
    return wrap


def value_of(text, key, indent=''):
    """The text after `key:` on its line ('' when empty), or None when the line is absent."""
    for line in text.splitlines():
        if line.startswith(indent + key + ':'):
            return line.split(':', 1)[1].strip()
    return None


def with_line(text, key, state, value='', indent='', after=None):
    """`text` with the `key` line missing, empty (`key:`) or set (`key: value`).
    A line that has to be added goes after the first line starting with `after`, else at the top."""
    prefix = indent + key + ':'
    lines = [l for l in text.splitlines() if not l.startswith(prefix)]
    if state != 'missing':
        new = prefix + ('' if state == 'empty' else ' ' + value)
        at = 0
        if after:
            at = next((i + 1 for i, l in enumerate(lines) if l.startswith(after)), 0)
        lines.insert(at, new)
    return '\n'.join(lines) + '\n'


class MatrixCase(EditorTestCase):
    def setUp(self):
        super().setUp()
        self.mod.CONFIG_FILE = os.path.join(self._tmp.name, 'mediamtx.yml')
        self.restarts = []
        self.mod.mtx_restart_checked = lambda *a, **k: self.restarts.append(1)
        self.mod.time.sleep = lambda *a, **k: None
        self.mod.fw_port = lambda *a, **k: (True, '')  # never touch the firewall of the machine running the tests
        self.put(BASE)

    def put(self, text):
        with open(self.mod.CONFIG_FILE, 'w') as f:
            f.write(text)

    def cfg(self):
        with open(self.mod.CONFIG_FILE) as f:
            return f.read()

    def post(self, url, **form):
        return self.client.post(url, data=form)

    def assert_saved(self, resp, starts):
        message, kind = flash(resp)
        self.assertEqual(kind, 'success', message)
        self.assertTrue(message.startswith(starts), message)

    def assert_refused(self, resp, before, words):
        message, kind = flash(resp)
        self.assertEqual(kind, 'danger', message)
        self.assertIn(words, message)
        self.assertEqual(self.cfg(), before, 'a refused save must not change the file')

    def assert_file_ok(self):
        """The file still parses, and no setting became the word None."""
        text = self.cfg()
        YAML().load(text)
        self.assertNotRegex(text, r'(?m)^\s*\w+:\s*None\s*$')

    def cert_files(self):
        cert, key = os.path.join(self._tmp.name, 'fullchain.pem'), os.path.join(self._tmp.name, 'privkey.pem')
        for p in (cert, key):
            open(p, 'w').write('x')
        return cert, key


# --- 1. Protocols (the SRT passphrase / RTSPS bug lives here) ------------------------------------

# Every field the Protocols form posts, all different from BASE, with the line it must reach.
PROTOCOLS_FULL = dict(
    rtspAddress='8555', rtspTransports='udp,multicast,tcp', rtspEncryption='no', rtspsAddress='8323',
    rtmpAddress='1936', rtmpEncryption='no', rtmpsAddress='1937', hlsAddress='8889', srtAddress='8891',
    srtPublishPassphrase='publish-pass-123', srtReadPassphrase='read-pass-4567',
    webrtcAddress='8892', webrtcEncryption='no', webrtcAdditionalHosts='cam.example.com, 10.0.0.9',
    hlsEncryption='no', current_tab='protocols')

PROTOCOLS_READBACK = [
    ('rtspAddress', ':8555'), ('rtspTransports', '[udp, multicast, tcp]'), ('rtspEncryption', '"no"'),
    ('rtspsAddress', ':8323'), ('rtmpAddress', ':1936'), ('rtmpEncryption', '"no"'), ('rtmpsAddress', ':1937'),
    ('hlsAddress', ':8889'), ('srtAddress', ':8891'), ('webrtcAddress', ':8892'),
    ('webrtcAdditionalHosts', "['cam.example.com', '10.0.0.9']"),
]


class ProtocolsEveryField(MatrixCase):
    def check_full_save(self):
        self.restarts.clear()
        resp = self.client.post('/save_protocols', data=PROTOCOLS_FULL)
        self.assert_saved(resp, 'Protocol settings saved and MediaMTX restarted')
        text = self.cfg()
        for key, want in PROTOCOLS_READBACK:
            self.assertEqual(value_of(text, key), want, key)
        self.assertEqual(value_of(text, 'srtPublishPassphrase', '  '), 'publish-pass-123')
        self.assertEqual(value_of(text, 'srtReadPassphrase', '  '), 'read-pass-4567')
        pd = self.mod.load_config()['pathDefaults']  # the console's own reader sees them too
        self.assertEqual(pd['srtPublishPassphrase'], 'publish-pass-123')
        self.assertEqual(pd['srtReadPassphrase'], 'read-pass-4567')
        self.assert_file_ok()
        self.assertEqual(len(self.restarts), 1)

    def test_every_field_saves_and_reads_back_for_each_state_of_each_optional_line(self):
        # The optional lines a customer's file may hold: cert/key (RTSP and the others), the two SRT passphrase
        # lines, the WebRTC hosts line and the transports line. Each one missing, empty and set.
        for state in STATES:
            for key in ('rtspServerKey', 'rtspServerCert', 'rtmpServerKey', 'rtmpServerCert',
                        'hlsServerKey', 'hlsServerCert', 'webrtcServerKey', 'webrtcServerCert'):
                with self.subTest(line=key, state=state):
                    self.put(with_line(BASE, key, state, '/etc/ssl/x.pem'))
                    self.check_full_save()
            for key in ('srtPublishPassphrase', 'srtReadPassphrase'):
                with self.subTest(line=key, state=state):
                    self.put(with_line(BASE, key, state, 'old-passphrase-1', indent='  ', after='  maxReaders:'))
                    self.check_full_save()
            for key in ('webrtcAdditionalHosts', 'rtspTransports'):
                with self.subTest(line=key, state=state):
                    self.put(with_line(BASE, key, state, "['old.example.com']" if key.endswith('Hosts') else '[tcp]', after='rtspAddress:'))
                    self.check_full_save()

    def test_all_cert_lines_empty_at_once(self):
        # What a box has when the Caddy installer never ran: every cert and key line present and empty.
        text = BASE
        for proto in ('rtsp', 'rtmp', 'hls', 'webrtc'):
            for what in ('ServerKey', 'ServerCert'):
                text = with_line(text, proto + what, 'empty')
        self.put(text)
        self.check_full_save()

    def test_passphrase_cases(self):
        for before in STATES:
            for pub, read in (('0123456789', ''), ('', '0123456789'), ('', ''), ('a' * 79, 'b/c&d e 1234')):
                with self.subTest(line=before, publish=pub[:12], read=read[:12]):
                    text = BASE
                    for key in ('srtPublishPassphrase', 'srtReadPassphrase'):
                        text = with_line(text, key, before, 'old-passphrase-1', indent='  ', after='  maxReaders:')
                    self.put(text)
                    resp = self.post('/save_protocols', srtPublishPassphrase=pub, srtReadPassphrase=read)
                    self.assert_saved(resp, 'Protocol settings saved')
                    got = self.cfg()
                    for key, want in (('srtPublishPassphrase', pub), ('srtReadPassphrase', read)):
                        have = value_of(got, key, '  ')
                        if want:
                            self.assertEqual(have, want, key)
                        else:
                            self.assertIn(have, (None, ''), key + ' must be cleared')
                    self.assert_file_ok()

    def test_a_passphrase_that_is_too_short_or_long_is_refused_and_nothing_changes(self):
        for field in ('srtPublishPassphrase', 'srtReadPassphrase'):
            for bad in ('short', 'x' * 9, 'x' * 80):
                with self.subTest(field=field, length=len(bad)):
                    before = self.cfg()
                    resp = self.post('/save_protocols', **{field: bad, 'rtspAddress': '9999'})
                    self.assert_refused(resp, before, '10-79 characters')

    def test_a_form_with_no_fields_changes_nothing_and_says_saved(self):
        before = self.cfg()
        resp = self.post('/save_protocols')
        self.assert_saved(resp, 'Protocol settings saved')
        self.assertEqual(self.cfg(), before)

    def test_every_field_empty_changes_nothing(self):
        before = self.cfg()
        resp = self.client.post('/save_protocols', data={k: '' for k in PROTOCOLS_FULL if k != 'current_tab'})
        self.assert_saved(resp, 'Protocol settings saved')
        self.assertEqual(self.cfg(), before)

    def test_each_listener_port_alone(self):
        for field, port in (('rtspAddress', '8555'), ('rtspsAddress', '8323'), ('rtmpAddress', '1936'),
                            ('rtmpsAddress', '1937'), ('hlsAddress', '8889'), ('srtAddress', '8891'),
                            ('webrtcAddress', '8892')):
            for state in ('empty', 'set'):
                with self.subTest(field=field, line=state):
                    self.put(with_line(BASE, field, state, ':1111'))
                    self.assert_saved(self.post('/save_protocols', **{field: port}), 'Protocol settings saved')
                    self.assertEqual(value_of(self.cfg(), field), ':' + port)

    def test_a_listener_keeps_the_address_it_is_bound_to(self):
        self.put(with_line(BASE, 'webrtcAddress', 'set', '127.0.0.1:8889'))
        self.post('/save_protocols', webrtcAddress='8890')
        self.assertEqual(value_of(self.cfg(), 'webrtcAddress'), '127.0.0.1:8890')

    def test_bad_ports_are_refused(self):
        for bad in ('0', '65536', '70000', '-1', 'abc', '80 80', '8554;id', '1e3'):
            with self.subTest(port=bad):
                before = self.cfg()
                self.assert_refused(self.post('/save_protocols', rtspAddress=bad), before, 'RTSP port')

    def test_other_bad_values_are_refused(self):
        for field, bad in (('rtspTransports', 'tcp,carrier-pigeon'), ('rtspEncryption', 'sometimes'),
                           ('rtmpEncryption', 'yes'), ('webrtcEncryption', 'maybe')):
            with self.subTest(field=field):
                before = self.cfg()
                resp = self.post('/save_protocols', **{field: bad})
                self.assertEqual(flash(resp)[1], 'danger')
                self.assertEqual(self.cfg(), before)

    def test_webrtc_hosts_empty_clears_and_set_reads_back(self):
        self.put(with_line(BASE, 'webrtcAdditionalHosts', 'set', "['old.example.com']", after='webrtcAddress:'))
        self.post('/save_protocols', webrtcAdditionalHosts='')
        self.assertEqual(value_of(self.cfg(), 'webrtcAdditionalHosts'), '[]')
        self.post('/save_protocols', webrtcAdditionalHosts='a.example.com,b.example.com')
        self.assertEqual(value_of(self.cfg(), 'webrtcAdditionalHosts'), "['a.example.com', 'b.example.com']")

    # RTSPS: the encryption menu posts the whole form, so each of these goes through the cert check.
    def rtsps(self, state, mode='strict', with_srt=True):
        cert, key = self.cert_files()
        text = BASE
        if state == 'files-missing':
            text = with_line(with_line(text, 'rtspServerKey', 'set', '/nope/privkey.pem'), 'rtspServerCert', 'set', '/nope/fullchain.pem')
        elif state == 'files-exist':
            text = with_line(with_line(text, 'rtspServerKey', 'set', key), 'rtspServerCert', 'set', cert)
        else:
            text = with_line(with_line(text, 'rtspServerKey', state), 'rtspServerCert', state)
        self.put(text)
        before = self.cfg()
        form = dict(rtspEncryption=mode)
        if with_srt:
            form.update(srtPublishPassphrase='publish-pass-123')
        return before, self.client.post('/save_protocols', data=form)

    def test_rtsps_cert_lines_missing_says_certificate_paths_not_configured(self):
        before, resp = self.rtsps('missing')
        self.assert_refused(resp, before, 'Certificate paths not configured')

    @known_bug(OPS_RTSPS_EMPTY_CERT)
    def test_rtsps_cert_lines_empty_says_certificate_paths_not_configured(self):
        for mode in ('optional', 'strict'):
            before, resp = self.rtsps('empty', mode)
            self.assert_refused(resp, before, 'Certificate paths not configured')

    def test_rtsps_cert_files_missing_says_certificate_files_not_found(self):
        before, resp = self.rtsps('files-missing')
        self.assert_refused(resp, before, 'Certificate files not found')

    def test_rtsps_with_certs_present_saves_and_reads_back(self):
        for mode in ('optional', 'strict'):
            with self.subTest(mode=mode):
                before, resp = self.rtsps('files-exist', mode)
                self.assert_saved(resp, 'Protocol settings saved')
                self.assertEqual(value_of(self.cfg(), 'rtspEncryption'), '"%s"' % mode)
                self.assertEqual(value_of(self.cfg(), 'srtPublishPassphrase', '  '), 'publish-pass-123')

    def test_rtsps_off_with_empty_cert_lines_saves(self):
        self.put(with_line(with_line(BASE, 'rtspServerKey', 'empty'), 'rtspServerCert', 'empty'))
        self.put(self.cfg().replace('rtspEncryption: "no"', 'rtspEncryption: "strict"'))
        self.assert_saved(self.post('/save_protocols', rtspEncryption='no', srtPublishPassphrase='publish-pass-123'), 'Protocol settings saved')
        self.assertEqual(value_of(self.cfg(), 'rtspEncryption'), '"no"')
        self.assertEqual(value_of(self.cfg(), 'srtPublishPassphrase', '  '), 'publish-pass-123')

    def test_rtmp_encryption_each_value(self):
        for value in ('no', 'optional', 'strict'):
            with self.subTest(value=value):
                self.assert_saved(self.post('/save_protocols', rtmpEncryption=value), 'Protocol settings saved')
                self.assertEqual(value_of(self.cfg(), 'rtmpEncryption'), '"%s"' % value)

    def test_webrtc_encryption_with_no_certificate_anywhere_says_so(self):
        for state in ('missing', 'empty'):
            with self.subTest(line=state):
                text = BASE
                for proto in ('rtsp', 'rtmp', 'hls', 'webrtc'):
                    text = with_line(with_line(text, proto + 'ServerKey', state), proto + 'ServerCert', state)
                self.put(text)
                before = self.cfg()
                self.assert_refused(self.post('/save_protocols', webrtcEncryption='yes'), before, 'no TLS certificate')

    def test_webrtc_encryption_adopts_the_cert_another_protocol_has(self):
        cert, key = self.cert_files()
        text = with_line(with_line(BASE, 'rtmpServerKey', 'set', key), 'rtmpServerCert', 'set', cert)
        text = with_line(with_line(text, 'webrtcServerKey', 'empty'), 'webrtcServerCert', 'empty')
        self.put(text)
        self.assert_saved(self.post('/save_protocols', webrtcEncryption='yes'), 'Protocol settings saved')
        self.assertEqual(value_of(self.cfg(), 'webrtcEncryption'), 'yes')
        self.assertEqual(value_of(self.cfg(), 'webrtcServerCert'), cert)
        self.assertEqual(value_of(self.cfg(), 'webrtcServerKey'), key)
        self.assert_file_ok()

    def test_a_save_that_fails_after_the_check_tells_the_user_not_python(self):
        self.mod.mtx_restart_checked = mock.Mock(side_effect=RuntimeError('unit is masked'))
        message, kind = flash(self.post('/save_protocols', rtspAddress='8555'))
        self.assertEqual(kind, 'danger')
        self.assertNotIn('NoneType', message)


# --- 2. Basic settings ---------------------------------------------------------------------------

class BasicEveryField(MatrixCase):
    def test_each_field_set_reads_back(self):
        for level in ('error', 'warn', 'info', 'debug'):
            for read, write in (('10s', '10s'), ('1m', '30s'), ('500ms', '2h'), ('1.5s', '10')):
                with self.subTest(level=level, read=read, write=write):
                    self.assert_saved(self.post('/save_basic', logLevel=level, readTimeout=read, writeTimeout=write), 'Basic settings saved')
                    text = self.cfg()
                    self.assertEqual((value_of(text, 'logLevel'), value_of(text, 'readTimeout'), value_of(text, 'writeTimeout')), (level, read, write))

    def test_empty_missing_and_bad_values_are_refused_with_the_field_name_and_change_nothing(self):
        good = dict(logLevel='info', readTimeout='10s', writeTimeout='10s')
        for field, label in (('logLevel', 'Log Level'), ('readTimeout', 'Read Timeout'), ('writeTimeout', 'Write Timeout')):
            for state, value in (('empty', ''), ('missing', None), ('bad', 'forever?')):
                with self.subTest(field=field, value=state):
                    form = dict(good)
                    if value is None:
                        del form[field]
                    else:
                        form[field] = value
                    before = self.cfg()
                    self.assert_refused(self.client.post('/save_basic', data=form), before, label)
        before = self.cfg()
        self.assert_refused(self.client.post('/save_basic', data={}), before, 'Log Level')

    def test_each_line_empty_in_the_file_is_filled(self):
        for key in ('logLevel', 'readTimeout', 'writeTimeout'):
            with self.subTest(line=key):
                self.put(with_line(BASE, key, 'empty'))
                self.assert_saved(self.post('/save_basic', logLevel='warn', readTimeout='20s', writeTimeout='30s'), 'Basic settings saved')
                self.assertEqual(value_of(self.cfg(), key), {'logLevel': 'warn', 'readTimeout': '20s', 'writeTimeout': '30s'}[key])

    @known_bug(OPS_SILENT_NO_WRITE)
    def test_a_line_missing_from_the_file_is_added_or_the_save_says_it_could_not(self):
        for key, form_key in (('logLevel', 'debug'), ('readTimeout', '20s'), ('writeTimeout', '30s')):
            self.put(with_line(BASE, key, 'missing'))
            resp = self.post('/save_basic', logLevel='debug', readTimeout='20s', writeTimeout='30s')
            if flash(resp)[1] == 'success':
                self.assertEqual(value_of(self.cfg(), key), form_key, key + ': said saved, wrote nothing')


# --- 3. HLS tuning -------------------------------------------------------------------------------

HLS_FULL = dict(hlsVariant='fmp4', hlsSegmentCount='9', hlsSegmentDuration='2s', hlsPartDuration='300ms',
                hlsSegmentMaxSize='64M', hlsAlwaysRemux='yes', hlsMuxerCloseAfter='45s', writeQueueSize='1024',
                rtspDemuxMpegts='true')
HLS_KEYS = (('hlsVariant', 'fmp4'), ('hlsSegmentCount', '9'), ('hlsSegmentDuration', '2s'),
            ('hlsPartDuration', '300ms'), ('hlsSegmentMaxSize', '64M'), ('hlsAlwaysRemux', 'yes'),
            ('hlsMuxerCloseAfter', '45s'), ('writeQueueSize', '1024'))


class HlsEveryField(MatrixCase):
    def check_full_save(self):
        self.assert_saved(self.client.post('/save_hls', data=HLS_FULL), 'HLS settings saved')
        text = self.cfg()
        for key, want in HLS_KEYS:
            self.assertEqual(value_of(text, key), want, key)
        self.assertEqual(value_of(text, 'rtspDemuxMpegts', '  '), 'true')
        self.assert_file_ok()

    def test_every_field_saves_and_reads_back_for_each_state_of_each_line(self):
        for state in STATES:
            for key, _ in HLS_KEYS:
                with self.subTest(line=key, state=state):
                    self.put(with_line(BASE, key, state, 'old', after='hls:'))
                    self.check_full_save()
            with self.subTest(line='rtspDemuxMpegts', state=state):
                self.put(with_line(BASE, 'rtspDemuxMpegts', state, 'false', indent='  ', after='pathDefaults:'))
                self.check_full_save()

    def test_no_pathdefaults_block_gets_one(self):
        self.put('hls: yes\nhlsAddress: :8888\npaths:\n  all_others:\n')
        self.assert_saved(self.client.post('/save_hls', data=HLS_FULL), 'HLS settings saved')
        self.assertEqual(value_of(self.cfg(), 'rtspDemuxMpegts', '  '), 'true')
        self.assert_file_ok()

    def test_a_form_with_no_fields_saves_the_defaults(self):
        self.assert_saved(self.post('/save_hls'), 'HLS settings saved')
        text = self.cfg()
        self.assertEqual([value_of(text, k) for k, _ in HLS_KEYS],
                         ['mpegts', '7', '1s', '200ms', '50M', 'no', '60s', '512'])
        self.assertEqual(value_of(text, 'rtspDemuxMpegts', '  '), 'false')

    def test_an_empty_field_is_refused_with_its_name_and_nothing_is_written(self):
        names = {'hlsVariant': 'HLS Variant', 'hlsSegmentCount': 'Segment Count', 'hlsSegmentDuration': 'Segment Duration',
                 'hlsPartDuration': 'Part Duration', 'hlsSegmentMaxSize': 'Segment Max Size',
                 'hlsAlwaysRemux': 'Always Remux', 'hlsMuxerCloseAfter': 'Muxer Close After', 'writeQueueSize': 'Write Queue Size'}
        for field, label in names.items():
            for bad in ('', 'x;id', '-1'):
                with self.subTest(field=field, value=bad):
                    before = self.cfg()
                    form = dict(HLS_FULL)
                    form[field] = bad
                    resp = self.client.post('/save_hls', data=form)
                    message, kind = flash(resp)
                    self.assertEqual(kind, 'danger', message)
                    self.assertIn(label, message)
                    self.assertEqual(self.cfg(), before)

    def test_low_latency_needs_seven_segments(self):
        before = self.cfg()
        resp = self.post('/save_hls', hlsVariant='lowLatency', hlsSegmentCount='3')
        self.assert_refused(resp, before, 'at least 7 segments')

    @known_bug(OPS_SILENT_NO_WRITE)
    def test_hls_keys_with_no_hls_line_to_hang_them_on_are_added_or_the_save_says_it_could_not(self):
        self.put('logLevel: info\npaths:\n  all_others:\n')
        resp = self.client.post('/save_hls', data=HLS_FULL)
        if flash(resp)[1] == 'success':
            self.assertEqual(value_of(self.cfg(), 'hlsVariant'), 'fmp4', 'said saved, wrote nothing')


# --- 4. Protocol switches and listener ports -----------------------------------------------------

class ProtocolSwitches(MatrixCase):
    def toggle(self, protocol, enabled):
        body = {'protocol': protocol}
        if enabled is not None:
            body['enabled'] = enabled
        return self.client.post('/api/protocols/toggle', json=body)

    def test_each_protocol_on_and_off_for_a_line_that_is_set_or_empty(self):
        for protocol in ('rtsp', 'rtmp', 'hls', 'webrtc', 'srt'):
            for state in ('set', 'empty'):
                for enabled, want in ((False, 'no'), (True, 'yes')):
                    with self.subTest(protocol=protocol, line=state, enabled=enabled):
                        self.put(with_line(BASE, protocol, state, 'yes'))
                        resp = self.toggle(protocol, enabled)
                        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
                        self.assertTrue(resp.get_json()['success'])
                        self.assertEqual(value_of(self.cfg(), protocol), want)
                        self.assert_file_ok()

    @known_bug(OPS_SILENT_NO_WRITE)
    def test_a_protocol_line_missing_from_the_file_is_added_or_the_toggle_says_it_could_not(self):
        for protocol in ('rtsp', 'rtmp', 'hls', 'webrtc', 'srt'):
            self.put(with_line(BASE, protocol, 'missing'))
            resp = self.toggle(protocol, False)
            if resp.status_code == 200 and resp.get_json().get('success'):
                self.assertEqual(value_of(self.cfg(), protocol), 'no', protocol + ': said off, wrote nothing')

    def test_unknown_or_missing_protocol_is_refused(self):
        for body in ({}, {'protocol': ''}, {'protocol': None}, {'protocol': 'ftp'}, {'protocol': 'rtsp; id'}):
            with self.subTest(body=body):
                before = self.cfg()
                resp = self.client.post('/api/protocols/toggle', json=body)
                self.assertEqual(resp.status_code, 400)
                self.assertFalse(resp.get_json()['success'])
                self.assertEqual(self.cfg(), before)

    def test_webrtc_on_pins_the_address_to_loopback_for_each_address_state(self):
        for state, value, want in (('set', ':8889', '127.0.0.1:8889'), ('set', '0.0.0.0:8890', '127.0.0.1:8890'),
                                   ('set', '127.0.0.1:8891', '127.0.0.1:8891'), ('empty', '', '127.0.0.1:8889')):
            with self.subTest(address=value or 'empty'):
                self.put(with_line(with_line(BASE, 'webrtcAddress', state, value), 'webrtc', 'set', 'no'))
                self.assertEqual(self.toggle('webrtc', True).status_code, 200)
                self.assertEqual(value_of(self.cfg(), 'webrtcAddress'), want)

    def test_webrtc_on_with_no_address_line_still_turns_on(self):
        self.put(with_line(with_line(BASE, 'webrtcAddress', 'missing'), 'webrtc', 'set', 'no'))
        self.assertEqual(self.toggle('webrtc', True).status_code, 200)
        self.assertEqual(value_of(self.cfg(), 'webrtc'), 'yes')


class ListenerPort(MatrixCase):
    def test_set_listen_address_for_each_line_state(self):
        for field in ('rtspAddress', 'rtspsAddress', 'rtmpAddress', 'rtmpsAddress', 'hlsAddress', 'srtAddress', 'webrtcAddress'):
            for state, start in (('set', ':1111'), ('set', '127.0.0.1:1111'), ('empty', '')):
                with self.subTest(field=field, line=start or 'empty'):
                    self.put(with_line(BASE, field, state, start))
                    self.assertTrue(self.mod.set_listen_address(field, '2222'))
                    host = start.rsplit(':', 1)[0] if ':' in start else ''
                    self.assertEqual(value_of(self.cfg(), field), host + ':2222')

    def test_set_listen_address_refuses_a_bad_port_and_leaves_the_file(self):
        before = self.cfg()
        for bad in ('', None, '0', '65536', 'x', '1;id'):
            with self.subTest(port=bad):
                self.assertFalse(self.mod.set_listen_address('rtspAddress', bad))
                self.assertEqual(self.cfg(), before)

    @known_bug(OPS_SILENT_NO_WRITE)
    def test_a_missing_line_is_added_or_set_listen_address_says_it_did_not(self):
        self.put(with_line(BASE, 'srtAddress', 'missing'))
        if self.mod.set_listen_address('srtAddress', '2222'):
            self.assertEqual(value_of(self.cfg(), 'srtAddress'), ':2222', 'returned True, wrote nothing')


# --- 5. The whole page must still render for every one of those files -----------------------------

SCALAR_KEYS = ('logLevel', 'readTimeout', 'writeTimeout', 'rtspTransports', 'rtspEncryption', 'rtmpEncryption',
               'hls', 'hlsVariant', 'hlsSegmentCount', 'hlsSegmentDuration', 'hlsPartDuration', 'hlsSegmentMaxSize',
               'hlsAlwaysRemux', 'hlsMuxerCloseAfter', 'writeQueueSize', 'webrtcEncryption', 'rtsp', 'rtmp', 'srt', 'webrtc')
ADDRESS_KEYS = ('rtspAddress', 'rtspsAddress', 'rtmpAddress', 'rtmpsAddress', 'hlsAddress', 'srtAddress', 'webrtcAddress')
OPTIONAL_KEYS = ('rtspServerKey', 'rtspServerCert', 'rtmpServerKey', 'rtmpServerCert', 'hlsServerKey', 'hlsServerCert',
                 'webrtcServerKey', 'webrtcServerCert', 'webrtcAdditionalHosts')


class PageRendersWithEmptyValues(MatrixCase):
    """One bad line used to turn the whole console into a 500 (every tab stuck on Loading)."""

    def renders(self, keys, states=('missing', 'empty')):
        failures = []
        for key in keys:
            for state in states:
                self.put(with_line(BASE, key, state, 'x'))
                try:
                    code = self.client.get('/').status_code
                except Exception as e:  # the app is in TESTING mode, so a crash is raised here
                    code = repr(e)[:70]
                if code != 200:
                    failures.append('%s %s -> %s' % (key, state, code))
        return failures

    def test_scalar_settings_missing_or_empty(self):
        self.assertEqual(self.renders(SCALAR_KEYS), [])

    def test_optional_cert_and_key_lines_missing_or_empty(self):
        self.assertEqual(self.renders(OPTIONAL_KEYS), [])

    def test_pathdefaults_lines_missing_or_empty(self):
        keys = ('srtPublishPassphrase', 'srtReadPassphrase', 'rtspDemuxMpegts', 'record', 'recordPath', 'recordFormat', 'recordDeleteAfter')
        failures = []
        for key in keys:
            for state in ('missing', 'empty'):
                self.put(with_line(BASE, key, state, 'x', indent='  ', after='pathDefaults:'))
                code = self.client.get('/').status_code
                if code != 200:
                    failures.append('%s %s -> %s' % (key, state, code))
        self.assertEqual(failures, [])

    def test_listener_addresses_missing(self):
        self.assertEqual(self.renders(ADDRESS_KEYS, ('missing',)), [])

    @known_bug(OPS_PAGE_EMPTY_ADDRESS)
    def test_listener_addresses_empty(self):
        self.assertEqual(self.renders(ADDRESS_KEYS, ('empty',)), [])


# --- 6. Recording and Users & Auth tabs -----------------------------------------------------------

class RecordingSettings(MatrixCase):
    def save(self, **body):
        return self.client.post('/api/recordings/settings', json=body)

    def test_on_off_and_retention_set_reads_back(self):
        for enabled in (True, False):
            for retention, want in (('72h', '72h'), ('7d', '7d'), ('0', '0s'), ('30m', '30m')):
                with self.subTest(enabled=enabled, retention=retention):
                    resp = self.save(enabled=enabled, retention=retention)
                    self.assertTrue(resp.get_json()['success'], resp.get_json())
                    text = self.cfg()
                    self.assertEqual(value_of(text, 'record', '  '), 'yes' if enabled else 'no')
                    self.assertEqual(value_of(text, 'recordDeleteAfter', '  '), want)
                    self.assert_file_ok()

    def test_each_pathdefaults_line_missing_or_empty_is_filled(self):
        for key in ('record', 'recordPath', 'recordFormat', 'recordDeleteAfter'):
            for state in ('missing', 'empty'):
                with self.subTest(line=key, state=state):
                    self.put(with_line(BASE, key, state, 'x', indent='  ', after='pathDefaults:'))
                    self.assertTrue(self.save(enabled=True, retention='72h').get_json()['success'])
                    self.assertEqual(value_of(self.cfg(), key, '  ') not in (None, ''), True, key)
                    self.assertEqual(value_of(self.cfg(), 'record', '  '), 'yes')
                    self.assert_file_ok()

    def test_no_pathdefaults_block_at_all(self):
        self.put('logLevel: info\npaths:\n  all_others:\n')
        self.assertTrue(self.save(enabled=True, retention='72h').get_json()['success'])
        self.assertEqual(value_of(self.cfg(), 'record', '  '), 'yes')
        self.assert_file_ok()

    @known_bug(OPS_SILENT_NO_WRITE)
    def test_retention_empty_or_null_never_writes_nothing_or_the_word_none(self):
        for retention in ('', None):
            self.put(BASE)
            self.save(enabled=True, retention=retention)
            self.assertNotIn(value_of(self.cfg(), 'recordDeleteAfter', '  '), ('None', ''), 'retention %r' % (retention,))


class UsersAndAuth(MatrixCase):
    def test_stream_user_set_reads_back_and_bad_input_is_refused(self):
        add = lambda **b: self.client.post('/api/mediamtx/users/add', json=b)  # noqa: E731
        resp = add(groupName='crew', username='bob', password='a-pass-123', permissions=['read'])
        self.assertTrue(resp.get_json()['success'], resp.get_json())
        users = [u.get('user') for u in self.mod.load_config()['authInternalUsers']]
        self.assertIn('bob', users)
        for label, body in (('no username', dict(groupName='g', username='', password='x', permissions=['read'])),
                            ('no permission', dict(groupName='g', username='amy', password='a-pass-123', permissions=[])),
                            ('username missing', dict(groupName='g', password='a-pass-123', permissions=['read']))):
            with self.subTest(case=label):
                before = self.cfg()
                resp = add(**body)
                self.assertEqual(resp.status_code, 400, resp.get_json())
                self.assertFalse(resp.get_json()['success'])
                self.assertEqual(self.cfg(), before)

    def test_web_user_password_empty_missing_set_and_banned(self):
        add = lambda **b: self.client.post('/api/webeditor/users/add', json=dict(email='a@b.org', role='viewer', **b))  # noqa: E731
        for label, body, status in (('set', dict(username='bob', password='good-pass-1'), 200),
                                    ('empty', dict(username='amy', password=''), 400),
                                    ('missing', dict(username='cy'), 400),
                                    ('banned', dict(username='di', password='admin'), 400),
                                    ('banned, other case', dict(username='ed', password=' Admin '), 400)):
            with self.subTest(case=label):
                resp = add(**body)
                self.assertEqual(resp.status_code, status, resp.get_json())
                self.assertEqual(resp.get_json()['success'], status == 200)
        names = [u['username'] for u in self.mod.load_users()]
        self.assertIn('bob', names)
        for no in ('amy', 'cy', 'di', 'ed'):
            self.assertNotIn(no, names)


# --- 7. Sign-in, registration, password change and reset (6fd623c) ---------------------------------

class SignIn(MatrixCase):
    def first_password(self):
        self.mod.load_users()
        return [l for l in open(self.mod.INITIAL_PASSWORD_FILE).read().splitlines() if l.startswith('admin: ')][0][7:]

    def test_login_with_values_empty_missing_set_and_odd(self):
        pw = self.first_password()
        anon = lambda: self.mod.app.test_client()  # noqa: E731
        for label, form, signed_in in (('set', dict(username='admin', password=pw), True),
                                       ('wrong', dict(username='admin', password='nope-nope'), False),
                                       ('empty', dict(username='', password=''), False),
                                       ('missing', {}, False),
                                       ('password missing', dict(username='admin'), False),
                                       ('old default', dict(username='admin', password='admin'), False),
                                       ('non-ascii', dict(username='admin', password='pässwörd'), False)):
            with self.subTest(case=label):
                self.mod._login_failures.clear()  # the 5-failure lock is its own test (test_console_security)
                c = anon()
                resp = c.post('/login', data=form)
                self.assertIn(resp.status_code, (200, 302), label)
                with c.session_transaction() as s:
                    self.assertEqual(bool(s.get('logged_in')), signed_in, label)

    def test_change_password_with_values_empty_missing_set_and_odd(self):
        pw = self.first_password()
        for label, form, want in (('set', dict(current_password=pw, new_password='newpass-123', confirm_password='newpass-123'), 'success'),
                                  ('all empty', dict(current_password='', new_password='', confirm_password=''), 'danger'),
                                  ('all missing', {}, 'danger'),
                                  ('current missing', dict(new_password='newpass-123', confirm_password='newpass-123'), 'danger'),
                                  ('current non-ascii', dict(current_password='pässwörd', new_password='newpass-123', confirm_password='newpass-123'), 'danger'),
                                  ('new = admin', dict(current_password=pw, new_password='admin', confirm_password='admin'), 'danger'),
                                  ('new too short', dict(current_password=pw, new_password='abc', confirm_password='abc'), 'danger'),
                                  ('confirm differs', dict(current_password=pw, new_password='newpass-123', confirm_password='other-pass-1'), 'danger')):
            with self.subTest(case=label):
                self.mod.save_users([{'username': 'admin', 'password': self.mod.hash_password(pw), 'role': 'admin'}])
                resp = self.client.post('/change_password', data=form)
                message, kind = flash(resp)
                self.assertEqual(kind, want, message)
                self.assertNotIn('object has no attribute', message)
                self.assertEqual(self.mod.authenticate_user('admin', 'newpass-123') == 'admin', want == 'success', label)

    def test_register_and_reset_refuse_the_old_default_and_empty_values(self):
        c = self.mod.app.test_client()
        ok = dict(full_name='A', email='a@b.org', agency='x', reason='y', username='newuser', password='goodpass1', confirm_password='goodpass1')
        for label, change in (('missing everything', None), ('password = admin', dict(password='admin', confirm_password='admin')),
                              ('password empty', dict(password='', confirm_password='')), ('short username', dict(username='ab'))):
            with self.subTest(case=label):
                form = {} if change is None else dict(ok, **change)
                resp = c.post('/register', data=form)
                self.assertIn(resp.status_code, (200, 302))
                self.assertNotIn('newuser', [u['username'] for u in self.mod.load_users()])
        # reset: a token for admin, then each new password
        import datetime
        for label, new, saved in (('set', 'brand-new-pw1', True), ('empty', '', False), ('admin', 'admin', False)):
            with self.subTest(reset=label):
                self.mod.save_users([{'username': 'admin', 'password': self.mod.hash_password('start-pass-1'), 'role': 'admin'}])
                self.mod.save_reset_tokens({'tok': {'username': 'admin', 'expires': (datetime.datetime.now() + datetime.timedelta(hours=1)).isoformat()}})
                resp = c.post('/reset-password', data=dict(token='tok', new_password=new, confirm_password=new))
                self.assertIn(resp.status_code, (200, 302))
                if saved:
                    self.assertEqual(self.mod.authenticate_user('admin', new), 'admin')
                else:
                    self.assertEqual(self.mod.authenticate_user('admin', 'start-pass-1'), 'admin', 'a refused reset keeps the old password')
                    self.assertIsNone(self.mod.authenticate_user('admin', new or 'x'))


# --- 8. Ku-band simulator ---------------------------------------------------------------------------

class KuBandSimulator(MatrixCase):
    def setUp(self):
        super().setUp()
        self.sim = os.path.join(self._tmp.name, 'sim')
        os.makedirs(self.sim)
        self.mod.SIMULATOR_DIR = self.sim
        self.ran = []
        self.mod._run_simulator_script = lambda action: self.ran.append(action) or ('ran', 200)
        self.mod._get_default_network_interface = lambda: 'ens3'
        names = {'cam.example.com': '203.0.113.9'}

        def resolve(host):
            if re.fullmatch(r'\d+\.\d+\.\d+\.\d+', host):
                return host
            if host in names:
                return names[host]
            raise self.mod.socket.gaierror('no such host')
        self.mod.socket.gethostbyname = resolve
        real_run = self.mod.subprocess.run
        self.mod.subprocess.run = lambda argv, *a, **k: mock.Mock(returncode=1) if argv[:3] == ['ip', 'link', 'show'] else real_run(argv, *a, **k)
        self.addCleanup(setattr, self.mod.subprocess, 'run', real_run)
        real_resolve = socket.gethostbyname
        self.addCleanup(setattr, self.mod.socket, 'gethostbyname', real_resolve)

    def on(self, **body):
        return self.client.post('/api/ku-band-simulator/on-for-source', json=body)

    def conf(self):
        return open(os.path.join(self.sim, 'ku_band_simulator.conf')).read()

    def test_source_and_interface_set_write_the_conf(self):
        for url, ip in (('srt://203.0.113.5:8890?streamid=x', '203.0.113.5'), ('rtsp://cam.example.com:8554/a', '203.0.113.9')):
            with self.subTest(url=url):
                self.ran.clear()
                resp = self.on(sourceUrl=url, interface='wlan0')
                self.assertEqual(self.ran, ['on'], resp.get_data(as_text=True))
                self.assertIn('SOURCE_IP=%s\n' % ip, self.conf())
                self.assertIn('INTERFACE=wlan0\n', self.conf())

    def test_interface_empty_or_missing_uses_the_default_route_interface(self):
        for body in (dict(interface=''), {}, dict(interface=None)):
            with self.subTest(body=body):
                self.assertEqual(self.on(sourceUrl='srt://203.0.113.5:8890', **body).status_code, 200)
                self.assertIn('INTERFACE=ens3\n', self.conf())

    def test_source_url_empty_missing_or_without_a_remote_host_is_refused_with_words(self):
        for body in (dict(sourceUrl=''), {}, dict(sourceUrl='srt://0.0.0.0:8890'), dict(sourceUrl='srt://localhost:8890'),
                     dict(sourceUrl='srt://no-such-host.invalid:8890')):
            with self.subTest(body=body):
                self.ran.clear()
                resp = self.on(interface='eth1', **body)
                self.assertEqual(resp.status_code, 400, resp.get_data(as_text=True))
                self.assertIn('error', resp.get_json())
                self.assertEqual(self.ran, [])

    @known_bug(OPS_SILENT_NO_WRITE)
    def test_a_trimmed_conf_without_the_two_lines_still_ends_with_both_set(self):
        # `update_simulator_conf_text` only rewrites lines that exist; a conf with a comment only used to keep no IP at all.
        open(os.path.join(self.sim, 'ku_band_simulator.conf'), 'w').write('# only a comment\nDELAY_MS=500\n')
        self.on(sourceUrl='srt://203.0.113.5:8890', interface='eth1')
        text = self.conf()
        if 'on' in self.ran:  # the route went on to run the script, so the values must be in the file
            self.assertIn('SOURCE_IP=203.0.113.5', text)
            self.assertIn('INTERFACE=eth1', text)

    def test_root_scripts_with_each_key_empty_missing_or_set(self):
        cases = {'both set': ('SOURCE_IP=10.0.0.5\nINTERFACE=eth0\n', None),
                 'ip empty': ('SOURCE_IP=\nINTERFACE=eth0\n', 'Set SOURCE_IP'),
                 'ip missing': ('INTERFACE=eth0\n', 'Set SOURCE_IP'),
                 'interface empty': ('SOURCE_IP=10.0.0.5\nINTERFACE=\n', 'Set SOURCE_IP'),
                 'interface missing': ('SOURCE_IP=10.0.0.5\n', 'Set SOURCE_IP'),
                 'delay empty': ('SOURCE_IP=10.0.0.5\nINTERFACE=eth0\nDELAY_MS=\n', None)}
        import pathlib
        for label, (conf, refusal) in cases.items():
            with self.subTest(case=label):
                sub = pathlib.Path(self._tmp.name) / ('run-' + label.replace(' ', '-'))
                sub.mkdir()
                code, out = run_sim_script(sub, 'ku_band_simulator_on.sh', conf)
                if refusal:
                    self.assertNotEqual(code, 0, out)
                    self.assertIn(refusal, out)
                else:
                    self.assertNotIn('Set SOURCE_IP', out)
                    self.assertNotIn('not a valid', out)
                    self.assertNotIn('must be numbers', out)

    def test_off_script_with_the_interface_empty_or_missing_falls_back_to_eth0(self):
        import pathlib
        for label, conf in (('empty', 'INTERFACE=\n'), ('missing', 'SOURCE_IP=10.0.0.5\n')):
            with self.subTest(case=label):
                sub = pathlib.Path(self._tmp.name) / ('off-' + label)
                sub.mkdir()
                code, out = run_sim_script(sub, 'ku_band_simulator_off.sh', conf)
                self.assertNotIn('not a valid', out)


# --- 9. The first-login password the Install script and the console make (6fd623c) -------------------

class FirstLogin(MatrixCase):
    def test_users_file_missing_empty_broken_or_with_the_old_default(self):
        for label, content in (('missing', None), ('empty list', '[]'), ('not json', '{oops'), ('old default', json.dumps([{'username': 'admin', 'password': 'admin', 'role': 'admin'}])),
                               ('no password key', json.dumps([{'username': 'admin', 'role': 'admin'}]))):
            with self.subTest(case=label):
                for p in (self.mod.USERS_FILE, self.mod.INITIAL_PASSWORD_FILE):
                    if os.path.exists(p):
                        os.remove(p)
                if content is not None:
                    open(self.mod.USERS_FILE, 'w').write(content)
                if label == 'not json':
                    # A file that is there but cannot be read stops sign-in and keeps the accounts (ops #1316).
                    with self.assertRaises(self.mod.UsersFileUnreadable):
                        self.mod.load_users()
                    self.assertEqual(open(self.mod.USERS_FILE).read(), content, 'the file must be left as it was')
                    continue
                users = self.mod.load_users()  # must never raise
                self.assertIsInstance(users, list)
                self.assertIsNone(self.mod.authenticate_user('admin', 'admin'))
                self.assertIsNone(self.mod.authenticate_user('', ''))
                self.assertIsNone(self.mod.authenticate_user(None, None))
                if label in ('missing', 'old default'):
                    pw = [l for l in open(self.mod.INITIAL_PASSWORD_FILE).read().splitlines() if l.startswith('admin: ')][0][7:]
                    self.assertEqual(self.mod.authenticate_user('admin', pw), 'admin')


if __name__ == '__main__':
    unittest.main()
