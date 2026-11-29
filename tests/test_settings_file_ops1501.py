"""The web editor's address, port, config path and backup folder survive an update (ops #1501).

A customer edited the web editor's listen line by hand (his private VPN address instead of every
address). The next update replaced the whole editor file, the edit was gone, and the editor listened on
every address again. Now four settings, WEB_IP, WEB_PORT, CONFIG_FILE and BACKUP_DIRECTORY, live in
/etc/mediamtxmanager/config, a file no update or installer run replaces. On the first start after an
update, a hand edit in the file that was replaced is copied there, so nothing moves.

Run: python3 -I -m unittest discover -s tests -v   (needs flask, ruamel.yaml, psutil, requests)
Run against another editor file (the proof that the tests fail without the fix):
     MTX_EDITOR_UNDER_TEST=/path/to/old/mediamtx_config_editor.py python3 -I -m unittest tests.test_settings_file_ops1501

The editor file is run for real, as `__main__` the way systemd starts it, with Flask's run method
replaced by one that writes down the host and port it was given. /opt, /usr/local and /etc/mediamtxmanager
are moved into a temp folder the same way the other tests do it.
"""
import contextlib
import glob
import io
import os
import re
import stat
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
ROOT = os.path.join(HERE, '..')
EDITOR = os.environ.get('MTX_EDITOR_UNDER_TEST') or os.path.join(ROOT, 'config-editor', 'mediamtx_config_editor.py')

DEV_COUNTS_OF_INFRA_TAK_STRINGS = {
    # What infra-TAK searches this file for (infra-TAK app.py, ensure_overlay.py and the Patch button): each of these
    # strings must be in the file exactly as often as it was before ops #1501.
    "port=5000": 1,                       # the listen line; infra-TAK changes the first one it finds
    "host='0.0.0.0'": 1,                  # the listen line; infra-TAK changes every one it finds
    'host="0.0.0.0"': 0,
    'os.environ.get("PORT"': 0,           # present = "already patched": infra-TAK would leave the port alone
    "_INFRATAK_SSE_HEARTBEAT": 2,
    "_MTX_PROBE_V2": 2,
    "app.run(": 1,                        # where infra-TAK puts the LDAP overlay when it finds no app = Flask(
    "app = Flask(": 1,
    "9997": 8,
}
LISTEN_LINE = "app.run(host='0.0.0.0', port=5000, debug=False)"


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)
    if mode is not None:
        os.chmod(path, mode)


class Box:
    """A temp folder that stands in for the server's /opt, /usr/local and /etc/mediamtxmanager."""

    def __init__(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='mtx_1501_')
        self.dir = os.path.realpath(self._tmp.name)
        self.editor_dir = self.dir + '/opt/mediamtx-webeditor'
        self.live = self.editor_dir + '/mediamtx_config_editor.py'
        self.settings = self.dir + '/etc/mediamtxmanager/config'
        self.config = self.dir + '/usr/local/etc/mediamtx.yml'
        self.backup_dir = self.dir + '/usr/local/etc/mediamtx_backups'
        write(self.config, 'logLevel: info\napi: yes\npaths:\n  test-stream:\n    source: publisher\n')
        os.makedirs(self.editor_dir, exist_ok=True)

    def cleanup(self):
        self._tmp.cleanup()

    def source(self, text=None):
        text = read(EDITOR) if text is None else text
        return (text.replace('/etc/mediamtxmanager/', self.dir + '/etc/mediamtxmanager/')
                .replace('/usr/local/', self.dir + '/usr/local/')
                .replace('/opt/', self.dir + '/opt/'))

    def load(self, text=None):
        """The editor file imported (not started): what the other tests do."""
        mod = types.ModuleType('mtx_1501_%d' % id(self))
        mod.__file__ = EDITOR
        sys.modules[mod.__name__] = mod
        exec(compile(self.source(text), EDITOR, 'exec'), mod.__dict__)
        return mod

    def start(self, text=None):
        """The editor file started the way systemd starts it. Returns (module, [kwargs of each run call], printed text)."""
        calls = []

        def fake_run(app_self, *args, **kwargs):
            calls.append(dict(kwargs))

        mod = types.ModuleType('mtx_1501_main')
        mod.__file__ = EDITOR
        mod.__name__ = '__main__'
        out = io.StringIO()
        with mock.patch('flask.Flask.run', fake_run), contextlib.redirect_stdout(out):
            exec(compile(self.source(text), EDITOR, 'exec'), mod.__dict__)
        return mod, calls, out.getvalue()

    # defaults, as the sandboxed editor sees them
    @property
    def default_config(self):
        return self.config

    @property
    def default_backup_dir(self):
        return self.backup_dir

    def old_editor(self, version='v2.1.21', host='0.0.0.0', port=5000, config=None, backup=None, extra=''):
        """The text of an editor file from before the settings file, with the four lines a customer can edit."""
        return ('#!/usr/bin/env python3\n"""an earlier web editor"""\nfrom flask import Flask\n'
                'app = Flask(__name__)\nCURRENT_VERSION = "%s"\n'
                "CONFIG_FILE = '%s'\nBACKUP_DIR = '%s'\n"
                'def is_password_hashed(stored):\n    return True\n%s'
                "if __name__ == '__main__':\n    app.run(host='%s', port=%s, debug=False)\n"
                % (version, config or self.default_config, backup or self.default_backup_dir, extra, host, port))

    def put_backup(self, text, stamp='20261101_120000'):
        path = '%s.backup_%s' % (self.live, stamp)
        write(path, text)
        return path


class BoxCase(unittest.TestCase):
    def setUp(self):
        self.box = Box()
        self.addCleanup(self.box.cleanup)


# ---------------------------------------------------------------------------------------------
# 1. Reading the settings file
# ---------------------------------------------------------------------------------------------
class ReadingTheFile(BoxCase):
    @classmethod
    def setUpClass(cls):
        cls._box = Box()
        cls.m = cls._box.load()

    @classmethod
    def tearDownClass(cls):
        cls._box.cleanup()

    def read(self, text):
        path = os.path.join(self.box.dir, 'cfg')
        write(path, text)
        return self.m.read_settings(path)

    def test_a_missing_file_is_not_a_problem(self):
        self.assertEqual(self.m.read_settings(self.box.dir + '/nope'), ({}, []))

    def test_the_four_settings(self):
        good, problems = self.read('# a comment\n\nWEB_IP=10.8.0.1\nWEB_PORT=5001\nCONFIG_FILE=/srv/mtx.yml\n'
                                   'BACKUP_DIRECTORY=/srv/mtx-backups\n')
        self.assertEqual(good, {'WEB_IP': '10.8.0.1', 'WEB_PORT': '5001', 'CONFIG_FILE': '/srv/mtx.yml',
                                'BACKUP_DIRECTORY': '/srv/mtx-backups'})
        self.assertEqual(problems, [])

    def test_quotes_blank_values_and_the_last_line_win(self):
        good, _ = self.read('WEB_IP="10.8.0.1"\nWEB_PORT=\nCONFIG_FILE=\'/srv/a.yml\'\nCONFIG_FILE=/srv/b.yml\n')
        self.assertEqual(good, {'WEB_IP': '10.8.0.1', 'CONFIG_FILE': '/srv/b.yml'})

    def test_a_private_ipv6_address_and_localhost(self):
        self.assertEqual(self.read('WEB_IP=fd00::1\n')[0], {'WEB_IP': 'fd00::1'})
        self.assertEqual(self.read('WEB_IP=localhost\n')[0], {'WEB_IP': '127.0.0.1'})

    def test_a_bad_address_never_opens_the_editor_to_every_address(self):
        for bad in ('banana', '10.8.0', '10.8.0.1/24', '10.8.0.256', '0.0.0.0.0', 'vpn.example.org'):
            good, problems = self.read('WEB_IP=%s\n' % bad)
            self.assertEqual(good, {'WEB_IP': '127.0.0.1'}, bad)
            self.assertEqual(len(problems), 1, bad)
            self.assertIn('WEB_IP', problems[0])
            self.assertIn('127.0.0.1', problems[0])

    def test_a_bad_port_or_path_is_ignored_with_a_sentence(self):
        for line in ('WEB_PORT=0', 'WEB_PORT=65536', 'WEB_PORT=abc', 'WEB_PORT=-5', 'WEB_PORT=50 00',
                     'CONFIG_FILE=relative/mtx.yml', 'BACKUP_DIRECTORY=backups'):
            good, problems = self.read(line + '\n')
            self.assertEqual(good, {}, line)
            self.assertEqual(len(problems), 1, line)
            self.assertIn(line.split('=')[0], problems[0])

    def test_an_unknown_name_and_a_line_with_no_equals_sign_are_reported(self):
        good, problems = self.read('WEB_HOST=10.8.0.1\nWEB_IP 10.8.0.1\nWEB_PORT=5001\n')
        self.assertEqual(good, {'WEB_PORT': '5001'})
        self.assertEqual(len(problems), 2)

    def test_a_file_that_is_there_but_unreadable_leaves_the_editor_on_loopback(self):
        path = os.path.join(self.box.dir, 'locked')
        write(path, 'WEB_IP=10.8.0.1\n', 0o000)
        if os.access(path, os.R_OK):
            self.skipTest('running as root: a mode 000 file is still readable')
        good, problems = self.m.read_settings(path)
        self.assertEqual(good, {'WEB_IP': '127.0.0.1'})
        self.assertEqual(len(problems), 1)

    def test_binary_garbage_leaves_the_editor_on_loopback(self):
        path = os.path.join(self.box.dir, 'garbage')
        with open(path, 'wb') as f:
            f.write(b'\xff\xfe\x00\x80 not text')
        self.assertEqual(self.m.read_settings(path)[0], {'WEB_IP': '127.0.0.1'})


# ---------------------------------------------------------------------------------------------
# 2. What a hand edit in an earlier editor file gives
# ---------------------------------------------------------------------------------------------
class ReadingAnEarlierEditor(BoxCase):
    def setUp(self):
        super().setUp()
        self.m = self.box.load()

    def test_an_unedited_file_gives_nothing(self):
        self.assertEqual(self.m.settings_from_previous_editor(self.box.old_editor()), {})

    def test_every_hand_edit_is_found(self):
        text = self.box.old_editor(host='10.8.0.1', port=5055, config='/srv/mtx.yml', backup='/srv/mtx-backups')
        self.assertEqual(self.m.settings_from_previous_editor(text),
                         {'WEB_IP': '10.8.0.1', 'WEB_PORT': '5055', 'CONFIG_FILE': '/srv/mtx.yml',
                          'BACKUP_DIRECTORY': '/srv/mtx-backups'})

    def test_one_edit_at_a_time(self):
        for kwargs, want in (({'host': '10.8.0.1'}, {'WEB_IP': '10.8.0.1'}),
                             ({'port': 5001}, {'WEB_PORT': '5001'}),
                             ({'config': '/srv/mtx.yml'}, {'CONFIG_FILE': '/srv/mtx.yml'}),
                             ({'backup': '/srv/b'}, {'BACKUP_DIRECTORY': '/srv/b'})):
            self.assertEqual(self.m.settings_from_previous_editor(self.box.old_editor(**kwargs)), want)

    def test_double_quotes_and_spacing_are_read(self):
        text = self.box.old_editor().replace("app.run(host='0.0.0.0', port=5000, debug=False)",
                                             'app.run( host = "10.8.0.1" , port = 5001 )')
        self.assertEqual(self.m.settings_from_previous_editor(text), {'WEB_IP': '10.8.0.1', 'WEB_PORT': '5001'})

    def test_a_file_that_already_reads_the_settings_file_gives_nothing(self):
        text = self.box.old_editor(host='10.8.0.1') + '\n# reads ' + self.m.SETTINGS_SUPPORT_MARK + '\n'
        self.assertEqual(self.m.settings_from_previous_editor(text), {})

    def test_an_infra_tak_listen_line_is_not_read(self):
        # infra-TAK sets the port from its unit; the address it chose is its own business (ops #1501 forecast)
        text = self.box.old_editor().replace("app.run(host='0.0.0.0', port=5000, debug=False)",
                                             "app.run(host='127.0.0.1', port=int(os.environ.get(\"PORT\", 5080)), debug=False)")
        self.assertEqual(self.m.settings_from_previous_editor(text), {})

    def test_an_infra_tak_editor_keeps_only_the_paths(self):
        text = self.box.old_editor(host='10.8.0.1', port=5055, config='/srv/mtx.yml', backup='/srv/b')
        self.assertEqual(self.m.settings_from_previous_editor(text, managed=True),
                         {'CONFIG_FILE': '/srv/mtx.yml', 'BACKUP_DIRECTORY': '/srv/b'})

    def test_a_listen_line_in_another_shape_gives_nothing_and_does_not_crash(self):
        text = self.box.old_editor().replace("app.run(host='0.0.0.0', port=5000, debug=False)",
                                             'app.run(host=HOST, port=PORT)')
        self.assertEqual(self.m.settings_from_previous_editor(text), {})


# ---------------------------------------------------------------------------------------------
# 3. The first start after an update writes the file
# ---------------------------------------------------------------------------------------------
class FirstStart(BoxCase):
    def setUp(self):
        super().setUp()
        self.m = self.box.load()

    def ensure(self):
        return self.m.ensure_settings_file(self.box.settings, self.box.live)

    def test_a_file_that_exists_is_never_touched(self):
        write(self.box.settings, 'WEB_IP=10.9.9.9\n')
        self.box.put_backup(self.box.old_editor(host='10.8.0.1'))
        self.assertEqual(self.ensure(), ({}, []))
        self.assertEqual(read(self.box.settings), 'WEB_IP=10.9.9.9\n')

    def test_an_empty_file_is_a_file_too(self):
        write(self.box.settings, '')
        self.box.put_backup(self.box.old_editor(host='10.8.0.1'))
        self.ensure()
        self.assertEqual(read(self.box.settings), '')

    def test_a_new_install_gets_a_template_with_nothing_set(self):
        found, notes = self.ensure()
        self.assertEqual(found, {})
        self.assertEqual(self.m.read_settings(self.box.settings), ({}, []))
        text = read(self.box.settings)
        for name, default in (('WEB_IP', '0.0.0.0'), ('WEB_PORT', '5000')):
            self.assertIn('#%s=%s\n' % (name, default), text)
        self.assertEqual(stat.S_IMODE(os.stat(self.box.settings).st_mode), 0o644)

    def test_a_hand_edit_is_kept(self):
        self.box.put_backup(self.box.old_editor(host='10.8.0.1', config='/srv/mtx.yml', backup='/srv/b'))
        found, notes = self.ensure()
        self.assertEqual(found, {'WEB_IP': '10.8.0.1', 'CONFIG_FILE': '/srv/mtx.yml', 'BACKUP_DIRECTORY': '/srv/b'})
        self.assertEqual(self.m.read_settings(self.box.settings),
                         ({'WEB_IP': '10.8.0.1', 'CONFIG_FILE': '/srv/mtx.yml', 'BACKUP_DIRECTORY': '/srv/b'}, []))
        self.assertTrue(any('WEB_IP=10.8.0.1' in n for n in notes), notes)
        self.assertIn('#WEB_PORT=5000\n', read(self.box.settings))      # what was not edited stays a default

    def test_the_newest_backup_is_the_one_that_is_read(self):
        self.box.put_backup(self.box.old_editor(host='10.1.1.1'), '20261001_000000')
        self.box.put_backup(self.box.old_editor(host='10.8.0.1'), '20261101_000000')
        self.box.put_backup(self.box.old_editor(host='10.2.2.2'), '20260901_000000')
        self.assertEqual(self.ensure()[0], {'WEB_IP': '10.8.0.1'})

    def test_the_file_is_written_whole_with_no_temporary_copy_left(self):
        self.box.put_backup(self.box.old_editor(host='10.8.0.1'))
        self.ensure()
        self.assertEqual(os.listdir(os.path.dirname(self.box.settings)), ['config'])

    def test_a_server_that_cannot_write_etc_still_uses_the_old_edit_and_says_how_to_keep_it(self):
        self.box.put_backup(self.box.old_editor(host='10.8.0.1'))
        blocker = os.path.join(self.box.dir, 'etc-is-a-file')
        write(blocker, 'x')
        found, notes = self.m.ensure_settings_file(os.path.join(blocker, 'mediamtxmanager', 'config'), self.box.live)
        self.assertEqual(found, {'WEB_IP': '10.8.0.1'})
        self.assertTrue(any(n.startswith('WARNING') and 'WEB_IP=10.8.0.1' in ' '.join(notes) for n in notes), notes)

    def test_an_infra_tak_editor_that_cannot_write_etc_says_nothing(self):
        self.box.put_backup(self.box.old_editor(host='127.0.0.1', port=5080))
        blocker = os.path.join(self.box.dir, 'etc-is-a-file')
        write(blocker, 'x')
        with mock.patch.dict(os.environ, {'MEDIAMTX_API_URL': 'http://127.0.0.1:9898'}):
            found, notes = self.m.ensure_settings_file(os.path.join(blocker, 'mediamtxmanager', 'config'), self.box.live)
        self.assertEqual((found, notes), ({}, []))

    def test_an_unreadable_backup_is_not_a_crash(self):
        path = self.box.put_backup('x')
        os.chmod(path, 0o000)
        self.addCleanup(os.chmod, path, 0o644)
        if os.access(path, os.R_OK):
            self.skipTest('running as root')
        found, notes = self.ensure()
        self.assertEqual(found, {})
        self.assertTrue(os.path.exists(self.box.settings))


# ---------------------------------------------------------------------------------------------
# 4. The editor really starts on the saved address (the proof tests)
# ---------------------------------------------------------------------------------------------
class StartedEditor(BoxCase):
    def test_update_keeps_a_hand_edited_vpn_address(self):
        """Hand-edited listen line, update replaces the file, first start of the new file: still his address."""
        self.box.put_backup(self.box.old_editor(host='10.8.0.1'))
        mod, calls, out = self.box.start()
        self.assertEqual(len(calls), 1, out)
        self.assertEqual(calls[0]['host'], '10.8.0.1', out)
        self.assertEqual(calls[0]['port'], 5000)
        self.assertFalse(calls[0].get('debug'))
        self.assertIn('WEB_IP=10.8.0.1', read(self.box.settings))
        self.assertIn('http://10.8.0.1:5000', out)

    def test_it_stays_that_way_at_every_later_start_and_update(self):
        self.box.put_backup(self.box.old_editor(host='10.8.0.1'))
        self.box.start()
        # a later update of the editor leaves a backup of a plain file: the settings file still decides
        self.box.put_backup(self.box.old_editor(version='v2.1.23'), '20261201_000000')
        for _ in range(2):
            _, calls, _ = self.box.start()
            self.assertEqual(calls[0]['host'], '10.8.0.1')

    def test_a_hand_edited_port_config_path_and_backup_folder_are_kept_too(self):
        custom_config = self.box.dir + '/srv/mtx.yml'
        write(custom_config, 'logLevel: info\napi: yes\npaths:\n  all_others:\n')
        custom_backups = self.box.dir + '/srv/mtx-backups'
        self.box.put_backup(self.box.old_editor(port=5055, config=custom_config, backup=custom_backups))
        mod, calls, out = self.box.start()
        self.assertEqual(calls[0]['host'], '0.0.0.0')
        self.assertEqual(calls[0]['port'], 5055)
        self.assertEqual(mod.CONFIG_FILE, custom_config)
        self.assertEqual(mod.BACKUP_DIR, custom_backups)
        self.assertTrue(os.path.isdir(custom_backups), 'the backup folder was made where the setting says')
        self.assertIn(custom_config, out)

    def test_a_box_nobody_edited_keeps_listening_on_every_address(self):
        self.box.put_backup(self.box.old_editor())
        mod, calls, out = self.box.start()
        self.assertEqual((calls[0]['host'], calls[0]['port']), ('0.0.0.0', 5000))
        self.assertEqual(mod.CONFIG_FILE, self.box.default_config)
        self.assertEqual(mod.BACKUP_DIR, self.box.default_backup_dir)

    def test_a_new_install_with_no_backup_at_all(self):
        mod, calls, out = self.box.start()
        self.assertEqual((calls[0]['host'], calls[0]['port']), ('0.0.0.0', 5000))
        self.assertTrue(os.path.exists(self.box.settings))

    def test_a_file_the_admin_wrote(self):
        write(self.box.settings, 'WEB_IP=127.0.0.1\nWEB_PORT=5055\n')
        self.box.put_backup(self.box.old_editor(host='10.8.0.1'))
        _, calls, _ = self.box.start()
        self.assertEqual((calls[0]['host'], calls[0]['port']), ('127.0.0.1', 5055))

    def test_a_typo_in_the_address_never_opens_the_editor_to_every_address(self):
        write(self.box.settings, 'WEB_IP=10.8.0.1.5\n')
        _, calls, out = self.box.start()
        self.assertEqual(calls[0]['host'], '127.0.0.1')
        self.assertIn('WARNING', out)
        self.assertIn('WEB_IP', out)

    def test_an_infra_tak_unit_keeps_its_own_address_whatever_the_old_file_said(self):
        # infra-TAK's start-up patch sets 127.0.0.1 and the unit's port; a copy of the old file must not pin them
        self.box.put_backup(self.box.old_editor(host='127.0.0.1', port=5080))
        patched = infra_tak_patch(read(EDITOR))
        with mock.patch.dict(os.environ, {'MEDIAMTX_API_URL': 'http://127.0.0.1:9898', 'PORT': '5081'}):
            _, calls, _ = self.box.start(patched)
        self.assertEqual((calls[0]['host'], calls[0]['port']), ('127.0.0.1', 5081))
        self.assertNotIn('WEB_PORT=', read(self.box.settings).replace('#WEB_PORT=', ''))

    def test_a_server_that_cannot_save_the_file_still_starts_on_the_old_address(self):
        self.box.put_backup(self.box.old_editor(host='10.8.0.1'))
        write(self.box.dir + '/etc', 'x')      # /etc/mediamtxmanager cannot be made
        mod, calls, out = self.box.start()
        self.assertEqual(calls[0]['host'], '10.8.0.1', out)
        self.assertIn('WARNING', out)
        self.assertIn('could not save', out)

    def test_importing_the_file_never_writes_etc(self):
        self.box.put_backup(self.box.old_editor(host='10.8.0.1'))
        self.box.load()
        self.assertFalse(os.path.exists(self.box.settings))

    def test_the_firewall_page_never_offers_to_close_the_editors_own_port(self):
        write(self.box.settings, 'WEB_PORT=5055\n')
        m = self.box.load()
        self.assertIn('5055/tcp', m.protected_firewall_ports())
        self.assertIn('5000/tcp', m.protected_firewall_ports())
        self.assertEqual(m.KNOWN_PORTS['5055/tcp'], ('Web Editor', True))


class ListenOverride(BoxCase):
    def setUp(self):
        super().setUp()
        self.m = self.box.load()
        self.calls = []

        class App:
            def run(app_self, *args, **kwargs):
                self.calls.append((args, kwargs))
        self.app = App()

    def go(self, settings, **kwargs):
        self.app.run = types.MethodType(self.app.__class__.run, self.app)
        self.m.install_listen_override(self.app, settings)
        with contextlib.redirect_stdout(io.StringIO()):
            self.app.run(**kwargs)
        return self.calls[-1][1]

    def test_only_what_the_file_sets_is_replaced(self):
        base = {'host': '0.0.0.0', 'port': 5000, 'debug': False}
        self.assertEqual(self.go({}, **base), base)
        self.assertEqual(self.go({'WEB_IP': '10.8.0.1'}, **base), dict(base, host='10.8.0.1'))
        self.assertEqual(self.go({'WEB_PORT': '5001'}, **base), dict(base, port=5001))
        self.assertEqual(self.go({'WEB_IP': '10.8.0.1', 'WEB_PORT': '5001'}, **base),
                         dict(base, host='10.8.0.1', port=5001))

    def test_a_patched_listen_line_is_left_alone_when_the_file_has_nothing(self):
        # infra-TAK: host 127.0.0.1, port 5080 from the unit
        patched = {'host': '127.0.0.1', 'port': 5080, 'debug': False}
        self.assertEqual(self.go({}, **patched), patched)
        self.assertEqual(self.m.LISTEN, {'host': '127.0.0.1', 'port': 5080})

    def test_the_console_link_in_emails_uses_the_real_address_and_port(self):
        self.go({'WEB_IP': '10.8.0.1', 'WEB_PORT': '5001'}, host='0.0.0.0', port=5000)
        with mock.patch.object(self.m, 'get_streaming_domain', return_value={}), \
                mock.patch.object(self.m, 'load_email_config', return_value={}):
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop('MEDIAMTX_CONSOLE_URL', None)
                self.assertEqual(self.m.get_console_base_url(), 'http://10.8.0.1:5001')


# ---------------------------------------------------------------------------------------------
# 5. Rollback to an editor that does not read the file
# ---------------------------------------------------------------------------------------------
class Rollback(BoxCase):
    def setUp(self):
        super().setUp()
        self.m = self.box.load()
        write(self.box.live, 'CURRENT_VERSION = "v2.1.24"\n# the running file\n')

    def rollback(self, backup_text, settings):
        name = os.path.basename(self.box.put_backup(backup_text, '20261001_000000'))
        c = self.m.app.test_client()
        with c.session_transaction() as s:
            s['logged_in'] = True
            s['role'] = 'admin'
            s['username'] = 'alice'
        with mock.patch.object(self.m, 'schedule_editor_self_restart', return_value=True), \
                mock.patch.dict(self.m.WEB_SETTINGS, settings, clear=True):
            return c.post('/api/webeditor/rollback', json={'filename': name})

    def test_the_older_build_gets_this_boxs_address_so_the_rollback_does_not_open_the_editor(self):
        r = self.rollback(self.box.old_editor(version='v2.1.20'), {'WEB_IP': '10.8.0.1', 'WEB_PORT': '5055'})
        body = r.get_json()
        self.assertEqual(r.status_code, 200, body)
        restored = read(self.box.live)
        self.assertIn("app.run(host='10.8.0.1', port=5055, debug=False)", restored)
        self.assertEqual(body['settings_carried'], ['WEB_IP', 'WEB_PORT'])
        self.assertEqual(body['settings_not_carried'], [])
        self.assertIn('WEB_IP', body['notice'])
        compile(restored, 'restored', 'exec')
        self.assertFalse(os.path.exists(self.box.live + '.new'))

    def test_the_config_path_and_backup_folder_are_carried_too(self):
        r = self.rollback(self.box.old_editor(), {'CONFIG_FILE': '/srv/mtx.yml', 'BACKUP_DIRECTORY': '/srv/b'})
        restored = read(self.box.live)
        self.assertIn("CONFIG_FILE = '/srv/mtx.yml'", restored)
        self.assertIn("BACKUP_DIR = '/srv/b'", restored)
        self.assertEqual(r.get_json()['settings_carried'], ['CONFIG_FILE', 'BACKUP_DIRECTORY'])

    def test_a_line_the_customer_edited_in_that_build_is_left_as_it_is_and_the_answer_says_so(self):
        r = self.rollback(self.box.old_editor(host='10.20.0.1'), {'WEB_IP': '10.8.0.1'})
        body = r.get_json()
        self.assertIn("host='10.20.0.1'", read(self.box.live))
        self.assertEqual(body['settings_carried'], [])
        self.assertEqual(body['settings_not_carried'], ['WEB_IP'])
        self.assertIn('WEB_IP', body['notice'])

    def test_a_line_that_already_matches_is_not_reported(self):
        r = self.rollback(self.box.old_editor(host='10.8.0.1'), {'WEB_IP': '10.8.0.1'})
        self.assertNotIn('settings_carried', r.get_json())
        self.assertNotIn('notice', r.get_json())

    def test_a_build_that_reads_the_file_is_restored_as_it_is(self):
        text = self.box.old_editor(version='v2.1.23') + '\n# reads ' + self.m.SETTINGS_SUPPORT_MARK + '\n'
        r = self.rollback(text, {'WEB_IP': '10.8.0.1'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(read(self.box.live), text)
        self.assertNotIn('settings_carried', r.get_json())

    def test_a_box_with_no_settings_restores_the_backup_byte_for_byte(self):
        text = self.box.old_editor(version='v2.1.20')
        r = self.rollback(text, {})
        self.assertEqual(read(self.box.live), text)
        self.assertNotIn('notice', r.get_json())

    def test_rolling_back_and_forward_again_keeps_the_address(self):
        r = self.rollback(self.box.old_editor(version='v2.1.20'), {'WEB_IP': '10.8.0.1'})
        self.assertEqual(r.status_code, 200)
        write(self.box.settings, 'WEB_IP=10.8.0.1\n')
        # the box updates forward again: the new file is back, the old build is the newest backup
        self.box.put_backup(read(self.box.live), '20261201_000000')
        write(self.box.live, read(EDITOR))
        _, calls, _ = self.box.start()
        self.assertEqual(calls[0]['host'], '10.8.0.1')


# ---------------------------------------------------------------------------------------------
# 6. What infra-TAK does to this file (other product)
# ---------------------------------------------------------------------------------------------
def infra_tak_patch(src):
    """infra-TAK's text patches of the editor listen line, copied from its ensure_overlay.py and its
    Patch button (infra-TAK app.py, read Sun Nov 29, 2026). Each one does nothing when its text is absent."""
    if 'port=5000' in src and 'os.environ.get("PORT"' not in src:
        src = src.replace('port=5000', 'port=int(os.environ.get("PORT", 5080))', 1)
    for quote in ("'", '"'):
        src = src.replace('host=%s0.0.0.0%s' % (quote, quote), 'host=%s127.0.0.1%s' % (quote, quote))
    return src.replace('9997', '9898')


class InfraTak(BoxCase):
    def test_the_strings_infra_tak_looks_for_are_in_the_file_exactly_as_often_as_before(self):
        text = read(EDITOR)
        for needle, count in DEV_COUNTS_OF_INFRA_TAK_STRINGS.items():
            self.assertEqual(text.count(needle), count, 'infra-TAK searches the editor for %r' % needle)

    def test_the_listen_line_is_the_last_line_and_has_not_changed(self):
        lines = [l for l in read(EDITOR).splitlines() if l.strip()]
        self.assertEqual(lines[-1].strip(), LISTEN_LINE)

    def test_infra_taks_patch_still_gives_127_0_0_1_and_the_units_port(self):
        patched = infra_tak_patch(read(EDITOR))
        self.assertNotIn('port=5000', patched)
        self.assertIn("app.run(host='127.0.0.1', port=int(os.environ.get(\"PORT\", 5080)), debug=False)", patched)
        _, calls, _ = self.box.start(patched)
        self.assertEqual((calls[0]['host'], calls[0]['port']), ('127.0.0.1', 5080))

    def test_infra_taks_port_from_the_unit_still_wins_when_the_file_has_no_port(self):
        write(self.box.settings, 'CONFIG_FILE=%s\n' % self.box.config)
        with mock.patch.dict(os.environ, {'PORT': '5081'}):
            _, calls, _ = self.box.start(infra_tak_patch(read(EDITOR)))
        self.assertEqual((calls[0]['host'], calls[0]['port']), ('127.0.0.1', 5081))

    def test_a_remote_hosts_editor_keeps_5080_after_an_editor_update_that_leaves_a_backup(self):
        # infra-TAK's remote deploy only seds the port; the editor's own Update then brings back the
        # original line. The backup holds the 5080 line, so the editor stays where the console expects it.
        remote_old = self.box.old_editor(host='0.0.0.0', port=5080)
        self.box.put_backup(remote_old)
        _, calls, _ = self.box.start()
        self.assertEqual((calls[0]['host'], calls[0]['port']), ('0.0.0.0', 5080))

    def test_the_file_still_compiles_after_every_patch_infra_tak_makes(self):
        compile(infra_tak_patch(read(EDITOR)), 'patched', 'exec')


# ---------------------------------------------------------------------------------------------
# 7. The installer re-run leaves the copy the editor reads
# ---------------------------------------------------------------------------------------------
class InstallerRerun(unittest.TestCase):
    def test_a_rerun_of_the_installer_keeps_a_hand_edit_for_the_first_start(self):
        from installer_sandbox import EDITOR_SCRIPT, Sandbox, fake_mediamtx
        sb = Sandbox()
        self.addCleanup(sb.cleanup)
        sb.installed(fake_mediamtx('1.0.0'), 'logLevel: info\napi: yes\npaths:\n  all_others:\n')
        box = Box()
        self.addCleanup(box.cleanup)
        # the box as the installer's sandbox sees it: its root is where /opt and /usr/local are
        installed = ('#!/usr/bin/env python3\nCURRENT_VERSION = "v2.1.21"\n'
                     "CONFIG_FILE = '%s'\nBACKUP_DIR = '%s'\n"
                     "if __name__ == '__main__':\n    app.run(host='10.8.0.1', port=5000, debug=False)\n"
                     % (sb.root + '/usr/local/etc/mediamtx.yml', sb.root + '/usr/local/etc/mediamtx_backups'))
        live = os.path.join(sb.editor_dir, 'mediamtx_config_editor.py')
        sb.write(live, installed)
        sb.write(os.path.join(sb.editor_dir, 'venv', '.pip_ok'), '')
        sb.checkout(editor_version='2.1.22')
        # the new editor file the installer is given: the real one
        sb.write(os.path.join(sb.work, 'config-editor', 'mediamtx_config_editor.py'), read(EDITOR))
        r = sb.run(EDITOR_SCRIPT)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        backups = glob.glob(live + '.backup_*')
        self.assertEqual(len(backups), 1, backups)
        self.assertEqual(read(backups[0]), installed)
        # the service starts the new file: it reads that backup
        box.dir = sb.root
        box.editor_dir, box.live = sb.editor_dir, live
        box.settings = sb.root + '/etc/mediamtxmanager/config'
        box.config = sb.root + '/usr/local/etc/mediamtx.yml'
        write(box.config, 'logLevel: info\napi: yes\npaths:\n  all_others:\n')
        _, calls, out = box.start()
        self.assertEqual(calls[0]['host'], '10.8.0.1', out)
        self.assertIn('WEB_IP=10.8.0.1', read(box.settings))


if __name__ == '__main__':
    unittest.main()
