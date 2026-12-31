"""Rocky 9: a configuration that is kept gets the proxy settings a new install has (ops #2873).

A new Rocky install writes 127.0.0.1 and ::1 into MediaMTX's six trusted-proxy lists (hls, webrtc, api,
metrics, pprof, playback). A re-run of the installer that keeps the old mediamtx.yml did not, and the
Caddy setup script did not look at the lists at all. These tests check:

  the functions (the block between "# >>> mtx_trusted_proxies" and "# <<< mtx_trusted_proxies")
  * a file with no such keys gets them at the end, and what was there is byte for byte the same
  * empty lists, lists with only one of the two addresses, lists with the operator's own entries and
    lists written as "- item" lines get what is missing, in the style the list already has
  * a list in a form the functions do not change stays as it is and is reported
  * a file that already has the addresses is not written at all
  * the write is a copy and a rename: a run that is stopped, or a tool that fails, leaves the old file
  * the file mode is kept, and no ".new" file stays behind

  the install script (the real script, in tests/installer_sandbox.py)
  * a kept old configuration gets the lists, the rest of the file is the same, the backup has the old file
  * a kept configuration that is already right is byte for byte the same after the run
  * when MediaMTX does not start with the changed file, the old file is put back
  * a list in a form that is not changed gives a warning and the install goes on
  * a new install still gets the lists, and stops when upstream's file has no such line

  the Caddy setup script
  * it holds the same block as the install script
  * its guard adds the lists and restarts MediaMTX before anything else is changed
  * the guard stops (and puts the file back) when MediaMTX does not run with the lists, and when a list
    is in a form it does not change
  * the script calls the guard before it installs Caddy or writes the Caddyfile, and stops when it fails

Run: python3 -I -m unittest discover -s tests -p 'test_rocky_kept_config_proxies_ops2873.py' -v
"""
import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

import installer_sandbox
from installer_sandbox import ROCKY_SCRIPT, ROCKY_STDIN, Sandbox, fake_mediamtx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROCKY_INSTALL = os.path.join(ROOT, 'rocky-9', 'Rocky_9_MediaMTX_install.sh')
ROCKY_CADDY = os.path.join(ROOT, 'rocky-9', 'Rocky_9_Caddy_setup.sh')

KEYS = ['%sTrustedProxies' % n for n in ('hls', 'webrtc', 'api', 'metrics', 'pprof', 'playback')]
BOTH = '["127.0.0.1", "::1"]'

# What the Rocky installer of v2.1.7 and older left: upstream's layout with empty lists.
OLD_CONFIG = """logLevel: info
api: yes
apiAddress: 127.0.0.1:9997
apiTrustedProxies: []
metrics: no
metricsTrustedProxies: []
pprof: no
pprofTrustedProxies: []
playback: no
playbackTrustedProxies: []
authInternalUsers:
- user: any
  pass:
  ips: ['127.0.0.1', '::1']
  permissions:
  - action: publish
  - action: read
  - action: api
- user: "operator"
  pass: "Operator-Pass-1"
  ips: []
  permissions:
  - action: publish
hls: yes
hlsAddress: :8888
hlsTrustedProxies: []
webrtc: yes
webrtcAddress: :8889
webrtcTrustedProxies: []
moq: no
paths:
  all_others:
"""

# A file from a MediaMTX that had no such keys.
NO_KEYS_CONFIG = """logLevel: info
authInternalUsers:
- user: any
  pass: ''
  ips: ['127.0.0.1', '::1']
  permissions:
  - action: publish
  - action: read
moq: no
paths:
  cam1:
    source: publisher
"""

# Each list in another form. The expected result is MIXED_AFTER.
MIXED_BEFORE = """logLevel: info
hlsTrustedProxies: ['10.0.0.5']  # my proxy
webrtcTrustedProxies:
  # office proxy
  - "10.0.0.6"   # hq
  - "127.0.0.1"
apiTrustedProxies: [127.0.0.1]
metricsTrustedProxies: [127.0.0.0/8, '::1/128']
pprofTrustedProxies:
playbackTrustedProxies:
- 10.0.0.7
pathDefaults:
  hlsTrustedProxies: []
paths:
  all_others:
"""
MIXED_AFTER = """logLevel: info
hlsTrustedProxies: ['10.0.0.5', '127.0.0.1', '::1']  # my proxy
webrtcTrustedProxies:
  # office proxy
  - "10.0.0.6"   # hq
  - "127.0.0.1"
  - "::1"
apiTrustedProxies: [127.0.0.1, "::1"]
metricsTrustedProxies: [127.0.0.0/8, '::1/128']
pprofTrustedProxies: ["127.0.0.1", "::1"]
playbackTrustedProxies:
- 10.0.0.7
- '127.0.0.1'
- '::1'
pathDefaults:
  hlsTrustedProxies: []
paths:
  all_others:
"""

# A list in brackets over several lines: not changed, reported.
SEVERAL_LINES = """playbackTrustedProxies: [
  10.0.0.7
]
"""


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def block(path, name):
    m = re.search(r'# >>> %s\n(.*?)# <<< %s\n' % (name, name), read(path), re.S)
    assert m, 'no "# >>> %s" block in %s' % (name, os.path.basename(path))
    return m.group(1)


def proxy_lists(text):
    """{key: [entries]} for the top-level lists that are written on one line."""
    found = {}
    for key in KEYS:
        m = re.search(r'(?m)^%s: \[(.*?)\]' % key, text)
        if m:
            found[key] = [e.strip().strip('"\'') for e in m.group(1).split(',') if e.strip()]
    return found


def other_lines(text):
    """The file without the lines this change may write."""
    return [l for l in text.splitlines() if not re.match(r'(hls|webrtc|api|metrics|pprof|playback)TrustedProxies:', l)]


class Functions(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.cfg = os.path.join(self.dir, 'mediamtx.yml')

    def call(self, text, what='mtx_ensure_trusted_proxies "$CFG"', fakes=None):
        with open(self.cfg, 'w', encoding='utf-8') as f:
            f.write(text)
        env = dict(os.environ, CFG=self.cfg)
        if fakes:
            fakebin = os.path.join(self.dir, 'fakebin')
            os.makedirs(fakebin, exist_ok=True)
            for name, body in fakes.items():
                p = os.path.join(fakebin, name)
                with open(p, 'w') as f:
                    f.write('#!/bin/bash\n%s\n' % body)
                os.chmod(p, 0o755)
            env['PATH'] = fakebin + os.pathsep + env['PATH']
        script = block(ROCKY_INSTALL, 'mtx_trusted_proxies') + '\n' + what + '\necho "rc=$?"\n'
        p = subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True, timeout=60)
        return p, read(self.cfg)

    def scan(self, mode, text):
        p, _ = self.call(text, 'mtx_trusted_proxies_scan %s "$CFG"' % mode)
        return [l for l in p.stdout.splitlines() if not l.startswith('rc=')]

    def test_a_file_with_no_keys_gets_them_at_the_end(self):
        p, after = self.call(NO_KEYS_CONFIG)
        self.assertIn('rc=0', p.stdout, p.stdout + p.stderr)
        self.assertTrue(after.startswith(NO_KEYS_CONFIG), 'what was in the file is not the same:\n' + after)
        added = after[len(NO_KEYS_CONFIG):]
        self.assertEqual([l for l in added.splitlines() if l and not l.startswith('#')],
                         ['%s: %s' % (k, BOTH) for k in KEYS])
        self.assertIn('# Added by the MediaMTX installer', added)
        self.assertEqual(self.scan('missing', after), [])

    def test_empty_lists_get_the_two_addresses_and_no_other_line_changes(self):
        p, after = self.call(OLD_CONFIG)
        self.assertIn('rc=0', p.stdout, p.stdout + p.stderr)
        before_lines, after_lines = OLD_CONFIG.splitlines(), after.splitlines()
        self.assertEqual(len(before_lines), len(after_lines))
        changed = [(a, b) for a, b in zip(before_lines, after_lines) if a != b]
        self.assertEqual(sorted(b for _, b in changed), sorted('%s: %s' % (k, BOTH) for k in KEYS))
        self.assertEqual(sorted(a for a, _ in changed), sorted('%s: []' % k for k in KEYS))
        self.assertTrue(after.endswith('\n'))

    def test_each_form_of_list_gets_what_is_missing_in_its_own_style(self):
        self.assertEqual(self.scan('missing', MIXED_BEFORE),
                         ['hlsTrustedProxies', 'webrtcTrustedProxies', 'apiTrustedProxies',
                          'pprofTrustedProxies', 'playbackTrustedProxies'])
        p, after = self.call(MIXED_BEFORE)
        self.assertIn('rc=0', p.stdout, p.stdout + p.stderr)
        self.assertEqual(after, MIXED_AFTER)
        self.assertEqual(self.scan('missing', after), [])
        self.assertEqual(self.scan('unreadable', after), [])

    def test_the_result_is_yaml_and_every_list_has_both_addresses(self):
        try:
            from ruamel.yaml import YAML
        except ImportError:
            self.skipTest('needs ruamel.yaml')
        for name, text in (('old', OLD_CONFIG), ('no keys', NO_KEYS_CONFIG), ('mixed', MIXED_BEFORE)):
            _, after = self.call(text)
            data = YAML(typ='safe').load(after)
            for key in KEYS:
                entries = [str(e) for e in data[key]]
                self.assertTrue({'127.0.0.1', '127.0.0.0/8'} & set(entries), '%s: %s %s' % (name, key, entries))
                self.assertTrue({'::1', '::1/128'} & set(entries), '%s: %s %s' % (name, key, entries))
        self.assertEqual([str(e) for e in YAML(typ='safe').load(self.call(MIXED_BEFORE)[1])['hlsTrustedProxies']],
                         ['10.0.0.5', '127.0.0.1', '::1'], "the operator's own entry stays, and stays first")

    def test_a_list_over_several_lines_is_not_changed_and_is_reported(self):
        text = OLD_CONFIG.replace('playbackTrustedProxies: []\n', SEVERAL_LINES)
        self.assertEqual(self.scan('unreadable', text), ['playbackTrustedProxies'])
        p, after = self.call(text)
        self.assertIn('rc=0', p.stdout, 'the other five lists are changed')
        self.assertIn(SEVERAL_LINES, after)
        self.assertEqual(self.scan('missing', after), ['playbackTrustedProxies'])
        # nothing more to do on a second run: the file is not written again
        p, again = self.call(after)
        self.assertIn('rc=1', p.stdout)
        self.assertEqual(again, after)

    def test_other_forms_that_are_not_changed(self):
        for line in ('hlsTrustedProxies: 127.0.0.1\n',                       # a plain value
                     '"hlsTrustedProxies": []\n',                            # a quoted key
                     'hlsTrustedProxies: []\nhlsTrustedProxies: []\n',       # there twice
                     'hlsTrustedProxies: [] oops\n',                         # text after the list
                     'hlsTrustedProxies:\n  list:\n  - 10.0.0.1\n'):          # not a list
            text = OLD_CONFIG.replace('hlsTrustedProxies: []\n', line)
            self.assertEqual(self.scan('unreadable', text), ['hlsTrustedProxies'], line)
            _, after = self.call(text)
            self.assertIn(line, after, 'changed: %r' % line)
            self.assertEqual(self.scan('missing', after), ['hlsTrustedProxies'], line)

    def test_a_file_that_is_right_is_not_written(self):
        _, right = self.call(OLD_CONFIG)
        with open(self.cfg, 'w', encoding='utf-8') as f:
            f.write(right)
        inode = os.stat(self.cfg).st_ino
        script = block(ROCKY_INSTALL, 'mtx_trusted_proxies') + '\nmtx_ensure_trusted_proxies "$CFG"\necho "rc=$?"\n'
        p = subprocess.run(['bash', '-c', script], env=dict(os.environ, CFG=self.cfg), capture_output=True, text=True)
        self.assertIn('rc=1', p.stdout, p.stdout + p.stderr)
        self.assertEqual(read(self.cfg), right)
        self.assertEqual(os.stat(self.cfg).st_ino, inode, 'the file was replaced')
        self.assertEqual(os.listdir(self.dir), ['mediamtx.yml'])

    def test_what_a_new_install_writes_counts_as_right(self):
        for both in ('["127.0.0.1", "::1"]', "['127.0.0.1', '::1']", '[ "::1","127.0.0.1" ]  # ours',
                     '["127.0.0.1/32", "::1/128", "10.0.0.1"]'):
            text = ''.join('%s: %s\n' % (k, both) for k in KEYS)
            self.assertEqual(self.scan('missing', text), [], both)

    def test_the_mode_is_kept_and_no_new_file_stays(self):
        with open(self.cfg, 'w') as f:
            f.write(OLD_CONFIG)
        os.chmod(self.cfg, 0o600)
        script = block(ROCKY_INSTALL, 'mtx_trusted_proxies') + '\nmtx_ensure_trusted_proxies "$CFG"\necho "rc=$?"\n'
        p = subprocess.run(['bash', '-c', script], env=dict(os.environ, CFG=self.cfg), capture_output=True, text=True)
        self.assertIn('rc=0', p.stdout, p.stdout + p.stderr)
        self.assertEqual(stat.S_IMODE(os.stat(self.cfg).st_mode), 0o600)
        self.assertEqual(os.listdir(self.dir), ['mediamtx.yml'])

    def test_a_run_that_is_stopped_before_the_rename_leaves_the_old_file(self):
        p, after = self.call(OLD_CONFIG, fakes={'mv': 'kill -9 $PPID'})
        self.assertNotIn('rc=', p.stdout, 'the script was not stopped')
        self.assertEqual(after, OLD_CONFIG)

    def test_a_tool_that_fails_leaves_the_old_file(self):
        for name, body in (('cp', 'exit 1'), ('mv', 'exit 1'),
                           ('awk', 'if [[ "$*" == *mode=fix* ]]; then echo "logLevel: half"; exit 2; fi; exec /usr/bin/awk "$@"')):
            p, after = self.call(OLD_CONFIG, fakes={name: body})
            self.assertIn('rc=1', p.stdout, name + ': ' + p.stdout + p.stderr)
            self.assertEqual(after, OLD_CONFIG, name)
            self.assertFalse(os.path.exists(self.cfg + '.new'), name)
            shutil.rmtree(os.path.join(self.dir, 'fakebin'))


class InstallScript(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox(with_firewalld=True)
        self.addCleanup(self.sb.cleanup)
        self.sb.checkout()

    def rerun(self, config, new_binary=None):
        self.sb.installed(fake_mediamtx('1.0.0'), config)
        self.sb.release(new_binary or fake_mediamtx('9.9.9'), with_config=True)
        r = self.sb.run(ROCKY_SCRIPT, stdin=ROCKY_STDIN)
        return r, self.sb.read(self.sb.config)

    def test_a_kept_old_configuration_gets_the_lists(self):
        r, cfg = self.rerun(OLD_CONFIG)
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, out)
        self.assertIn('Skipped: existing configuration keeps its users and passwords', out)
        self.assertEqual(proxy_lists(cfg), {k: ['127.0.0.1', '::1'] for k in KEYS})
        self.assertEqual(other_lines(cfg), other_lines(OLD_CONFIG), 'another line of the kept file changed')
        self.assertEqual(len(cfg.splitlines()), len(OLD_CONFIG.splitlines()))
        self.assertIn('Added 127.0.0.1 and ::1 to the trusted proxy settings', out)
        self.assertNotIn('could not add 127.0.0.1', out)
        # the backup is the file as it was, and MediaMTX was restarted after the change
        folder = os.path.join(self.sb.etc_dir, 'mediamtx_backups')
        backups = os.listdir(folder)
        self.assertEqual(len(backups), 1)
        self.assertEqual(self.sb.read(os.path.join(folder, backups[0])), OLD_CONFIG)
        self.assertIn('systemctl restart mediamtx', self.sb.calls())
        self.assertFalse(os.path.exists(self.sb.config + '.new'))

    def test_a_kept_configuration_with_no_keys_gets_them_at_the_end(self):
        r, cfg = self.rerun(NO_KEYS_CONFIG)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(cfg.startswith(NO_KEYS_CONFIG))
        self.assertEqual(proxy_lists(cfg), {k: ['127.0.0.1', '::1'] for k in KEYS})

    def test_a_kept_configuration_that_is_right_is_byte_for_byte_the_same(self):
        _, right = self.rerun(OLD_CONFIG)
        sb = Sandbox(with_firewalld=True)
        self.addCleanup(sb.cleanup)
        sb.checkout()
        sb.installed(fake_mediamtx('1.0.0'), right)
        sb.release(fake_mediamtx('9.9.9'), with_config=True)
        r = sb.run(ROCKY_SCRIPT, stdin=ROCKY_STDIN)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sb.read(sb.config), right)
        self.assertNotIn('trusted proxy settings', r.stdout + r.stderr)

    def test_the_old_file_is_put_back_when_mediamtx_does_not_start_with_the_change(self):
        r, cfg = self.rerun(NO_KEYS_CONFIG, fake_mediamtx('9.9.9', rejects=('playbackTrustedProxies',)))
        out = r.stdout + r.stderr
        self.assertNotEqual(r.returncode, 0, out)
        self.assertEqual(cfg, NO_KEYS_CONFIG, 'the configuration is not as it was')
        self.assertIn('Your previous MediaMTX is back and running', out)

    def test_a_list_that_is_not_changed_gives_a_warning_and_the_install_goes_on(self):
        text = OLD_CONFIG.replace('playbackTrustedProxies: []\n', SEVERAL_LINES)
        r, cfg = self.rerun(text)
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, out)
        self.assertIn(SEVERAL_LINES, cfg)
        self.assertRegex(out, r'WARNING: this installer could not add 127\.0\.0\.1 and ::1[^\n]*\n[^\n]*: playbackTrustedProxies')
        self.assertEqual(proxy_lists(cfg), {k: ['127.0.0.1', '::1'] for k in KEYS if k != 'playbackTrustedProxies'})

    def test_a_new_install_still_gets_the_lists(self):
        self.sb.release(fake_mediamtx('9.9.9'), with_config=True)
        r = self.sb.run(ROCKY_SCRIPT, stdin=ROCKY_STDIN)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        cfg = self.sb.read(self.sb.config)
        lists = proxy_lists(cfg)
        for key in ('hlsTrustedProxies', 'webrtcTrustedProxies'):
            self.assertEqual(lists.get(key), ['127.0.0.1', '::1'], cfg)
        for key in KEYS:
            if re.search(r'(?m)^%s:' % key, installer_sandbox.UPSTREAM_CONFIG):
                self.assertEqual(lists.get(key), ['127.0.0.1', '::1'], key)
            else:
                self.assertNotIn(key, cfg, 'a key upstream does not have was added to a new file')

    def test_a_new_install_stops_when_the_lists_cannot_be_written(self):
        # upstream's file changes and the line the installer rewrites is no longer there
        changed = installer_sandbox.UPSTREAM_CONFIG.replace('hlsTrustedProxies: []', 'hlsProxies: []')
        self.assertNotEqual(changed, installer_sandbox.UPSTREAM_CONFIG)
        with mock.patch.object(installer_sandbox, 'UPSTREAM_CONFIG', changed):
            self.sb.release(fake_mediamtx('9.9.9'), with_config=True)
        r = self.sb.run(ROCKY_SCRIPT, stdin=ROCKY_STDIN)
        out = r.stdout + r.stderr
        self.assertNotEqual(r.returncode, 0, out)
        self.assertIn('ERROR: could not write the trusted proxy settings into the new configuration: hlsTrustedProxies', out)
        self.assertFalse(os.path.exists(self.sb.config), 'a configuration without the lists was installed')
        self.assertFalse(os.path.exists(self.sb.config + '.new'))


class CaddyScript(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox(with_firewalld=True)
        self.addCleanup(self.sb.cleanup)

    def guard(self, config, binary=None, running=True):
        self.sb.installed(binary or fake_mediamtx('9.9.9'), config)
        if running:
            self.sb.write(os.path.join(self.sb.state, 'left_mediamtx'), '999999\n')
        script = (block(ROCKY_CADDY, 'mtx_trusted_proxies') + '\n' + block(ROCKY_CADDY, 'mtx_proxy_guard')
                  + '\nmtx_proxy_guard "$CFG"\necho "rc=$?"\n')
        env = dict(os.environ, PATH=self.sb.fakebin + os.pathsep + os.environ['PATH'], FAKE_STATE=self.sb.state,
                   FAKE_ROOT=self.sb.root, CFG=self.sb.config, MTX_HEALTH_STEP='0')
        p = subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True, timeout=120)
        return p.stdout + p.stderr, self.sb.read(self.sb.config)

    def restarts(self):
        return self.sb.calls().count('systemctl restart mediamtx')

    def backups(self):
        folder = os.path.join(self.sb.etc_dir, 'mediamtx_backups')
        return [self.sb.read(os.path.join(folder, n)) for n in sorted(os.listdir(folder))] if os.path.isdir(folder) else []

    def test_both_rocky_scripts_hold_the_same_block(self):
        self.assertEqual(block(ROCKY_CADDY, 'mtx_trusted_proxies'), block(ROCKY_INSTALL, 'mtx_trusted_proxies'))

    def test_the_guard_adds_the_lists_and_restarts_mediamtx(self):
        out, cfg = self.guard(OLD_CONFIG)
        self.assertIn('rc=0', out, out)
        self.assertEqual(proxy_lists(cfg), {k: ['127.0.0.1', '::1'] for k in KEYS})
        self.assertEqual(other_lines(cfg), other_lines(OLD_CONFIG))
        self.assertEqual(self.restarts(), 1)
        self.assertEqual(self.backups(), [OLD_CONFIG])
        self.assertIn('MediaMTX runs with the new settings', out)
        self.assertIn('now needs one', out, 'the operator is told that viewers with no sign-in are affected')

    def test_the_guard_changes_nothing_when_the_lists_are_right(self):
        _, right = self.guard(OLD_CONFIG)
        sb = self.sb
        self.sb = Sandbox(with_firewalld=True)
        self.addCleanup(sb.cleanup)
        out, cfg = self.guard(right)
        self.assertEqual(out.strip(), 'rc=0')
        self.assertEqual(cfg, right)
        self.assertEqual(self.restarts(), 0)
        self.assertEqual(self.backups(), [])

    def test_the_guard_puts_the_file_back_when_mediamtx_does_not_run_with_the_lists(self):
        out, cfg = self.guard(NO_KEYS_CONFIG, fake_mediamtx('1.0.0', rejects=('playbackTrustedProxies',)))
        self.assertIn('rc=1', out, out)
        self.assertEqual(cfg, NO_KEYS_CONFIG)
        self.assertEqual(self.restarts(), 2, 'one restart with the change, one with the old file')
        self.assertIn('Update MediaMTX first', out)
        self.assertFalse(os.path.exists(self.sb.config + '.new'))
        # MediaMTX runs again with the old file
        self.assertEqual(self.sb.read(os.path.join(self.sb.state, 'left_mediamtx')).strip(), '999999')

    def test_the_guard_stops_and_changes_nothing_for_a_list_it_does_not_change(self):
        text = OLD_CONFIG.replace('hlsTrustedProxies: []\n', 'hlsTrustedProxies: [\n  10.0.0.7\n]\n')
        out, cfg = self.guard(text)
        self.assertIn('rc=1', out, out)
        self.assertEqual(cfg, text)
        self.assertEqual(self.restarts(), 0)
        self.assertEqual(self.backups(), [])
        self.assertIn('hlsTrustedProxies', out)
        self.assertIn('Nothing was changed', out)

    def test_the_guard_does_not_start_a_mediamtx_that_is_stopped(self):
        out, cfg = self.guard(OLD_CONFIG, running=False)
        self.assertIn('rc=0', out, out)
        self.assertEqual(proxy_lists(cfg), {k: ['127.0.0.1', '::1'] for k in KEYS})
        self.assertEqual([c for c in self.sb.calls() if c.startswith('systemctl') and 'is-active' not in c], [])
        self.assertIn('MediaMTX is not running now', out)

    def test_the_script_calls_the_guard_before_it_changes_anything(self):
        text = read(ROCKY_CADDY)
        body = text[text.index('# <<< mtx_proxy_guard'):]
        call = body.index('if ! mtx_proxy_guard /usr/local/etc/mediamtx.yml; then')
        self.assertRegex(body[call:], r'\A[^\n]*\n(    echo [^\n]*\n)+    exit 1\nfi\n', 'the script goes on when the guard fails')
        for later in ('# Check if MediaMTX is installed', ):
            self.assertLess(body.index(later), call, 'the guard runs before the "is MediaMTX here" check')
        for later in ('read -p "Enter your domain name', 'dnf install -y caddy', 'firewall-cmd --zone=public',
                      'caddy_configure_site /etc/caddy/Caddyfile', 'systemctl restart caddy'):
            self.assertLess(call, body.index(later), later)


if __name__ == '__main__':
    unittest.main()
