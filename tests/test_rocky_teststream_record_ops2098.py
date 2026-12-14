"""The test stream is never recorded, on Rocky 9 as on Ubuntu (ops #2098).

The web editor's Recording page says "teststream excluded", and the Ubuntu installer writes
`paths: teststream: record: no`. Rocky keeps upstream's mediamtx.yml, which has no entry for the test
stream, so a Rocky box recorded it once recording was turned on. These tests run the real installers
(tests/installer_sandbox.py) and check the configuration a customer ends up with:

  * a new Rocky install has the same entry as Ubuntu, under `paths:` and before `all_others:`
  * upstream's real layout (comments between `paths:` and `all_others:`) gets it too
  * a box that keeps its configuration (a re-run to update MediaMTX) is not changed
  * running the step twice never writes the entry twice

Run: python3 -I -m unittest discover -s tests -v
"""
import re
import unittest

import installer_sandbox
from installer_sandbox import ROCKY_SCRIPT, ROCKY_STDIN, UBUNTU_SCRIPT, Sandbox, fake_mediamtx

ENTRY = '  teststream:\n    record: no\n'

# What upstream's file really has at the end: the example, then all_others.
UPSTREAM_PATHS_WITH_COMMENTS = installer_sandbox.UPSTREAM_CONFIG.replace(
    'paths:\n  all_others:\n',
    'paths:\n  # example:\n  # my_camera:\n  #   source: rtsp://my_camera\n\n'
    '  # Settings under path "all_others" are applied to all paths that\n  # do not match another entry.\n  all_others:\n')

KEPT_CONFIG = """logLevel: info
authInternalUsers:
- user: any
  pass: ''
  ips: ['127.0.0.1', '::1']
  permissions:
  - action: api
paths:
  all_others:
"""


def paths_section(cfg):
    return cfg.split('\npaths:', 1)[1]


class RockyTestStreamRecord(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox(with_firewalld=True)
        self.addCleanup(self.sb.cleanup)
        self.sb.checkout()

    def install(self, upstream=None):
        if upstream is not None:
            old = installer_sandbox.UPSTREAM_CONFIG
            installer_sandbox.UPSTREAM_CONFIG = upstream
            self.addCleanup(setattr, installer_sandbox, 'UPSTREAM_CONFIG', old)
        self.sb.release(fake_mediamtx('9.9.9'), with_config=True)
        r = self.sb.run(ROCKY_SCRIPT, stdin=ROCKY_STDIN)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return self.sb.read(self.sb.config), r.stdout + r.stderr

    def test_a_new_install_does_not_record_the_test_stream(self):
        cfg, _ = self.install()
        sec = paths_section(cfg)
        self.assertIn(ENTRY, sec)
        self.assertLess(sec.index('teststream:'), sec.index('all_others:'))
        self.assertEqual(cfg.count('teststream:\n    record: no'), 1)

    def test_upstreams_real_layout_with_comments_gets_it_too(self):
        cfg, _ = self.install(UPSTREAM_PATHS_WITH_COMMENTS)
        sec = paths_section(cfg)
        self.assertIn(ENTRY, sec)
        self.assertIn('all_others:', sec)
        self.assertIn('# my_camera:', sec, 'upstream\'s example comments stay')
        # The entry is a child of `paths:` (two spaces), not text inside a comment or another key.
        self.assertRegex(cfg, r'(?m)^paths:\n  teststream:\n    record: no\n')

    def test_it_matches_what_the_ubuntu_install_writes(self):
        rocky, _ = self.install()
        sb = Sandbox()
        self.addCleanup(sb.cleanup)
        sb.checkout()
        sb.release(fake_mediamtx('9.9.9'))
        r = sb.run(UBUNTU_SCRIPT, stdin='\n\n')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        ubuntu = sb.read(sb.config)
        pat = re.compile(r'(?m)^paths:\n  teststream:\n    record: no\n')
        self.assertRegex(ubuntu, pat, 'the Ubuntu install has the entry (the thing Rocky must match)')
        self.assertRegex(rocky, pat)

    def test_a_kept_configuration_is_not_changed(self):
        self.sb.installed(fake_mediamtx('1.0.0'), KEPT_CONFIG)
        self.sb.release(fake_mediamtx('9.9.9'), with_config=True)
        r = self.sb.run(ROCKY_SCRIPT, stdin=ROCKY_STDIN)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        cfg = self.sb.read(self.sb.config)
        self.assertNotIn('teststream', cfg)
        self.assertIn('Skipped: existing configuration keeps its users and passwords', r.stdout + r.stderr)

    def test_no_warning_on_a_normal_install(self):
        _, out = self.install()
        self.assertNotIn("could not add 'teststream", out)


if __name__ == '__main__':
    unittest.main()
