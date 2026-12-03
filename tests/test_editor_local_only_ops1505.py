"""A new HTTPS setup moves the web editor to 127.0.0.1 and closes port 5000 (ops #1505).

Before: the editor listened on every address, the installer opened port 5000 to everyone, and the
Caddy script left both as they were, so the editor's login page stayed reachable from the internet
beside the HTTPS one.

These tests run the Caddy script's own `editor_local_only` function (between the "# >>>" and
"# <<<" markers) with fake curl, ss, systemctl and ufw commands. The fake `systemctl restart`
makes the fake editor listen where the settings file says (WEB_IP), the way the real editor does,
so the tests see the real chain: write the line, restart, check the address, check HTTPS, close the port.

Run: python3 -I -m unittest discover -s tests -v
"""
import os
import re
import stat
import subprocess
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
UBUNTU = os.path.join(ROOT, 'ubuntu-22.04', 'Ubuntu_22.04_Install_MediaMTX_Caddy.sh')
ROCKY = os.path.join(ROOT, 'rocky-9', 'Rocky_9_Caddy_setup.sh')
EDITOR_INSTALLER = os.path.join(ROOT, 'config-editor', 'Install_MediaMTX_Config_Editor.sh')
DOMAIN = 'video.example.com'

TEMPLATE = """# MediaMTX web editor settings.
#WEB_IP=0.0.0.0
#WEB_PORT=5000
#CONFIG_FILE=/usr/local/etc/mediamtx.yml
#BACKUP_DIRECTORY=/usr/local/etc/mediamtx_backups
"""

UFW_OPEN = """Status: active

To                         Action      From
--                         ------      ----
22/tcp                     ALLOW       Anywhere
5000/tcp                   ALLOW       Anywhere
443/tcp                    ALLOW       Anywhere
5000/tcp (v6)              ALLOW       Anywhere (v6)
"""


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def block(path=UBUNTU):
    m = re.search(r'# >>> editor_local_only\n(.*?)# <<< editor_local_only\n', read(path), re.S)
    return m.group(1) if m else None


def fake_command(directory, name, body):
    path = os.path.join(directory, name)
    with open(path, 'w') as f:
        f.write('#!/bin/bash\n' + body + '\n')
    os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)


class Box(unittest.TestCase):
    """A folder that stands for the box: settings file, unit file, fake commands and their state."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = self.dir = self.tmp.name
        self.bin = os.path.join(d, 'bin')
        os.mkdir(self.bin)
        self.state = os.path.join(d, 'state')
        os.mkdir(self.state)
        self.settings = os.path.join(d, 'config')
        self.unit = os.path.join(d, 'mediamtx-webeditor.service')
        with open(self.unit, 'w') as f:
            f.write('[Service]\n')
        self.calls = os.path.join(self.state, 'calls')
        open(self.calls, 'w').close()
        self.set_file(TEMPLATE)
        self.write_state('listen', '0.0.0.0')         # what the editor listens on right now
        self.write_state('old_editor', '')            # "1": an editor that ignores WEB_IP
        self.write_state('https_before', '302')       # what Caddy answers before the move
        self.write_state('https_after', '302')        # ... after the move
        self.write_state('ufw', UFW_OPEN)
        S = self.state
        fake_command(self.bin, 'curl', f'''echo "curl $*" >> {self.calls}
if [ "$(cat {S}/listen)" = "127.0.0.1" ]; then cat {S}/https_after; else cat {S}/https_before; fi''')
        fake_command(self.bin, 'ss', f'''v=$(cat {S}/listen)
[ -z "$v" ] && exit 0
echo "LISTEN 0 128 $v:5000 0.0.0.0:*"''')
        fake_command(self.bin, 'systemctl', f'''echo "systemctl $*" >> {self.calls}
if [ "$1" = restart ]; then
  if [ -s {S}/old_editor ]; then echo 0.0.0.0 > {S}/listen
  elif grep -q '^WEB_IP=' {self.settings} 2>/dev/null; then sed -n 's/^WEB_IP=//p' {self.settings} | tail -1 > {S}/listen
  else echo 0.0.0.0 > {S}/listen; fi
fi''')
        fake_command(self.bin, 'ufw', f'''echo "ufw $*" >> {self.calls}
if [ "$1" = status ]; then cat {S}/ufw; fi
if [ "$1" = delete ]; then grep -v '^5000/tcp' {S}/ufw > {S}/ufw.new; mv {S}/ufw.new {S}/ufw; fi''')
        fake_command(self.bin, 'sleep', 'true')

    def set_file(self, text):
        with open(self.settings, 'w') as f:
            f.write(text)

    def write_state(self, name, text):
        with open(os.path.join(self.state, name), 'w') as f:
            f.write(text)

    def run_function(self, domain=DOMAIN, path=UBUNTU):
        script = ('set -e\n' + block(path) + f'\neditor_local_only {domain}\necho "rc=$?"\n')
        env = dict(os.environ, PATH=self.bin + os.pathsep + os.environ['PATH'],
                   EDITOR_SETTINGS=self.settings, EDITOR_UNIT_FILE=self.unit, EDITOR_WAIT_SECONDS='3')
        p = subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True, timeout=60)
        self.out = p.stdout + p.stderr
        return p

    def calls_text(self):
        return read(self.calls)

    def listen(self):
        return read(os.path.join(self.state, 'listen')).strip()

    def settings_text(self):
        return read(self.settings)

    def ufw_text(self):
        return read(os.path.join(self.state, 'ufw'))


class NewHttpsSetup(Box):
    def test_editor_moves_to_localhost_and_port_5000_closes(self):
        """Proof test: red before this change (the function does not exist), green with it."""
        self.assertIsNotNone(block(), 'the Caddy script has no editor_local_only function')
        p = self.run_function()
        self.assertIn('rc=0', p.stdout, self.out)
        self.assertEqual(self.listen(), '127.0.0.1')
        self.assertRegex(self.settings_text(), r'(?m)^WEB_IP=127\.0\.0\.1$')
        self.assertNotIn('5000/tcp', self.ufw_text(), 'ufw still allows port 5000')
        self.assertIn('Port 5000 closed', self.out)
        self.assertIn(f'https://{DOMAIN}', self.out)

    def test_both_ufw_rules_go_with_one_delete(self):
        self.run_function()
        self.assertEqual(self.calls_text().count('ufw delete allow 5000/tcp'), 1)

    def test_the_template_lines_and_other_settings_stay(self):
        self.set_file(TEMPLATE.replace('#CONFIG_FILE=/usr/local/etc/mediamtx.yml',
                                       'CONFIG_FILE=/data/mediamtx.yml'))
        self.run_function()
        text = self.settings_text()
        self.assertIn('CONFIG_FILE=/data/mediamtx.yml', text)
        self.assertIn('#WEB_IP=0.0.0.0', text)
        self.assertIn('#BACKUP_DIRECTORY=', text)

    def test_second_run_changes_nothing_more(self):
        self.run_function()
        first = self.settings_text()
        self.run_function()
        self.assertEqual(self.settings_text(), first)
        self.assertEqual(self.settings_text().count('WEB_IP=127.0.0.1'), 1)
        self.assertIn('left as it is', self.out)

    def test_https_is_checked_before_and_after(self):
        self.run_function()
        self.assertEqual(self.calls_text().count('curl'), 2)
        self.assertIn(f'--resolve {DOMAIN}:443:127.0.0.1', self.calls_text())


class LeftAlone(Box):
    def assertUntouched(self, before):
        self.assertEqual(self.settings_text(), before)
        self.assertEqual(self.listen(), self.listen_before)
        self.assertIn('5000/tcp', self.ufw_text())
        self.assertNotIn('ufw delete', self.calls_text())
        self.assertNotIn('systemctl restart', self.calls_text())

    def setUp(self):
        super().setUp()
        self.listen_before = '0.0.0.0'

    def test_an_address_the_admin_set_is_kept(self):
        before = TEMPLATE + 'WEB_IP=10.8.0.1\n'
        self.set_file(before)
        self.write_state('listen', '10.8.0.1')
        self.listen_before = '10.8.0.1'
        p = self.run_function()
        self.assertIn('rc=0', p.stdout)
        self.assertUntouched(before)
        self.assertIn('WEB_IP=10.8.0.1', self.out)

    def test_an_address_in_quotes_with_spaces_counts_as_set(self):
        before = TEMPLATE + '  WEB_IP = "10.8.0.1"\n'
        self.set_file(before)
        self.run_function()
        self.assertUntouched(before)

    def test_a_commented_address_is_not_a_setting(self):
        self.run_function()
        self.assertEqual(self.listen(), '127.0.0.1')

    def test_a_port_other_than_5000_is_skipped(self):
        before = TEMPLATE + 'WEB_PORT=5050\n'
        self.set_file(before)
        self.run_function()
        self.assertUntouched(before)
        self.assertIn('5050', self.out)

    def test_port_5000_written_out_is_fine(self):
        self.set_file(TEMPLATE + 'WEB_PORT=5000\n')
        self.run_function()
        self.assertEqual(self.listen(), '127.0.0.1')

    def test_no_settings_file_means_an_old_editor_and_nothing_is_written(self):
        os.remove(self.settings)
        p = self.run_function()
        self.assertIn('rc=0', p.stdout)
        self.assertFalse(os.path.exists(self.settings))
        self.assertIn('5000/tcp', self.ufw_text())
        self.assertNotIn('systemctl restart', self.calls_text())
        self.assertIn('Update the web editor', self.out)

    def test_no_editor_unit_means_no_editor_here(self):
        os.remove(self.unit)
        before = self.settings_text()
        p = self.run_function()
        self.assertIn('rc=0', p.stdout)
        self.assertUntouched(before)

    def test_https_not_answering_yet_changes_nothing(self):
        before = self.settings_text()
        self.write_state('https_before', '000')
        self.run_function()
        self.assertUntouched(before)
        self.assertIn('run this script again', self.out)

    def test_a_502_from_caddy_changes_nothing(self):
        before = self.settings_text()
        self.write_state('https_before', '502')
        self.run_function()
        self.assertUntouched(before)


class UndoesItself(Box):
    def test_an_editor_that_ignores_the_setting_is_left_open_and_the_line_comes_out(self):
        before = self.settings_text()
        self.write_state('old_editor', '1')
        p = self.run_function()
        self.assertIn('rc=0', p.stdout)
        self.assertEqual(self.settings_text(), before)
        self.assertIn('5000/tcp', self.ufw_text())
        self.assertNotIn('ufw delete', self.calls_text())
        self.assertIn('WARNING', self.out)
        self.assertIn("listens on '0.0.0.0'", self.out)

    def test_https_failing_after_the_move_puts_everything_back(self):
        before = self.settings_text()
        self.write_state('https_after', '502')
        p = self.run_function()
        self.assertIn('rc=0', p.stdout)
        self.assertEqual(self.settings_text(), before)
        self.assertEqual(self.listen(), '0.0.0.0')
        self.assertIn('5000/tcp', self.ufw_text())
        self.assertNotIn('ufw delete', self.calls_text())
        self.assertIn('stopped answering', self.out)

    def test_an_editor_that_is_not_running_after_the_restart_is_undone(self):
        before = self.settings_text()
        fake_command(self.bin, 'systemctl', f'echo "systemctl $*" >> {self.calls}\n: > {self.state}/listen')
        self.run_function()
        self.assertEqual(self.settings_text(), before)
        self.assertIn("listens on 'nothing'", self.out)
        self.assertIn('5000/tcp', self.ufw_text())


class Firewall(Box):
    def test_a_rule_that_names_a_source_address_is_kept(self):
        self.write_state('ufw', 'Status: active\n\nTo   Action   From\n--   ------   ----\n'
                                '5000/tcp                   ALLOW       10.8.0.5\n')
        self.run_function()
        self.assertEqual(self.listen(), '127.0.0.1')
        self.assertIn('10.8.0.5', self.ufw_text())
        self.assertNotIn('ufw delete', self.calls_text())

    def test_ufw_that_is_not_active_still_moves_the_editor_and_says_so(self):
        self.write_state('ufw', 'Status: inactive\n')
        self.run_function()
        self.assertEqual(self.listen(), '127.0.0.1')
        self.assertNotIn('ufw delete', self.calls_text())
        self.assertIn('No active ufw', self.out)

    def test_no_ufw_command_at_all(self):
        os.remove(os.path.join(self.bin, 'ufw'))
        # keep the real ufw (if any) out of reach: a PATH of only the fake folder and the system tools
        script = ('set -e\n' + block() + f'\neditor_local_only {DOMAIN}\necho "rc=$?"\n')
        env = dict(os.environ, PATH=self.bin + os.pathsep + '/usr/bin' + os.pathsep + '/bin',
                   EDITOR_SETTINGS=self.settings, EDITOR_UNIT_FILE=self.unit, EDITOR_WAIT_SECONDS='3')
        p = subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True, timeout=60)
        self.assertIn('rc=0', p.stdout, p.stdout + p.stderr)
        self.assertEqual(self.listen(), '127.0.0.1')


class ScriptsUseIt(unittest.TestCase):
    def test_the_ubuntu_caddy_script_calls_it_after_the_certificate_step(self):
        text = read(UBUNTU)
        call = text.index('editor_local_only "$DOMAIN"')
        self.assertGreater(call, text.index('Step 6: Configuring Certificate Paths'))
        self.assertLess(call, text.index('Installation Complete!'))
        self.assertIn('editor_local_only "$DOMAIN" || true', text, 'a failure must not end the setup under set -e')

    def test_the_script_still_parses(self):
        self.assertEqual(subprocess.run(['bash', '-n', UBUNTU]).returncode, 0)

    def test_the_rocky_script_moves_the_editor_only_together_with_its_proxy(self):
        """Rocky got the move in ops #1510, in the same change that proxies the editor (tests/test_rocky_caddy_editor_ops1510.py).
        Binding the editor to 127.0.0.1 without that proxy would lock the admin out."""
        text = read(ROCKY)
        self.assertIn('editor_local_only', text)
        self.assertIn('reverse_proxy localhost:$EDITOR_PORT', text)

    def test_the_editor_installer_says_once_how_to_limit_port_5000(self):
        text = read(EDITOR_INSTALLER)
        self.assertIn('Port 5000 is open to everyone', text)
        self.assertIn('/etc/mediamtxmanager/config', text)
        # only on a first install: a re-run leaves the firewall to the admin
        i = text.index('Port 5000 is open to everyone')
        self.assertIn('if [ "$RERUN" != "1" ]', text[max(0, i - 200):i])

    def test_the_editor_installer_still_opens_5000_on_a_first_install(self):
        """No silent change for installs without Caddy: the rule it has always added stays."""
        text = read(EDITOR_INSTALLER)
        self.assertIn('ufw allow 5000/tcp', text)
        self.assertIn('--add-port=5000/tcp', text)


if __name__ == '__main__':
    unittest.main()
