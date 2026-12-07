"""A save says "saved" only when the line is in mediamtx.yml afterwards (ops #1863).

Before: set_config_line() returned False when no line matched and no anchor was found, and its callers
ignored that. Basic Settings, the protocol on/off switch, every listener port, HLS tuning and the Ku-band
simulator all answered "saved" and left the file as it was. Recording wrote the word None for a JSON null.

A box whose mediamtx.yml was trimmed by hand, or comes from an older template, hits this.

Run: python3 -I -m unittest tests.test_silent_no_write_ops1863 -v   (needs flask, ruamel.yaml, psutil, requests)
Proof it fails without the fix: MTX_EDITOR_UNDER_TEST is not used here; check out dev's editor file and run the file.
"""
import os
import re
import sys
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_download_pins import EditorTestCase  # noqa: E402

from ruamel.yaml import YAML  # noqa: E402

BASE = """logLevel: info
readTimeout: 10s
writeTimeout: 10s
rtspAddress: :8554
rtmpAddress: :1935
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
rtsp: yes
rtmp: yes
srt: yes
webrtc: yes
pathDefaults:
  rtspDemuxMpegts: false
  record: no
paths:
  all_others:
"""


def without(text, *keys):
    return ''.join(l for l in text.splitlines(True) if not any(l.startswith(k + ':') for k in keys))


def value_of(text, key):
    for line in text.splitlines():
        if line.startswith(key + ':'):
            return line.split(':', 1)[1].strip()
    return None


def flash(resp):
    q = urllib.parse.parse_qs(urllib.parse.urlparse(resp.headers['Location']).query)
    return q.get('message', [''])[0], q.get('message_type', [''])[0]


class Case(EditorTestCase):
    def setUp(self):
        super().setUp()
        self.mod.CONFIG_FILE = os.path.join(self._tmp.name, 'mediamtx.yml')
        self.mod.mtx_restart_checked = lambda *a, **k: None
        self.mod.time.sleep = lambda *a, **k: None
        self.mod.fw_port = lambda *a, **k: (True, '')  # never touch the firewall of the machine running the tests
        self.put(BASE)

    def put(self, text):
        with open(self.mod.CONFIG_FILE, 'w') as f:
            f.write(text)

    def cfg(self):
        with open(self.mod.CONFIG_FILE) as f:
            return f.read()

    def assert_file_ok(self):
        text = self.cfg()
        YAML().load(text)
        self.assertNotRegex(text, r'(?m)^\s*\w+:\s*None\s*$')
        # a key the save added sits before `paths:`: nothing after it may start in column 0
        after = text[text.index('\npaths:') + 1:].splitlines()[1:]
        self.assertEqual([l for l in after if l and not l[0].isspace()], [])


class SetConfigLine(Case):
    def test_required_top_level_line_is_added_before_paths(self):
        self.put(without(BASE, 'logLevel'))
        self.assertTrue(self.mod.set_config_line('logLevel:', 'logLevel: debug', required=True))
        text = self.cfg()
        self.assertEqual(value_of(text, 'logLevel'), 'debug')
        self.assertLess(text.index('logLevel: debug'), text.index('paths:'))
        YAML().load(text)

    def test_required_line_goes_at_the_end_when_there_is_no_paths_and_no_final_newline(self):
        self.put('hls: yes')
        self.assertTrue(self.mod.set_config_line('logLevel:', 'logLevel: warn', required=True))
        self.assertEqual(self.cfg(), 'hls: yes\nlogLevel: warn\n')

    def test_required_indented_line_with_no_anchor_raises_and_changes_nothing(self):
        before = self.cfg()
        with self.assertRaises(self.mod.ConfigLineMissing) as cm:
            self.mod.set_config_line('  nothere:', '  nothere: 1', required=True)
        self.assertIn('not saved: nothere is not in mediamtx.yml', str(cm.exception))
        self.assertEqual(self.cfg(), before)

    def test_not_required_stays_a_quiet_no_op(self):
        self.put(without(BASE, 'logLevel'))
        before = self.cfg()
        self.assertFalse(self.mod.set_config_line('logLevel:', 'logLevel: debug'))
        self.assertFalse(self.mod.set_config_line('  srtReadPassphrase:', '  srtReadPassphrase:'))
        self.assertEqual(self.cfg(), before)

    def test_an_existing_line_is_still_replaced_in_place(self):
        self.assertTrue(self.mod.set_config_line('logLevel:', 'logLevel: debug', required=True))
        self.assertEqual(self.cfg(), BASE.replace('logLevel: info', 'logLevel: debug'))


class BasicSettings(Case):
    def test_each_missing_line_is_added_and_reads_back(self):
        for key in ('logLevel', 'readTimeout', 'writeTimeout'):
            with self.subTest(line=key):
                self.put(without(BASE, key))
                resp = self.client.post('/save_basic', data=dict(logLevel='debug', readTimeout='20s', writeTimeout='30s'))
                msg, kind = flash(resp)
                self.assertEqual(kind, 'success', msg)
                self.assertEqual(value_of(self.cfg(), key), {'logLevel': 'debug', 'readTimeout': '20s', 'writeTimeout': '30s'}[key])
                self.assert_file_ok()

    def test_all_three_missing(self):
        self.put(without(BASE, 'logLevel', 'readTimeout', 'writeTimeout'))
        resp = self.client.post('/save_basic', data=dict(logLevel='warn', readTimeout='5s', writeTimeout='6s'))
        self.assertEqual(flash(resp)[1], 'success')
        text = self.cfg()
        self.assertEqual((value_of(text, 'logLevel'), value_of(text, 'readTimeout'), value_of(text, 'writeTimeout')), ('warn', '5s', '6s'))


class ProtocolSwitch(Case):
    def test_each_missing_line_is_added_and_reads_back(self):
        for proto in ('rtsp', 'rtmp', 'hls', 'webrtc', 'srt'):
            for enabled, word in ((True, 'yes'), (False, 'no')):
                with self.subTest(protocol=proto, enabled=enabled):
                    self.put(without(BASE, proto))
                    resp = self.client.post('/api/protocols/toggle', json={'protocol': proto, 'enabled': enabled})
                    self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
                    self.assertTrue(resp.get_json()['success'])
                    self.assertEqual(value_of(self.cfg(), proto), word)
                    self.assert_file_ok()


class ListenPorts(Case):
    def test_each_missing_address_line_is_added(self):
        for field in ('rtspAddress', 'rtspsAddress', 'rtmpAddress', 'rtmpsAddress', 'hlsAddress', 'srtAddress', 'webrtcAddress'):
            with self.subTest(field=field):
                self.put(without(BASE, field))
                self.assertTrue(self.mod.set_listen_address(field, '9123'))
                self.assertEqual(value_of(self.cfg(), field), ':9123')
                self.assert_file_ok()

    def test_a_loopback_binding_that_is_there_is_still_kept(self):
        self.put(BASE.replace('hlsAddress: :8888', 'hlsAddress: 127.0.0.1:8888'))
        self.assertTrue(self.mod.set_listen_address('hlsAddress', '9000'))
        self.assertEqual(value_of(self.cfg(), 'hlsAddress'), '127.0.0.1:9000')


class HlsTuning(Case):
    FORM = dict(hlsVariant='fmp4', hlsSegmentCount='9', hlsSegmentDuration='2s', hlsPartDuration='300ms',
                hlsSegmentMaxSize='64M', hlsAlwaysRemux='yes', hlsMuxerCloseAfter='45s', writeQueueSize='1024',
                rtspDemuxMpegts='true')

    def check(self):
        resp = self.client.post('/save_hls', data=self.FORM)
        self.assertEqual(flash(resp)[1], 'success', flash(resp)[0])
        text = self.cfg()
        for key in ('hlsVariant', 'hlsSegmentCount', 'hlsSegmentDuration', 'hlsPartDuration', 'hlsSegmentMaxSize',
                    'hlsAlwaysRemux', 'hlsMuxerCloseAfter', 'writeQueueSize'):
            self.assertEqual(value_of(text, key), self.FORM[key], key)
        YAML().load(text)

    def test_neither_the_keys_nor_the_hls_line_exist(self):
        keys = ('hls', 'hlsVariant', 'hlsSegmentCount', 'hlsSegmentDuration', 'hlsPartDuration', 'hlsSegmentMaxSize',
                'hlsAlwaysRemux', 'hlsMuxerCloseAfter', 'writeQueueSize')
        self.put(without(BASE, *keys))
        self.check()

    def test_the_keys_are_missing_but_the_hls_line_is_there(self):
        self.put(without(BASE, 'hlsVariant', 'writeQueueSize', 'hlsAlwaysRemux'))
        self.check()


class RecordingRetention(Case):
    def save(self, **body):
        return self.client.post('/api/recordings/settings', json=body)

    def test_null_empty_and_number_are_refused_and_change_nothing(self):
        for retention in (None, '', '   ', 72):
            with self.subTest(retention=retention):
                before = self.cfg()
                resp = self.save(enabled=True, retention=retention)
                self.assertEqual(resp.status_code, 400, resp.get_data(as_text=True))
                self.assertFalse(resp.get_json()['success'])
                self.assertIn('retention', resp.get_json()['error'])
                self.assertEqual(self.cfg(), before)
                self.assertNotIn('None', self.cfg())

    def test_a_real_retention_still_saves(self):
        for retention, want in (('72h', '72h'), ('0', '0s')):
            with self.subTest(retention=retention):
                resp = self.save(enabled=True, retention=retention)
                self.assertTrue(resp.get_json()['success'], resp.get_json())
                self.assertIn('  recordDeleteAfter: ' + want, self.cfg())


class KuBandConf(Case):
    def test_missing_lines_are_added(self):
        for text in ('# only a comment\nDELAY_MS=500\n', '', 'SOURCE_IP=\n', 'INTERFACE=eth0', 'DELAY_MS=5'):
            with self.subTest(conf=text):
                out = self.mod.update_simulator_conf_text(text, '203.0.113.5', 'eth1')
                self.assertRegex(out, r'(?m)^SOURCE_IP=203\.0\.113\.5$')
                self.assertRegex(out, r'(?m)^INTERFACE=eth1$')
                self.assertEqual(len(re.findall(r'(?m)^SOURCE_IP=', out)), 1)
                self.assertEqual(len(re.findall(r'(?m)^INTERFACE=', out)), 1)
                self.assertTrue(out.endswith('\n'))

    def test_existing_lines_are_replaced_in_place(self):
        out = self.mod.update_simulator_conf_text('SOURCE_IP=1.2.3.4\nINTERFACE=eth0\nX=1\n', '203.0.113.5', 'ens3')
        self.assertEqual(out, 'SOURCE_IP=203.0.113.5\nINTERFACE=ens3\nX=1\n')

    def test_the_route_writes_both_lines_into_a_trimmed_conf_before_it_runs_the_script(self):
        sim = os.path.join(self._tmp.name, 'sim')
        os.makedirs(sim)
        conf = os.path.join(sim, 'ku_band_simulator.conf')
        open(conf, 'w').write('# only a comment\nDELAY_MS=500\n')
        self.mod.SIMULATOR_DIR = sim
        seen = []
        self.mod._run_simulator_script = lambda action: (seen.append((action, open(conf).read())) or ('', 200))
        with mock.patch.object(self.mod.socket, 'gethostbyname', lambda h: '203.0.113.5'):
            self.client.post('/api/ku-band-simulator/on-for-source', json={'sourceUrl': 'srt://cam.example.com:8890', 'interface': 'eth1'})
        self.assertEqual(seen[0][0], 'on')
        self.assertIn('SOURCE_IP=203.0.113.5\n', seen[0][1])
        self.assertIn('INTERFACE=eth1\n', seen[0][1])


if __name__ == '__main__':
    unittest.main()
