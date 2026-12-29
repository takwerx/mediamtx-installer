"""The dev channel update check must not say "up to date" after a console Rollback (ops #2939).

Found in the v2.1.29 T&E. A box on the dev channel did Update Now (the editor records the hash of the dev
file it pulled, the "dev baseline"), then a console Rollback to v2.1.26. The older file ran again, but the
check compared the dev tip with the old baseline, found them equal and said `update_available: false`.

The baseline can't be replaced by hashing the installed file (infra-TAK's ensure_overlay.py changes that file
at every start), so the baseline is dropped whenever another file is put in place: a Rollback, or an update
from the main channel. With no baseline the dev check offers an update, and the next dev pull records one.

Run: python3 -I -m unittest discover -s tests -v   (needs flask, ruamel.yaml, psutil, requests)
"""
import hashlib
import json
import os
import sys
import unittest
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_download_pins import EditorTestCase, FakeResponse  # noqa: E402

DEV_TIP = ('CURRENT_VERSION = "v2.1.29-dev"\n' + '# padding so the file is long enough to be taken as an editor\n' * 40).encode()
OLD_BUILD = 'CURRENT_VERSION = "v2.1.26"\ndef is_password_hashed(stored):\n    return True\n'


class DevBaselineAfterRollbackTest(EditorTestCase):
    def setUp(self):
        super().setUp()
        m = self.mod
        self.dir = os.path.dirname(m.DEV_BASELINE_FILE)
        self.live = os.path.join(self.dir, 'mediamtx_config_editor.py')
        with open(self.live, 'w') as f:
            f.write('CURRENT_VERSION = "v2.1.29-dev"\n')
        with open(m.USERS_FILE, 'w') as f:
            json.dump([{'username': 'admin', 'password': m.hash_password('pw'), 'role': 'admin'}], f)
        m.set_update_channel('dev')
        self.backup = 'mediamtx_config_editor.py.backup_20260101_000000'
        with open(os.path.join(self.dir, self.backup), 'w') as f:
            f.write(OLD_BUILD)

    def dev_check(self, tip=DEV_TIP):
        with mock.patch.object(urllib.request, 'urlopen', lambda req, *a, **k: FakeResponse(tip)):
            return self.client.get('/api/update/check').get_json()

    def rollback(self):
        with mock.patch.object(self.mod, 'schedule_editor_self_restart', return_value=True):
            return self.client.post('/api/webeditor/rollback', json={'filename': self.backup})

    def baseline_is(self, tip):
        self.mod.set_dev_baseline(hashlib.sha256(tip).hexdigest())

    def test_the_check_offers_an_update_after_a_rollback(self):
        # The state the box is in after Update Now: the baseline is the hash of the dev tip.
        self.baseline_is(DEV_TIP)
        self.assertFalse(self.dev_check()['update_available'], 'before the rollback the box is up to date')
        r = self.rollback()
        self.assertEqual(r.status_code, 200, r.get_json())
        with open(self.live) as f:
            self.assertIn('v2.1.26', f.read(), 'the older editor is back')
        self.assertTrue(self.dev_check()['update_available'], 'the older editor runs, so the dev tip is an update')

    def test_a_check_with_no_rollback_still_says_up_to_date(self):
        self.baseline_is(DEV_TIP)
        self.assertFalse(self.dev_check()['update_available'])
        self.assertTrue(self.dev_check(DEV_TIP + b'# a newer commit\n')['update_available'])

    def test_the_rollback_works_when_there_is_no_baseline_file(self):
        self.assertFalse(os.path.exists(self.mod.DEV_BASELINE_FILE))
        r = self.rollback()
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertTrue(self.dev_check()['update_available'])

    def test_a_baseline_that_cannot_be_removed_never_stops_the_rollback(self):
        self.baseline_is(DEV_TIP)
        with mock.patch.object(self.mod.os, 'remove', side_effect=PermissionError(13, 'denied')):
            r = self.rollback()
        self.assertEqual(r.status_code, 200, r.get_json())
        with open(self.live) as f:
            self.assertIn('v2.1.26', f.read())
        # the fall-back: an empty baseline reads the same as none
        self.assertIsNone(self.mod.get_dev_baseline())
        self.assertTrue(self.dev_check()['update_available'])

    def test_a_baseline_that_can_be_neither_removed_nor_written_never_stops_the_rollback(self):
        self.baseline_is(DEV_TIP)
        with mock.patch.object(self.mod.os, 'remove', side_effect=PermissionError(13, 'denied')), \
                mock.patch('builtins.open', side_effect=PermissionError(13, 'denied')) as op:
            self.mod.clear_dev_baseline()  # must not raise
        self.assertTrue(op.called)

    def test_update_now_records_a_new_baseline_after_a_rollback(self):
        # The whole loop on the dev channel: rollback, the check offers the tip, Update Now pulls it,
        # the check says up to date again.
        self.baseline_is(DEV_TIP)
        self.rollback()
        self.assertTrue(self.dev_check()['update_available'])
        with mock.patch.object(urllib.request, 'urlopen', lambda req, *a, **k: FakeResponse(DEV_TIP)), \
                mock.patch.object(self.mod, 'schedule_editor_self_restart', return_value=True):
            r = self.client.post('/api/update/apply')
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(self.mod.get_dev_baseline(), hashlib.sha256(DEV_TIP).hexdigest())
        self.assertFalse(self.dev_check()['update_available'])

    def test_an_update_from_the_main_channel_drops_the_dev_baseline(self):
        # A box that went dev, then main: the baseline describes a dev file that is no longer installed.
        self.baseline_is(DEV_TIP)
        self.mod.set_update_channel('main')
        release = {'tag_name': 'v9.9.9', 'assets': []}
        text = DEV_TIP.replace(b'v2.1.29-dev', b'v9.9.9')
        sums = {self.mod.EDITOR_FILE_NAME: hashlib.sha256(text).hexdigest()}
        with mock.patch.object(self.mod, 'github_latest_release', return_value=(release, {})), \
                mock.patch.object(self.mod, 'fetch_editor_checksums', return_value=(sums, '')), \
                mock.patch.object(urllib.request, 'urlopen', lambda req, *a, **k: FakeResponse(text)), \
                mock.patch.object(self.mod, 'schedule_editor_self_restart', return_value=True):
            r = self.client.post('/api/update/apply')
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertFalse(os.path.exists(self.mod.DEV_BASELINE_FILE))
        self.mod.set_update_channel('dev')
        self.assertTrue(self.dev_check()['update_available'])


if __name__ == '__main__':
    unittest.main()
