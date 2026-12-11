"""Console saves with an empty or missing value must not wipe the box's settings (ops #2060).

Found in the 10.4.15 T&E (ops #2041), saving every form with empty, missing and set values:
  1. Advanced tab: Save with an empty YAML box answered "YAML saved successfully" and left a
     0-byte mediamtx.yml (every setting gone, MediaMTX would not start on the next restart).
  2. HLS tab: a post with HLS fields missing answered success and wrote the built-in defaults
     over the box's values (segment count 3 to 7, duration 500ms to 1s, ...).
  3. Protocol switch: a post with `enabled` missing turned the protocol OFF.
(The SRT passphrase finding of the same report is already fixed on dev: ops #1818 and #1863.)

Run: python3 -I -m pytest tests/test_editor_empty_saves_ops2060.py -q   (needs flask, ruamel.yaml, psutil)
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_settings_matrix_ops1819 import BASE, MatrixCase, flash, value_of, with_line  # noqa: E402

# The box has values that are NOT the built-in defaults, so a write of defaults shows.
BOX = (BASE.replace('hlsSegmentCount: 7', 'hlsSegmentCount: 3')
           .replace('hlsSegmentDuration: 1s', 'hlsSegmentDuration: 500ms')
           .replace('hlsVariant: mpegts', 'hlsVariant: fmp4')
           .replace('writeQueueSize: 512', 'writeQueueSize: 1024')
           .replace('rtspDemuxMpegts: false', 'rtspDemuxMpegts: true'))


class SaveYamlEmpty(MatrixCase):
    def test_empty_blank_or_missing_yaml_is_refused_and_the_file_is_untouched(self):
        for label, form in (('empty', {'yaml_content': ''}), ('spaces', {'yaml_content': '  \n\n  '}),
                            ('comments only', {'yaml_content': '# nothing here\n'}), ('missing', {})):
            with self.subTest(yaml=label):
                before = self.cfg()
                resp = self.client.post('/save_yaml', data=form)
                message, kind = flash(resp)
                self.assertEqual(kind, 'danger', message)
                self.assertNotIn('saved successfully', message)
                self.assertEqual(self.cfg(), before, 'a refused save must not change mediamtx.yml')
                self.assertGreater(os.path.getsize(self.mod.CONFIG_FILE), 0)

    def test_yaml_that_is_not_a_settings_map_is_refused(self):
        for label, text in (('plain word', 'hello'), ('list', '- a\n- b\n'), ('number', '42\n')):
            with self.subTest(yaml=label):
                before = self.cfg()
                message, kind = flash(self.client.post('/save_yaml', data={'yaml_content': text}))
                self.assertEqual(kind, 'danger', message)
                self.assertEqual(self.cfg(), before)

    def test_a_real_config_still_saves(self):
        text = BASE.replace('logLevel: info', 'logLevel: debug')
        message, kind = flash(self.client.post('/save_yaml', data={'yaml_content': text}))
        self.assertEqual(kind, 'success', message)
        self.assertIn('YAML saved successfully', message)
        self.assertEqual(value_of(self.cfg(), 'logLevel'), 'debug')

    def test_validate_does_not_call_an_empty_box_valid(self):
        for form in ({'yaml_content': ''}, {}):
            with self.subTest(form=form):
                message, kind = flash(self.client.post('/validate_yaml', data=form))
                self.assertEqual(kind, 'danger', message)
                self.assertNotIn('valid ✓', message)


class SaveHlsMissingFields(MatrixCase):
    KEYS = ('hlsVariant', 'hlsSegmentCount', 'hlsSegmentDuration', 'hlsPartDuration',
            'hlsSegmentMaxSize', 'hlsAlwaysRemux', 'hlsMuxerCloseAfter', 'writeQueueSize')

    def test_a_form_with_no_hls_fields_is_refused_and_changes_nothing(self):
        self.put(BOX)
        before = self.cfg()
        message, kind = flash(self.post('/save_hls'))
        self.assertEqual(kind, 'danger', message)
        self.assertEqual(self.cfg(), before)
        self.assertEqual(self.restarts, [], 'a refused save must not restart MediaMTX')

    def test_a_field_missing_from_the_form_keeps_the_box_value(self):
        self.put(BOX)
        for key in self.KEYS:
            with self.subTest(missing=key):
                self.put(BOX)
                form = {'hlsVariant': 'fmp4', 'hlsSegmentCount': '3', 'hlsSegmentDuration': '500ms',
                        'hlsPartDuration': '200ms', 'hlsSegmentMaxSize': '50M', 'hlsAlwaysRemux': 'no',
                        'hlsMuxerCloseAfter': '60s', 'writeQueueSize': '1024', 'rtspDemuxMpegts': 'true'}
                del form[key]
                message, kind = flash(self.client.post('/save_hls', data=form))
                self.assertEqual(kind, 'success', message)
                self.assertEqual(value_of(self.cfg(), 'hlsSegmentCount'), '3')
                self.assertEqual(value_of(self.cfg(), 'hlsSegmentDuration'), '500ms')
                self.assertEqual(value_of(self.cfg(), 'hlsVariant'), 'fmp4')
                self.assertEqual(value_of(self.cfg(), 'writeQueueSize'), '1024')

    def test_a_field_missing_from_the_form_and_from_the_file_gets_the_default(self):
        self.put(with_line(BOX, 'hlsPartDuration', 'missing'))
        message, kind = flash(self.client.post('/save_hls', data={'hlsVariant': 'fmp4'}))
        self.assertEqual(kind, 'success', message)
        self.assertEqual(value_of(self.cfg(), 'hlsPartDuration'), '200ms')
        self.assertEqual(value_of(self.cfg(), 'hlsSegmentCount'), '3')


class ToggleMissingEnabled(MatrixCase):
    def test_missing_or_non_boolean_enabled_is_refused_and_the_protocol_stays_as_it_was(self):
        for protocol in ('rtsp', 'rtmp', 'hls', 'webrtc', 'srt'):
            for label, body in (('missing', {'protocol': protocol}), ('null', {'protocol': protocol, 'enabled': None}),
                                ('text', {'protocol': protocol, 'enabled': 'no'}), ('empty', {'protocol': protocol, 'enabled': ''})):
                with self.subTest(protocol=protocol, enabled=label):
                    before = self.cfg()
                    resp = self.client.post('/api/protocols/toggle', json=body)
                    self.assertEqual(resp.status_code, 400, resp.get_data(as_text=True))
                    self.assertFalse(resp.get_json()['success'])
                    self.assertEqual(self.cfg(), before)
                    self.assertEqual(self.restarts, [])

    def test_a_body_that_is_not_json_is_refused_with_400(self):
        resp = self.client.post('/api/protocols/toggle', data='protocol=rtsp&enabled=false')
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(resp.get_json()['success'])

    def test_true_and_false_still_work(self):
        for enabled, want in ((False, 'no'), (True, 'yes')):
            with self.subTest(enabled=enabled):
                resp = self.client.post('/api/protocols/toggle', json={'protocol': 'srt', 'enabled': enabled})
                self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
                self.assertEqual(value_of(self.cfg(), 'srt'), want)


if __name__ == '__main__':
    unittest.main()
