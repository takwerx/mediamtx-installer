"""After a Rollback across a pin bump, the old editor must not log a failed venv rebuild (ops #1601).

The console's Rollback puts the older editor file back and leaves the venv alone. The venv then holds the
newer pins (v2.1.23 bumps charset-normalizer to 3.5.3), the older file lists 3.5.2 in its VENV_PINS, and at
start it tried to rebuild: it built a venv from the channel's requirements.txt (3.5.3), checked it against
its own pins (3.5.2), and failed every time. The editor kept working, but it wrote a WARNING and a
`failed` state for nothing.

Two fixes are tested here:
  * the rebuild stops early, with no pip run, when the channel's requirements can never match this
    editor's pins and the venv already holds the channel's versions;
  * the Rollback itself records that the venv was built for the version it leaves, so the older editor
    (v2.1.19 to v2.1.22 included, which run the code before this fix) does not try at all.

Run: python3 -m unittest discover -s tests -v   (needs flask, ruamel.yaml, psutil, requests)
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from test_console_password_hashing import load_editor

HASH = ' \\\n    --hash=sha256:' + 'a' * 64 + '\n'


def requirements_text(pins):
    return ''.join(name + '==' + ver + HASH for name, ver in pins.items())


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix='mtx_rbvenv_')
        cls.m = load_editor(cls._tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def setUp(self):
        m = self.m
        for p in (m.VENV_DIR, m.VENV_PREV_DIR, m.VENV_NEW_DIR):
            shutil.rmtree(p, ignore_errors=True)
        os.makedirs(os.path.join(m.VENV_DIR, 'bin'))
        if os.path.exists(m.VENV_REFRESH_STATE):
            os.remove(m.VENV_REFRESH_STATE)
        # The older editor: the pins of this build, one of them (charset-normalizer) one release behind.
        self.old_pins = dict(m.VENV_PINS, **{'charset-normalizer': '3.5.2'})
        # The venv and the channel's requirements.txt hold this build's pins: the "newer" ones.
        self.venv_versions = dict(m.VENV_PINS)

    def installed(self, name):
        v = self.venv_versions.get(name)
        if v is None:
            from importlib import metadata
            raise metadata.PackageNotFoundError(name)
        return v

    def old_editor(self):
        """The editor's own pins are the older ones, as in the file a Rollback puts back."""
        return mock.patch.dict(self.m.VENV_PINS, self.old_pins, clear=True)


class RefreshAfterRollbackTest(Base):
    @staticmethod
    def built(calls):
        """The commands that build or fill a venv (the interpreter version check before them does not.)"""
        return [c for c in calls if '-m venv' in ' '.join(c) or 'pip' in ' '.join(c)]

    def run_refresh(self, requirements, calls):
        m = self.m
        want_check = {}

        def run(cmd, **kw):
            calls.append(cmd)
            joined = ' '.join(cmd)
            if '-m venv' in joined:
                os.makedirs(os.path.join(m.VENV_NEW_DIR, 'bin'))
            if '-c' in cmd and 'packages differ from the pins' in joined:
                # What the real check does in the new venv: the pins of THIS editor against what pip installed.
                pins = json.loads(cmd[-1])
                built = dict(l.split('==') for l in
                             (x.split(' ')[0] for x in requirements.split('\n') if '==' in x))
                bad = [n for n, v in pins.items() if built.get(n) != v]
                if bad:
                    return subprocess.CompletedProcess(cmd, 1, '', 'AssertionError: packages differ from the pins: ' + ', '.join(bad))
            if 'import psutil' in joined and 'flask' not in joined:
                return subprocess.CompletedProcess(cmd, 1, '', '')
            return subprocess.CompletedProcess(cmd, 0, '', '')
        with self.old_editor(), \
                mock.patch('importlib.metadata.version', side_effect=self.installed), \
                mock.patch.object(m.shutil, 'which', side_effect=lambda n: {'python3': '/usr/bin/python3'}.get(n)):
            return m.refresh_venv_to_newer_python(run=run, fetch=lambda url: requirements, editor_file=__file__,
                                                  old_python=False, running_python='/nonexistent/python3')

    def test_a_venv_that_already_holds_the_channels_pins_is_not_rebuilt(self):
        calls = []
        ok, msg = self.run_refresh(requirements_text(self.venv_versions), calls)
        self.assertIsNone(ok, msg)
        self.assertIn('charset-normalizer', msg)
        self.assertEqual(self.built(calls), [], 'no venv was built and no pip ran')
        self.assertTrue(os.path.isdir(self.m.VENV_DIR))
        self.assertFalse(os.path.exists(self.m.VENV_PREV_DIR))

    def test_a_venv_that_holds_neither_set_fails_at_once_and_is_untouched(self):
        self.venv_versions['urllib3'] = '2.6.3'
        calls = []
        ok, msg = self.run_refresh(requirements_text(dict(self.m.VENV_PINS)), calls)
        self.assertIs(ok, False, msg)
        self.assertIn('charset-normalizer', msg)
        self.assertEqual(self.built(calls), [], 'a rebuild that cannot pass its own check must not run pip')
        self.assertTrue(os.path.isdir(self.m.VENV_DIR))

    def test_matching_pins_still_rebuild_a_stale_venv(self):
        # The normal #1129 case must keep working: the channel and this editor agree, the venv is behind.
        self.old_pins = dict(self.m.VENV_PINS)
        self.venv_versions['urllib3'] = '2.6.3'
        calls = []
        ok, msg = self.run_refresh(requirements_text(self.old_pins), calls)
        self.assertTrue(ok, msg)
        self.assertTrue(any('-m venv' in ' '.join(c) for c in calls))
        self.assertTrue(os.path.isdir(self.m.VENV_PREV_DIR))

    def test_a_requirements_file_that_lists_only_some_pins_still_goes_through_the_check(self):
        # An odd file (fewer packages than VENV_PINS) is left to the check at the end, as before.
        calls = []
        ok, msg = self.run_refresh(requirements_text({'flask': '3.1.3'}), calls)
        self.assertTrue(any('-m venv' in ' '.join(c) for c in calls), calls)


class StartupAfterRollbackTest(Base):
    def start(self, result):
        m = self.m

        class Inline:
            def __init__(self, target, **kw):
                self.target = target

            def start(self):
                self.target()
        with mock.patch.object(m, 'venv_refresh_needed', return_value=True), \
                mock.patch.object(m, 'refresh_venv_to_newer_python', return_value=result), \
                mock.patch.object(m, 'schedule_editor_self_restart') as restart, \
                mock.patch.object(m.threading, 'Thread', Inline):
            m.start_venv_refresh()
        return restart

    def test_nothing_to_rebuild_is_recorded_as_skipped_and_logged_without_a_warning(self):
        with mock.patch('builtins.print') as pr:
            restart = self.start((None, 'the venv already holds the versions in requirements.txt'))
        restart.assert_not_called()
        state = json.load(open(self.m.VENV_REFRESH_STATE))
        self.assertEqual(state['status'], 'skipped')
        self.assertEqual(state['version'], self.m.CURRENT_VERSION)
        self.assertFalse(any('WARNING' in str(c) for c in pr.call_args_list), pr.call_args_list)

    def test_a_failure_is_still_recorded_as_failed_with_a_warning(self):
        with mock.patch('builtins.print') as pr:
            self.start((False, 'pip install failed'))
        self.assertEqual(json.load(open(self.m.VENV_REFRESH_STATE))['status'], 'failed')
        self.assertTrue(any('WARNING' in str(c) for c in pr.call_args_list))

    def needed(self, state, installed):
        return self.m.venv_refresh_needed(prefix=self.m.VENV_DIR, version_info=(3, 12, 3), euid=0, have_dnf=False,
                                          state=state, now=1000.0, installed=installed)

    def test_a_skipped_start_is_not_repeated_for_the_same_version(self):
        stale = dict(self.m.VENV_PINS, **{'charset-normalizer': '9.9.9'})
        skipped = {'status': 'skipped', 'time': 1000.0, 'version': self.m.CURRENT_VERSION}
        self.assertFalse(self.needed(skipped, stale))
        self.assertTrue(self.needed(dict(skipped, version='v0.0.0'), stale))


class RollbackRecordTest(Base):
    """The rollback writes the state the OLDER editor reads: status done, its own version. The older editors
    (v2.1.19 to v2.1.22) already stop on that pair, so they need no change."""

    NEW = 'CURRENT_VERSION = "v2.1.23"\n'
    OLD_FILE = None

    def setUp(self):
        super().setUp()
        self.dir = os.path.dirname(self.m.VENV_REFRESH_STATE)
        self.live = os.path.join(self.dir, 'mediamtx_config_editor.py')
        with open(self.live, 'w') as f:
            f.write(self.NEW)
        with open(self.m.USERS_FILE, 'w') as f:
            json.dump([{'username': 'alice', 'password': self.m.hash_password('pw'), 'role': 'admin'}], f)

    def old_build(self, version, pins):
        body = ', '.join("'%s': '%s'" % kv for kv in pins.items())
        return ('CURRENT_VERSION = "%s"\ndef is_password_hashed(stored):\n    return True\n'
                'VENV_PINS = {%s}\n' % (version, body))

    def rollback(self, text, prefix=None, **patch):
        name = 'mediamtx_config_editor.py.backup_20260101_000000'
        with open(os.path.join(self.dir, name), 'w') as f:
            f.write(text)
        c = self.m.app.test_client()
        with c.session_transaction() as s:
            s['logged_in'] = True
            s['role'] = 'admin'
            s['username'] = 'alice'
        with mock.patch('importlib.metadata.version', side_effect=self.installed), \
                mock.patch('sys.prefix', self.m.VENV_DIR if prefix is None else prefix), \
                mock.patch.object(self.m, 'schedule_editor_self_restart', return_value=True):
            return c.post('/api/webeditor/rollback', json={'filename': name})

    def state(self):
        with open(self.m.VENV_REFRESH_STATE) as f:
            return json.load(f)

    def test_rollback_across_a_pin_bump_tells_the_older_editor_not_to_rebuild(self):
        r = self.rollback(self.old_build('v2.1.22', self.old_pins))
        self.assertEqual(r.status_code, 200, r.get_json())
        state = self.state()
        self.assertEqual(state['status'], 'done')
        self.assertEqual(state['version'], 'v2.1.22')
        self.assertIn('charset-normalizer', state['message'])
        # and the older editor's own decision, with its pins and the venv as they are after the rollback:
        with mock.patch.dict(self.m.VENV_PINS, self.old_pins, clear=True), \
                mock.patch.object(self.m, 'CURRENT_VERSION', 'v2.1.22'):
            self.assertFalse(self.m.venv_refresh_needed(prefix=self.m.VENV_DIR, version_info=(3, 12, 3), euid=0,
                                                        have_dnf=False, state=state, now=2000.0,
                                                        installed=dict(self.venv_versions)))

    def test_rollback_to_a_build_with_the_same_pins_writes_nothing(self):
        r = self.rollback(self.old_build('v2.1.22', self.m.VENV_PINS))
        self.assertEqual(r.status_code, 200)
        self.assertFalse(os.path.exists(self.m.VENV_REFRESH_STATE))

    def test_rollback_to_a_build_without_pins_writes_nothing(self):
        r = self.rollback('CURRENT_VERSION = "v2.1.16"\ndef is_password_hashed(stored):\n    return True\n')
        self.assertEqual(r.status_code, 200)
        self.assertFalse(os.path.exists(self.m.VENV_REFRESH_STATE))

    def test_a_venv_that_was_never_in_step_with_this_build_is_left_to_the_rebuild(self):
        # The venv is behind the build being left (a rebuild is still due): do not hide it.
        self.venv_versions['urllib3'] = '2.6.3'
        r = self.rollback(self.old_build('v2.1.22', self.old_pins))
        self.assertEqual(r.status_code, 200)
        self.assertFalse(os.path.exists(self.m.VENV_REFRESH_STATE))

    def test_not_written_for_infra_tak_where_the_editor_is_not_on_the_standalone_venv(self):
        r = self.rollback(self.old_build('v2.1.22', self.old_pins), prefix='/usr')
        self.assertEqual(r.status_code, 200)
        self.assertFalse(os.path.exists(self.m.VENV_REFRESH_STATE))

    def test_a_state_file_that_cannot_be_written_never_stops_the_rollback(self):
        with mock.patch.object(self.m, 'VENV_REFRESH_STATE', os.path.join(self.dir, 'no-such-folder', 'state.json')):
            r = self.rollback(self.old_build('v2.1.22', self.old_pins))
        self.assertEqual(r.status_code, 200, r.get_json())
        with open(self.live) as f:
            self.assertIn('v2.1.22', f.read())


if __name__ == '__main__':
    unittest.main()
