"""The Rocky Caddy script puts the web editor behind HTTPS and closes port 5000 (ops #1510).

Before: the Rocky Caddy site block answered /hls, /webrtc, the MediaMTX API (/api/ to port 9997) and
a one-line text at /. It never proxied the web editor, so the editor stayed on http://IP:5000 for
everyone, with port 5000 open in firewalld.

Now: /hls/*, /webrtc/* and /metrics stay, everything else goes to the editor, the MediaMTX API is
no longer on the public name, and once HTTPS answers the editor listens on 127.0.0.1 only and
firewalld drops the plain 5000/tcp port (the Ubuntu script has done this with ufw since ops #1505).

These tests run the Rocky script's own functions (between the "# >>>" and "# <<<" markers) with fake
curl, ss, systemctl and firewall-cmd commands. The fake `systemctl restart` makes the fake editor
listen where the settings file says (WEB_IP), the way the real editor does.

Run: python3 -I -m unittest discover -s tests -v
"""
import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
ROCKY = os.path.join(ROOT, 'rocky-9', 'Rocky_9_Caddy_setup.sh')
ROCKY_INSTALL = os.path.join(ROOT, 'rocky-9', 'Rocky_9_MediaMTX_install.sh')
DOMAIN = 'video.example.com'

TEMPLATE = """# MediaMTX web editor settings.
#WEB_IP=0.0.0.0
#WEB_PORT=5000
#CONFIG_FILE=/usr/local/etc/mediamtx.yml
#BACKUP_DIRECTORY=/usr/local/etc/mediamtx_backups
"""

# The block the v2.1.21 Rocky script wrote.
OLD_BLOCK = """# MediaMTX Configuration
video.example.com {
    # HLS streams
    reverse_proxy /hls/* localhost:8888

    # WebRTC HTTP
    reverse_proxy /webrtc/* localhost:8889

    # API (if enabled)
    reverse_proxy /api/* localhost:9997

    # Metrics (if enabled)
    reverse_proxy /metrics localhost:9998

    # Default page
    respond / "MediaMTX Server - Use appropriate endpoints for streaming" 200
}
"""

OTHER_SITE = """portal.example.com {
    reverse_proxy /api/* localhost:9997
}
"""


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def block(name):
    m = re.search(r'# >>> %s\n(.*?)# <<< %s\n' % (name, name), read(ROCKY), re.S)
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
        self.write_state('listen', '0.0.0.0')          # what the editor listens on right now
        self.write_state('old_editor', '')             # "1": an editor that ignores WEB_IP
        self.write_state('https_before', '302')        # what Caddy answers before the move
        self.write_state('https_after', '302')         # ... after the move
        self.write_state('fw_running', '1')
        self.write_state('runtime', '80/tcp\n443/tcp\n5000/tcp\n8554/tcp\n')
        self.write_state('permanent', '80/tcp\n443/tcp\n5000/tcp\n8554/tcp\n')
        S = self.state
        fake_command(self.bin, 'curl', f'''echo "curl $*" >> {self.calls}
if [ "$(cat {S}/listen)" = "127.0.0.1" ]; then cat {S}/https_after; else cat {S}/https_before; fi''')
        fake_command(self.bin, 'ss', f'''v=$(cat {S}/listen)
[ -z "$v" ] && exit 0
port=$(echo "$*" | sed -n 's/.*:\\([0-9]*\\).*/\\1/p')
echo "LISTEN 0 128 $v:$port 0.0.0.0:*"''')
        fake_command(self.bin, 'systemctl', f'''echo "systemctl $*" >> {self.calls}
if [ "$1" = restart ]; then
  if [ -s {S}/old_editor ]; then echo 0.0.0.0 > {S}/listen
  elif grep -q '^WEB_IP=' {self.settings} 2>/dev/null; then sed -n 's/^WEB_IP=//p' {self.settings} | tail -1 > {S}/listen
  else echo 0.0.0.0 > {S}/listen; fi
fi''')
        fake_command(self.bin, 'firewall-cmd', f'''echo "firewall-cmd $*" >> {self.calls}
file={S}/runtime; q=""; rm=""; add=""
for a in "$@"; do
  case "$a" in
    --permanent) file={S}/permanent ;;
    --state) [ -s {S}/fw_running ] && exit 0; echo "not running" >&2; exit 252 ;;
    --query-port=*) q="${{a#*=}}" ;;
    --remove-port=*) rm="${{a#*=}}" ;;
    --add-port=*) add="${{a#*=}}" ;;
  esac
done
[ -s {S}/fw_running ] || exit 252
if [ -n "$q" ]; then grep -qx "$q" $file; exit $?; fi
if [ -n "$rm" ]; then grep -vx "$rm" $file > $file.new; mv $file.new $file; echo success; exit 0; fi
if [ -n "$add" ]; then echo "$add" >> $file; echo success; exit 0; fi''')
        fake_command(self.bin, 'sleep', 'true')

    def set_file(self, text):
        with open(self.settings, 'w') as f:
            f.write(text)

    def write_state(self, name, text):
        with open(os.path.join(self.state, name), 'w') as f:
            f.write(text)

    def env(self, **extra):
        e = dict(os.environ, PATH=self.bin + os.pathsep + os.environ['PATH'],
                 EDITOR_SETTINGS=self.settings, EDITOR_UNIT_FILE=self.unit,
                 EDITOR_WAIT_SECONDS='3', EDITOR_HTTPS_WAIT_SECONDS='0')
        e.update(extra)
        return e

    def run_function(self, domain=DOMAIN, **extra):
        script = ('set -e\n' + block('editor_local_only') + f'\neditor_local_only {domain}\necho "rc=$?"\n')
        p = subprocess.run(['bash', '-c', script], env=self.env(**extra), capture_output=True, text=True, timeout=60)
        self.out = p.stdout + p.stderr
        return p

    def calls_text(self):
        return read(self.calls)

    def listen(self):
        return read(os.path.join(self.state, 'listen')).strip()

    def settings_text(self):
        return read(self.settings)

    def ports(self, which):
        return read(os.path.join(self.state, which)).split()


class NewHttpsSetup(Box):
    def test_editor_moves_to_localhost_and_port_5000_closes(self):
        """Proof test: red before this change (the function does not exist), green with it."""
        self.assertIsNotNone(block('editor_local_only'), 'the Rocky Caddy script has no editor_local_only function')
        p = self.run_function()
        self.assertIn('rc=0', p.stdout, self.out)
        self.assertEqual(self.listen(), '127.0.0.1')
        self.assertRegex(self.settings_text(), r'(?m)^WEB_IP=127\.0\.0\.1$')
        self.assertNotIn('5000/tcp', self.ports('runtime'), 'firewalld still allows port 5000 now')
        self.assertNotIn('5000/tcp', self.ports('permanent'), 'firewalld still allows port 5000 after a reboot')
        self.assertIn('Port 5000 closed', self.out)
        self.assertIn(f'https://{DOMAIN}', self.out)

    def test_other_ports_stay_open_and_firewalld_is_never_reloaded(self):
        self.run_function()
        for which in ('runtime', 'permanent'):
            self.assertEqual(self.ports(which), ['80/tcp', '443/tcp', '8554/tcp'])
        self.assertNotIn('--reload', self.calls_text(), 'a reload kills local multicast senders')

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

    def test_the_undo_line_names_the_firewalld_commands(self):
        self.run_function()
        self.assertIn('firewall-cmd --zone=public --add-port=5000/tcp', self.out)
        self.assertIn('--permanent', self.out)
        self.assertIn('systemctl restart mediamtx-webeditor', self.out)

    def test_it_waits_for_the_certificate_before_giving_up(self):
        """Caddy may still be getting its certificate: 000 twice, then the editor answers."""
        S = self.state
        self.write_state('tries', '')
        fake_command(self.bin, 'curl', f'''echo x >> {S}/tries
n=$(wc -l < {S}/tries)
if [ "$(cat {S}/listen)" = "127.0.0.1" ]; then echo 302
elif [ "$n" -lt 3 ]; then echo 000; else echo 302; fi''')
        self.run_function(EDITOR_HTTPS_WAIT_SECONDS='30')
        self.assertEqual(self.listen(), '127.0.0.1', self.out)


class LeftAlone(Box):
    def assertUntouched(self, before):
        self.assertEqual(self.settings_text(), before)
        self.assertEqual(self.listen(), self.listen_before)
        self.assertIn('5000/tcp', self.ports('runtime'))
        self.assertIn('5000/tcp', self.ports('permanent'))
        self.assertNotIn('--remove-port', self.calls_text())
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

    def test_no_settings_file_means_an_old_editor_and_nothing_is_written(self):
        os.remove(self.settings)
        p = self.run_function()
        self.assertIn('rc=0', p.stdout)
        self.assertFalse(os.path.exists(self.settings))
        self.assertIn('5000/tcp', self.ports('permanent'))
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


class OtherPort(Box):
    def test_a_web_port_the_admin_set_is_the_one_that_is_checked_and_closed(self):
        self.set_file(TEMPLATE + 'WEB_PORT=5050\n')
        self.write_state('runtime', '80/tcp\n443/tcp\n5000/tcp\n5050/tcp\n')
        self.write_state('permanent', '80/tcp\n443/tcp\n5000/tcp\n5050/tcp\n')
        self.run_function()
        self.assertEqual(self.listen(), '127.0.0.1')
        self.assertEqual(self.ports('permanent'), ['80/tcp', '443/tcp', '5000/tcp'])
        self.assertIn('Port 5050 closed', self.out)

    def test_a_web_port_that_is_not_a_number_means_5000(self):
        self.set_file(TEMPLATE + 'WEB_PORT=abc\n')
        self.run_function()
        self.assertNotIn('5000/tcp', self.ports('permanent'))


class UndoesItself(Box):
    def test_an_editor_that_ignores_the_setting_is_left_open_and_the_line_comes_out(self):
        before = self.settings_text()
        self.write_state('old_editor', '1')
        p = self.run_function()
        self.assertIn('rc=0', p.stdout)
        self.assertEqual(self.settings_text(), before)
        self.assertIn('5000/tcp', self.ports('permanent'))
        self.assertNotIn('--remove-port', self.calls_text())
        self.assertIn('WARNING', self.out)
        self.assertIn("listens on '0.0.0.0'", self.out)

    def test_https_failing_after_the_move_puts_everything_back(self):
        before = self.settings_text()
        self.write_state('https_after', '502')
        p = self.run_function()
        self.assertIn('rc=0', p.stdout)
        self.assertEqual(self.settings_text(), before)
        self.assertEqual(self.listen(), '0.0.0.0')
        self.assertIn('5000/tcp', self.ports('runtime'))
        self.assertIn('5000/tcp', self.ports('permanent'))
        self.assertNotIn('--remove-port', self.calls_text())
        self.assertIn('stopped answering', self.out)

    def test_an_editor_that_is_not_running_after_the_restart_is_undone(self):
        before = self.settings_text()
        fake_command(self.bin, 'systemctl', f'echo "systemctl $*" >> {self.calls}\n: > {self.state}/listen')
        self.run_function()
        self.assertEqual(self.settings_text(), before)
        self.assertIn("listens on 'nothing'", self.out)
        self.assertIn('5000/tcp', self.ports('permanent'))


class Firewall(Box):
    def test_a_port_only_in_the_running_rules_is_closed_there_too(self):
        self.write_state('permanent', '80/tcp\n443/tcp\n')
        self.run_function()
        self.assertNotIn('5000/tcp', self.ports('runtime'))
        self.assertEqual(self.ports('permanent'), ['80/tcp', '443/tcp'])

    def test_a_box_where_5000_was_never_open_says_nothing_about_closing(self):
        self.write_state('runtime', '80/tcp\n443/tcp\n')
        self.write_state('permanent', '80/tcp\n443/tcp\n')
        self.run_function()
        self.assertEqual(self.listen(), '127.0.0.1')
        self.assertNotIn('--remove-port', self.calls_text())
        self.assertNotIn('closed in the firewall', self.out)

    def test_firewalld_that_is_not_running_still_moves_the_editor_and_says_so(self):
        self.write_state('fw_running', '')
        self.run_function()
        self.assertEqual(self.listen(), '127.0.0.1')
        self.assertNotIn('--remove-port', self.calls_text())
        self.assertIn('firewalld is not running', self.out)

    def test_no_firewall_cmd_at_all(self):
        os.remove(os.path.join(self.bin, 'firewall-cmd'))
        script = ('set -e\n' + block('editor_local_only') + f'\neditor_local_only {DOMAIN}\necho "rc=$?"\n')
        env = self.env()
        env['PATH'] = self.bin + os.pathsep + '/usr/bin' + os.pathsep + '/bin'
        p = subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True, timeout=60)
        self.assertIn('rc=0', p.stdout, p.stdout + p.stderr)
        self.assertEqual(self.listen(), '127.0.0.1')


class SiteBlock(unittest.TestCase):
    """The Caddyfile block the script builds, and the old API line it detects."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.unit = os.path.join(self.tmp.name, 'unit')

    def build_block(self, editor=True, settings_text=None):
        if editor:
            with open(self.unit, 'w') as f:
                f.write('x\n')
        settings = os.path.join(self.tmp.name, 'config')
        env = dict(os.environ, EDITOR_UNIT_FILE=self.unit, EDITOR_SETTINGS=settings, DOMAIN=DOMAIN)
        if settings_text is not None:
            with open(settings, 'w') as f:
                f.write(settings_text)
        text = read(ROCKY)
        start = text.index('EDITOR_PORT=$(editor_port)')
        end = text.index('# Does the block we are about to replace')
        script = block('editor_local_only') + text[start:end] + '\nprintf "%s\\n" "$MEDIAMTX_CADDY_BLOCK"\n'
        p = subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def test_streams_stay_and_the_editor_gets_everything_else(self):
        b = self.build_block()
        # The prefix is cut off and the retry for a 404 is tested in test_rocky_caddy_streams_ops1560.py.
        self.assertRegex(b, r'handle_path /hls/\* \{\n        reverse_proxy localhost:8888')
        self.assertRegex(b, r'handle_path /webrtc/\* \{\n        reverse_proxy localhost:8889')
        self.assertIn('handle /metrics {\n        reverse_proxy localhost:9998', b)
        self.assertRegex(b, r'(?m)^    handle \{\n        reverse_proxy localhost:5000\n    \}$')

    def test_the_mediamtx_api_is_not_on_the_public_name(self):
        b = self.build_block()
        self.assertNotIn('9997', b)
        self.assertNotIn('/api/*', b)

    def test_the_editor_route_follows_the_port_the_admin_set(self):
        b = self.build_block(settings_text=TEMPLATE + 'WEB_PORT=5050\n')
        self.assertIn('reverse_proxy localhost:5050', b)
        self.assertNotIn('localhost:5000', b)

    def test_no_editor_keeps_the_default_page_and_adds_no_editor_route(self):
        b = self.build_block(editor=False)
        self.assertIn('respond / "MediaMTX Server - Use appropriate endpoints for streaming" 200', b)
        self.assertNotIn('localhost:5000', b)
        self.assertNotIn('9997', b)

    @unittest.skipUnless(shutil.which('caddy'), 'caddy is not installed here (the box test runs the real one)')
    def test_the_block_is_a_valid_caddyfile(self):
        for editor in (True, False):
            path = os.path.join(self.tmp.name, f'Caddyfile{editor}')
            with open(path, 'w') as f:
                f.write(self.build_block(editor=editor) + '\n')
            p = subprocess.run(['caddy', 'validate', '--config', path, '--adapter', 'caddyfile'],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)

    def detect(self, caddyfile):
        path = os.path.join(self.tmp.name, 'Caddyfile')
        with open(path, 'w') as f:
            f.write(caddyfile)
        script = ('set -e\n' + block('caddy_site_functions') + block('site_had_api_proxy')
                  + f'\nif site_had_api_proxy {path} {DOMAIN}; then echo had; else echo none; fi\n')
        p = subprocess.run(['bash', '-c', script], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip()

    def test_the_old_block_is_recognised(self):
        self.assertEqual(self.detect(OLD_BLOCK), 'had')

    def test_another_sites_api_line_does_not_count(self):
        new = self.build_block()
        self.assertEqual(self.detect(OTHER_SITE + '\n' + new + '\n'), 'none')

    def test_the_old_line_in_our_block_counts_even_beside_another_sites_line(self):
        self.assertEqual(self.detect(OTHER_SITE + '\n' + OLD_BLOCK), 'had')

    def test_no_caddyfile_and_no_block_mean_none(self):
        self.assertEqual(self.detect(OTHER_SITE), 'none')

    def test_the_new_block_replaces_the_old_one_and_leaves_other_sites(self):
        """The 1317 removal reads nested braces: the old block goes, the neighbour stays whole."""
        old_file = os.path.join(self.tmp.name, 'old')
        out_file = os.path.join(self.tmp.name, 'out')
        with open(old_file, 'w') as f:
            f.write(OTHER_SITE + '\n' + self.build_block() + '\n' + 'tak.example.com {\n    respond "tak"\n}\n')
        script = ('set -e\n' + block('caddy_site_functions')
                  + f'\ncaddy_remove_site {old_file} {out_file} {DOMAIN}\n')
        p = subprocess.run(['bash', '-c', script], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        rest = read(out_file)
        self.assertNotIn(DOMAIN, rest)
        self.assertNotIn('handle', rest)
        self.assertIn('portal.example.com {', rest)
        self.assertIn('tak.example.com {\n    respond "tak"\n}', rest)


class ScriptShape(unittest.TestCase):
    def test_the_script_calls_it_after_caddy_starts_and_before_the_summary(self):
        text = read(ROCKY)
        call = text.index('editor_local_only "$DOMAIN"')
        self.assertGreater(call, text.index('systemctl restart caddy'))
        self.assertLess(call, text.index('Installation Complete!'))
        self.assertIn('editor_local_only "$DOMAIN" || true', text, 'a failure must not end the setup under set -e')

    def test_the_script_still_parses(self):
        self.assertEqual(subprocess.run(['bash', '-n', ROCKY]).returncode, 0)

    def test_a_re_run_says_what_changed_and_how_to_go_back(self):
        text = read(ROCKY)
        self.assertIn('is no longer available at https://$DOMAIN/api/', text)
        self.assertIn('cp ${CADDYFILE_BACKUP', text)
        self.assertIn('systemctl reload caddy', text)

    def test_no_line_proxies_port_9997_any_more(self):
        for line in read(ROCKY).splitlines():
            if line.lstrip().startswith('#'):
                continue
            self.assertFalse(re.search(r'reverse_proxy[^\n]*localhost:9997', line), line)

    def test_the_installed_check_finds_mediamtx_by_path_under_sudo(self):
        """Rocky's sudo PATH has no /usr/local/bin, so `command -v mediamtx` alone says "not installed"."""
        text = read(ROCKY)
        i = text.index('# Check if MediaMTX is installed')
        check = text[i:text.index('\nfi\n', i) + 4]
        self.assertIn('/usr/local/bin/mediamtx', check)
        # run just that test with a PATH that lacks /usr/local/bin and a binary only at the fixed path
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        binpath = os.path.join(d, 'mediamtx')
        open(binpath, 'w').close()
        os.chmod(binpath, 0o755)
        yml = os.path.join(d, 'mediamtx.yml')
        open(yml, 'w').close()
        probe = check.replace('/usr/local/bin/mediamtx', binpath).replace('/usr/local/etc/mediamtx.yml', yml)
        p = subprocess.run(['bash', '-c', probe + '\necho found'], env={'PATH': '/usr/bin:/bin'},
                           capture_output=True, text=True)
        self.assertIn('found', p.stdout, p.stdout + p.stderr)
        self.assertNotIn('not installed', p.stdout)

    def test_the_rocky_installer_no_longer_says_a_caddy_proxy_reaches_the_api(self):
        self.assertNotIn('Caddy /api/ proxy', read(ROCKY_INSTALL))


if __name__ == '__main__':
    unittest.main()
