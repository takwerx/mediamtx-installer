"""A new Rocky 9 install has the `hlsviewer` user, as the Ubuntu install does (ops #2849).

The web console plays a stream with the `hlsviewer` sign-in: `GET /api/hlsviewer-credential` gives it to the
page, and the Watch button for a direct URL (not /hls-proxy/) stops with "Viewer credential not loaded" when
there is none. The share link page (/watch/NAME) answers 503 for the same reason. The Ubuntu installer's
template has the user. The Rocky installer keeps upstream's mediamtx.yml and swaps its user list, and the
swap had no `hlsviewer` entry. These tests run the real installers (tests/installer_sandbox.py) and check
the configuration a customer ends up with:

  * a new Rocky install has `- user: hlsviewer`, a random 16 character password (not `changeme`), read only
  * the entry has the same layout the Ubuntu install writes
  * the console's own reader (`get_hlsviewer_credential`) finds the sign-in in that file
  * the password is shown once at the end of the install, the way Ubuntu shows it
  * the other users are as before (named user, localhost, test stream), and upstream's open entry stays gone
  * a configuration that is kept (a re-run to update MediaMTX) is not changed
  * two new installs get two different passwords

Run: python3 -I -m unittest discover -s tests -p 'test_rocky_hlsviewer_ops2849.py' -v
     (the console test needs flask, ruamel.yaml, psutil, requests)
"""
import os
import re
import tempfile
import unittest

import test_download_pins
from installer_sandbox import ROCKY_SCRIPT, ROCKY_STDIN, UBUNTU_SCRIPT, Sandbox, fake_mediamtx

ENTRY = re.compile(r'(?m)^- user: hlsviewer\n  pass: (\S+)\n  ips: \[\]\n  permissions:\n  - action: read\n')

KEPT_CONFIG = """logLevel: info
authInternalUsers:
- user: any
  pass: ''
  ips: ['127.0.0.1', '::1']
  permissions:
  - action: api
- user: "operator"
  pass: "Operator-Pass-1"
  ips: []
  permissions:
  - action: publish
paths:
  all_others:
"""


class RockyHlsViewer(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox(with_firewalld=True)
        self.addCleanup(self.sb.cleanup)
        self.sb.checkout()

    def install(self):
        self.sb.release(fake_mediamtx('9.9.9'), with_config=True)
        r = self.sb.run(ROCKY_SCRIPT, stdin=ROCKY_STDIN)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return self.sb.read(self.sb.config), r.stdout + r.stderr

    def test_a_new_install_has_the_hls_viewer_user_with_a_random_password(self):
        cfg, _ = self.install()
        m = ENTRY.search(cfg)
        self.assertIsNotNone(m, 'no hlsviewer entry (read only, no IP limit) in:\n' + cfg)
        self.assertEqual(cfg.count('- user: hlsviewer'), 1)
        self.assertNotEqual(m.group(1), 'changeme', 'the password is the placeholder')
        self.assertEqual(len(m.group(1)), 16)
        self.assertRegex(m.group(1), r'^[A-Za-z0-9]{16}$')

    def test_it_is_in_the_user_list_and_not_in_another_section(self):
        cfg, _ = self.install()
        users = cfg.split('\nauthInternalUsers:', 1)[1].split('\npaths:', 1)[0]
        self.assertIn('- user: hlsviewer', users)

    def test_the_other_users_are_as_before(self):
        cfg, _ = self.install()
        self.assertIn('- user: "tester"', cfg, 'the named user the install asked for')
        self.assertIn('  - action: playback', cfg)
        self.assertRegex(cfg, r"(?m)^- user: any\n  ips: \[\"127.0.0.1\", \"::1\"\]\n")
        self.assertRegex(cfg, r"(?m)^- user: any\n  pass: ''\n  ips: \[\]\n  permissions:\n  - action: read\n    path: teststream\n")
        self.assertNotRegex(cfg, r"(?m)^- user: any\n  pass:\n  ips: \[\]\n  permissions:\n  - action: publish",
                            "upstream's open entry is gone")

    def test_it_matches_what_the_ubuntu_install_writes(self):
        rocky, _ = self.install()
        sb = Sandbox()
        self.addCleanup(sb.cleanup)
        sb.checkout()
        sb.release(fake_mediamtx('9.9.9'))
        r = sb.run(UBUNTU_SCRIPT, stdin='\n\n')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        ubuntu = sb.read(sb.config)
        a, b = ENTRY.search(ubuntu), ENTRY.search(rocky)
        self.assertIsNotNone(a, 'the Ubuntu install has the entry (the thing Rocky must match)')
        self.assertIsNotNone(b)
        self.assertEqual(a.group(0).replace(a.group(1), 'PW'), b.group(0).replace(b.group(1), 'PW'))

    def test_the_console_finds_the_sign_in_in_that_file(self):
        cfg, _ = self.install()
        pw = ENTRY.search(cfg).group(1)
        with tempfile.TemporaryDirectory() as tmp:
            mod = test_download_pins.load_editor(tmp)
            with open(mod.CONFIG_FILE, 'w') as f:
                f.write(cfg)
            self.assertEqual(mod.get_hlsviewer_credential(), {'username': 'hlsviewer', 'password': pw})

    def test_the_password_is_shown_once_at_the_end(self):
        cfg, out = self.install()
        pw = ENTRY.search(cfg).group(1)
        self.assertEqual(out.count(pw), 1, 'the HLS viewer password is shown once')
        self.assertIn('HLS Viewer Credentials', out)
        self.assertIn('Username: hlsviewer', out)
        self.assertIn('Password: ' + pw, out)

    def test_two_new_installs_get_two_passwords(self):
        a, _ = self.install()
        sb = Sandbox(with_firewalld=True)
        self.addCleanup(sb.cleanup)
        sb.checkout()
        sb.release(fake_mediamtx('9.9.9'), with_config=True)
        r = sb.run(ROCKY_SCRIPT, stdin=ROCKY_STDIN)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        b = sb.read(sb.config)
        self.assertNotEqual(ENTRY.search(a).group(1), ENTRY.search(b).group(1))

    def test_a_kept_configuration_is_not_changed(self):
        self.sb.installed(fake_mediamtx('1.0.0'), KEPT_CONFIG)
        self.sb.release(fake_mediamtx('9.9.9'), with_config=True)
        r = self.sb.run(ROCKY_SCRIPT, stdin=ROCKY_STDIN)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        cfg = self.sb.read(self.sb.config)
        self.assertNotIn('hlsviewer', cfg)
        self.assertIn('Skipped: existing configuration keeps its users and passwords', r.stdout + r.stderr)

    def test_a_stopped_run_leaves_no_config_under_the_real_name(self):
        # The entry is part of the file that is renamed into place at the end (ops #1315).
        self.sb.release(fake_mediamtx('9.9.9'), with_config=True)
        r = self.sb.run(ROCKY_SCRIPT, stdin=ROCKY_STDIN, env={'FAKE_KILL_SED': 'TrustedProxies'})
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(os.path.exists(self.sb.config))


if __name__ == '__main__':
    unittest.main()
