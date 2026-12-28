"""Web editor hardening group (ops #2845): tests for each item. Each fails on the code before the fix.

  1. Cross-site requests: the sign-in cookie is HttpOnly and SameSite=Lax, and Secure only when the page came
     over HTTPS. A request that changes something and comes from another website is refused.
  2. A session follows the account: a deleted account, a changed password or a changed role takes effect on the
     next request, not when the cookie runs out.
  3. Sign-in lock: five wrong tries from one address lock that address. They do not lock the name for everybody.
  5. The MediaMTX upgrade unpacks in a new private folder (mode 700) with a random name, and unpacks only safe
     members.
  6. The main-channel editor update installs only files that match the checksum list the release carries.
  (Item 4, plain HTTP on 0.0.0.0:5000, is a later issue.)

Run: python3 -I -m unittest discover -s tests -p 'test_editor_hardening_ops2845.py' -v
     (needs flask, ruamel.yaml, psutil, requests)
The console file is loaded with its /opt and /usr/local paths moved into a temp sandbox, like the other tests.
"""
import glob
import hashlib
import io
import json
import os
import re
import stat
import tarfile
import tempfile
import unittest
import urllib.error
from unittest import mock
from urllib.parse import unquote

from test_console_password_hashing import load_editor
import test_editor_audit_ops1316 as audit

HERE = os.path.dirname(os.path.abspath(__file__))
PASSWORD = 'Correct-Horse-Battery-2845'
NEW_PASSWORD = 'Another-Long-Passphrase-2845'
EVIL_ORIGIN = 'https://evil.example'
OWNER = '198.51.100.7'


class ConsoleCase(unittest.TestCase):
    """A console in a sandbox with an admin `alice` and a viewer `vera`, and a client that is signed out."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix='mtx_h2845_')
        cls.m = load_editor(cls._tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def setUp(self):
        self.m._login_failures.clear()
        self.write_users([
            {'username': 'alice', 'password': self.m.hash_password(PASSWORD), 'role': 'admin'},
            {'username': 'vera', 'password': self.m.hash_password(PASSWORD), 'role': 'viewer'},
        ])
        self.client = self.m.app.test_client()

    def write_users(self, users):
        self.m.save_users(users)

    def users(self):
        with open(self.m.USERS_FILE) as f:
            return json.load(f)

    def sign_in(self, client=None, name='alice', password=PASSWORD, addr=OWNER, headers=None, **kw):
        return (client or self.client).post('/login', data={'username': name, 'password': password},
                                            environ_overrides={'REMOTE_ADDR': addr}, headers=headers or {}, **kw)

    def get(self, client=None, path='/api/playback-mode'):
        return (client or self.client).get(path, environ_overrides={'REMOTE_ADDR': OWNER})

    def session_cookie(self, resp):
        return [c for c in resp.headers.getlist('Set-Cookie') if c.startswith('session=')][0]

    def change_password(self, headers=None, client=None, **kw):
        return (client or self.client).post('/change_password', data={
            'current_password': PASSWORD, 'new_password': NEW_PASSWORD, 'confirm_password': NEW_PASSWORD},
            headers=headers or {}, environ_overrides={'REMOTE_ADDR': OWNER}, **kw)


# ---------------------------------------------------------------------------------------------
# Item 1: cross-site requests
# ---------------------------------------------------------------------------------------------
class SessionCookieTest(ConsoleCase):
    def test_cookie_is_httponly_and_samesite_lax(self):
        resp = self.sign_in()
        self.assertEqual(resp.status_code, 302)
        cookie = self.session_cookie(resp)
        self.assertIn('HttpOnly', cookie)
        self.assertIn('SameSite=Lax', cookie)

    def test_no_secure_flag_over_plain_http_by_address(self):
        # A box reached as http://<ip>:5000 must still let people sign in: a Secure cookie would never come back.
        self.assertNotIn('Secure', self.session_cookie(self.sign_in()))

    def test_secure_flag_when_the_page_came_over_https(self):
        resp = self.sign_in(base_url='https://stream.example.test')
        self.assertIn('Secure', self.session_cookie(resp))

    def test_secure_flag_behind_the_proxy_on_this_box(self):
        resp = self.sign_in(addr='127.0.0.1', headers={'X-Forwarded-Proto': 'https'})
        self.assertIn('Secure', self.session_cookie(resp))

    def test_a_forwarded_proto_header_from_another_address_is_not_believed(self):
        resp = self.sign_in(addr='203.0.113.9', headers={'X-Forwarded-Proto': 'https'})
        self.assertNotIn('Secure', self.session_cookie(resp))


class CrossSiteRequestTest(ConsoleCase):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.sign_in().status_code, 302)

    def password_unchanged(self):
        stored = next(u for u in self.users() if u['username'] == 'alice')['password']
        return self.m.verify_password(stored, PASSWORD)

    def passes_the_origin_check(self, resp):
        """The wrong current password turns a request that got through into a redirect with that message."""
        return resp.status_code == 302 and 'Current password is incorrect' in unquote(resp.headers['Location'])

    def wrong_password_post(self, headers, client=None, addr=OWNER, **kw):
        return (client or self.client).post('/change_password', data={
            'current_password': 'not-it', 'new_password': NEW_PASSWORD, 'confirm_password': NEW_PASSWORD},
            headers=headers, environ_overrides={'REMOTE_ADDR': addr}, **kw)

    def test_a_post_from_another_origin_is_refused_and_changes_nothing(self):
        resp = self.change_password({'Origin': EVIL_ORIGIN})
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(self.password_unchanged())

    def test_the_browser_saying_cross_site_is_enough_to_refuse(self):
        resp = self.change_password({'Sec-Fetch-Site': 'cross-site'})
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(self.password_unchanged())

    def test_an_api_post_from_another_origin_gets_json_and_changes_nothing(self):
        resp = self.client.post('/api/webeditor/users/delete', json={'username': 'vera'},
                                headers={'Origin': EVIL_ORIGIN})
        self.assertEqual(resp.status_code, 403)
        self.assertFalse(resp.get_json()['success'])
        self.assertEqual(len(self.users()), 2)

    def test_the_referer_is_used_when_there_is_no_origin(self):
        resp = self.change_password({'Referer': EVIL_ORIGIN + '/page'})
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(self.password_unchanged())

    def test_origin_null_is_refused(self):
        self.assertEqual(self.change_password({'Origin': 'null'}).status_code, 403)

    def test_a_sign_in_form_from_another_origin_is_refused(self):
        resp = self.sign_in(client=self.m.app.test_client(), headers={'Origin': EVIL_ORIGIN})
        self.assertEqual(resp.status_code, 403)

    def test_the_console_own_page_is_let_through(self):
        for headers in ({'Origin': 'http://localhost'},                  # the test client's own host
                        {'Origin': 'http://localhost', 'Sec-Fetch-Site': 'same-origin'},
                        {'Referer': 'http://localhost/?tab=account'}):
            with self.subTest(headers=headers):
                self.assertTrue(self.passes_the_origin_check(self.wrong_password_post(headers)))

    def test_a_tool_that_sends_no_origin_is_let_through(self):
        self.assertTrue(self.passes_the_origin_check(self.wrong_password_post({})))

    def test_a_get_is_never_refused_for_its_origin(self):
        resp = self.client.get('/api/playback-mode', headers={'Origin': EVIL_ORIGIN, 'Sec-Fetch-Site': 'cross-site'})
        self.assertEqual(resp.status_code, 200)

    def test_the_host_the_proxy_forwards_counts_only_from_this_box(self):
        headers = {'Origin': 'https://stream.example.test', 'X-Forwarded-Host': 'stream.example.test'}
        self.assertTrue(self.passes_the_origin_check(self.wrong_password_post(headers, addr='127.0.0.1')))
        # the same header from another address is the caller's own claim: it does not make the origin ours
        self.assertEqual(self.wrong_password_post(headers, addr='203.0.113.9').status_code, 403)

    def test_a_default_port_in_the_origin_still_matches(self):
        client = self.m.app.test_client()
        self.assertEqual(self.sign_in(client=client, base_url='https://stream.example.test').status_code, 302)
        resp = self.wrong_password_post({'Origin': 'https://stream.example.test:443'}, client=client,
                                        base_url='https://stream.example.test')
        self.assertTrue(self.passes_the_origin_check(resp))

    def test_a_listed_origin_is_let_through_for_a_proxy_that_rewrites_the_host(self):
        path = self.m._ALLOWED_ORIGINS_FILE
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        with open(path, 'w') as f:
            f.write('# a proxy on another box\nconsole.example.test\n')
        self.assertTrue(self.passes_the_origin_check(self.wrong_password_post({'Origin': 'https://console.example.test'})))
        self.assertEqual(self.wrong_password_post({'Origin': EVIL_ORIGIN}).status_code, 403)


# ---------------------------------------------------------------------------------------------
# Item 2: a session follows the account
# ---------------------------------------------------------------------------------------------
class SessionFollowsAccountTest(ConsoleCase):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.sign_in().status_code, 302)
        self.assertEqual(self.get().status_code, 200)

    def test_a_deleted_account_is_signed_out_at_once(self):
        self.write_users([u for u in self.users() if u['username'] != 'alice'])
        self.assertEqual(self.get().status_code, 401)

    def test_a_changed_password_ends_the_old_sessions(self):
        users = self.users()
        users[0]['password'] = self.m.hash_password(NEW_PASSWORD)
        self.write_users(users)
        self.assertEqual(self.get().status_code, 401)

    def test_a_changed_role_takes_effect_at_once(self):
        self.assertEqual(self.get(path='/api/webeditor/users').status_code, 200)
        users = self.users()
        users[0]['role'] = 'viewer'
        self.write_users(users)
        self.assertEqual(self.get(path='/api/webeditor/users').status_code, 403)
        self.assertEqual(self.get().status_code, 200)        # still signed in, now as a viewer

    def test_a_viewer_made_admin_gets_admin_pages_without_signing_in_again(self):
        viewer = self.m.app.test_client()
        self.assertEqual(self.sign_in(client=viewer, name='vera').status_code, 302)
        self.assertEqual(self.get(viewer, '/api/webeditor/users').status_code, 403)
        users = self.users()
        users[1]['role'] = 'admin'
        self.write_users(users)
        self.assertEqual(self.get(viewer, '/api/webeditor/users').status_code, 200)

    def test_an_untouched_account_stays_signed_in(self):
        users = self.users()
        users[1]['role'] = 'admin'                           # another account changes, this one does not
        self.write_users(users)
        self.assertEqual(self.get().status_code, 200)

    def test_changing_your_own_password_keeps_this_session_and_ends_the_other(self):
        other = self.m.app.test_client()
        self.assertEqual(self.sign_in(client=other).status_code, 302)
        self.assertEqual(self.change_password().status_code, 302)
        self.assertTrue(self.m.verify_password(self.users()[0]['password'], NEW_PASSWORD))
        self.assertEqual(self.get().status_code, 200)        # the session that made the change
        self.assertEqual(self.get(other).status_code, 401)   # the session on another browser

    def test_a_new_password_from_a_reset_signs_in_again(self):
        users = self.users()
        users[0]['password'] = self.m.hash_password(NEW_PASSWORD)    # what the reset-password page stores
        self.write_users(users)
        self.assertEqual(self.get().status_code, 401)
        self.assertEqual(self.sign_in(password=NEW_PASSWORD).status_code, 302)
        self.assertEqual(self.get().status_code, 200)

    def test_an_unreadable_users_file_does_not_sign_everybody_out(self):
        with open(self.m.USERS_FILE, 'w') as f:
            f.write('{ not json')
        self.assertEqual(self.get().status_code, 200)

    def test_a_legacy_plain_text_password_is_converted_and_the_session_survives(self):
        self.write_users([{'username': 'old', 'password': PASSWORD, 'role': 'admin'}])
        client = self.m.app.test_client()
        self.assertEqual(self.sign_in(client=client, name='old').status_code, 302)
        self.assertNotEqual(self.users()[0]['password'], PASSWORD)       # converted at that sign-in
        self.assertEqual(self.get(client).status_code, 200)

    def test_an_infra_tak_session_is_left_alone(self):
        # The LDAP overlay signs a user in with no account in users.json
        client = self.m.app.test_client()
        with client.session_transaction() as s:
            s.update({'logged_in': True, 'username': 'ldap-user', 'role': 'admin', 'ldap_mode': True})
        self.assertEqual(self.get(client).status_code, 200)
        self.assertEqual(self.get(client, '/api/webeditor/users').status_code, 200)

    def test_a_session_with_no_local_marker_is_left_alone_too(self):
        client = self.m.app.test_client()
        with client.session_transaction() as s:
            s.update({'logged_in': True, 'username': 'nobody', 'role': 'admin'})
        self.assertEqual(self.get(client).status_code, 200)


# ---------------------------------------------------------------------------------------------
# Item 3: sign-in lock
# ---------------------------------------------------------------------------------------------
class SignInLockTest(ConsoleCase):
    def fail(self, addr, name='alice', n=1):
        for _ in range(n):
            resp = self.sign_in(client=self.m.app.test_client(), name=name, password='wrong-password-xyz', addr=addr)
            self.assertEqual(resp.status_code, 200)

    def is_locked(self, addr, name='alice'):
        resp = self.sign_in(client=self.m.app.test_client(), name=name, password=PASSWORD, addr=addr)
        return resp.status_code == 429

    def test_five_bad_tries_from_one_address_lock_that_address_but_not_the_owner(self):
        self.fail('203.0.113.50', n=self.m.LOGIN_MAX_FAILURES)
        self.assertTrue(self.is_locked('203.0.113.50'))      # the address that guessed is locked
        self.assertEqual(self.sign_in(addr=OWNER).status_code, 302)   # the owner, on another address, signs in

    def test_guesses_from_many_addresses_are_still_slowed(self):
        # one try from each of many addresses: no address is over its limit, the name is
        ceiling = getattr(self.m, 'LOGIN_NAME_CEILING', 50)
        for i in range(ceiling):
            self.fail('192.0.2.%d' % (i + 1), n=1)
        self.assertTrue(self.is_locked('198.51.100.99'))

    def test_a_few_wrong_tries_from_other_addresses_do_not_lock_anyone(self):
        for i in range(self.m.LOGIN_MAX_FAILURES * 2):
            self.fail('192.0.2.%d' % (i + 1), n=1)
        self.assertEqual(self.sign_in(addr=OWNER).status_code, 302)

    def test_a_good_sign_in_clears_the_count_for_that_name_and_address_only(self):
        self.fail(OWNER, n=self.m.LOGIN_MAX_FAILURES - 1)
        self.assertEqual(self.sign_in().status_code, 302)
        keys = list(self.m._login_failures)
        self.assertNotIn('userip:alice|' + OWNER, keys)
        self.assertIn('ip:' + OWNER, keys)       # the address count stays: no resetting it with an own account

    def test_the_keys_are_per_address_and_name(self):
        with self.m.app.test_request_context('/login', environ_overrides={'REMOTE_ADDR': OWNER}):
            keys = [k for k, _most in self.m._login_keys(' Alice ')]
        self.assertIn('userip:alice|' + OWNER, keys)
        self.assertIn('user:alice', keys)


# ---------------------------------------------------------------------------------------------
# Item 5: the MediaMTX upgrade work folder
# ---------------------------------------------------------------------------------------------
class UpgradeWorkFolderTest(audit.HostCase):
    def run_upgrade(self, members, tag='v1.16.1'):
        """POST the upgrade for a fake release whose tarball holds `members` ((name, bytes) or a TarInfo)."""
        m, h = self.m, self.host
        name = f'mediamtx_{tag}_linux_{m.MEDIAMTX_ARCH}.tar.gz'
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode='w:gz') as tar:
            for member in members:
                if isinstance(member, tarfile.TarInfo):
                    tar.addfile(member)
                else:
                    info = tarfile.TarInfo(member[0])
                    info.size = len(member[1])
                    tar.addfile(info, io.BytesIO(member[1]))
        tar_bytes = buf.getvalue()
        sums = f'{hashlib.sha256(tar_bytes).hexdigest()}  {name}\n'.encode()
        release = {'tag_name': tag, 'assets': [
            {'name': name, 'browser_download_url': 'https://example.invalid/' + name},
            {'name': 'checksums.sha256', 'browser_download_url': 'https://example.invalid/checksums.sha256'}]}

        def urlopen(req, timeout=None, context=None):
            return io.BytesIO(tar_bytes if req.full_url.endswith('.tar.gz') else sums)

        self.work_dirs = []
        real_mkdtemp = tempfile.mkdtemp

        def spy(*a, **kw):
            path = real_mkdtemp(*a, **kw)
            self.work_dirs.append((path, stat.S_IMODE(os.stat(path).st_mode)))
            return path

        self.installed_from = []

        def install(src, *a, **kw):
            self.installed_from.append(os.path.realpath(src))
            return h._install(src)

        with h.patched(), \
                mock.patch.object(m, 'github_latest_release', return_value=(release, {'stale': False, 'checked_at': '', 'notice': ''})), \
                mock.patch('urllib.request.urlopen', side_effect=urlopen), \
                mock.patch.object(tempfile, 'mkdtemp', side_effect=spy), \
                mock.patch.object(m, 'mtx_install_binary', side_effect=install):
            return self.client.post('/api/mediamtx/version/upgrade')

    def own_folders(self):
        return [(p, mode) for p, mode in self.work_dirs if os.path.basename(p).startswith('mediamtx_upgrade_')]

    def test_the_download_goes_in_a_new_private_random_folder_that_is_removed_after(self):
        self.host.set_installed('v1.15.0')
        r = self.run_upgrade([('mediamtx', b'v1.16.1')])
        self.assertEqual(r.status_code, 200, r.get_json())
        folders = self.own_folders()
        self.assertEqual(len(folders), 1, self.work_dirs)
        path, mode = folders[0]
        self.assertEqual(mode, 0o700)
        self.assertFalse(os.path.exists(path), 'the work folder was left behind')
        self.assertTrue(self.installed_from and self.installed_from[0].startswith(os.path.realpath(path) + os.sep))

    def test_the_old_fixed_names_are_never_used(self):
        self.host.set_installed('v1.15.0')
        self.run_upgrade([('mediamtx', b'v1.16.1')])
        self.assertTrue(self.installed_from)
        for src in self.installed_from:
            self.assertNotIn('/mediamtx_upgrade/', src)
            # The old fixed folder was exactly /tmp/mediamtx_upgrade. The new one is
            # /tmp/mediamtx_upgrade_<random> on Linux, so test for the old folder only.
            self.assertFalse(src.startswith('/tmp/mediamtx_upgrade/'), src)

    def test_the_folder_is_removed_after_a_failed_upgrade_too(self):
        self.host.set_installed('v1.15.0')
        r = self.run_upgrade([('not-the-binary', b'x')])           # no mediamtx file in the download
        self.assertEqual(r.status_code, 400)
        folders = self.own_folders()
        self.assertEqual(len(folders), 1, self.work_dirs)
        self.assertFalse(os.path.exists(folders[0][0]))

    def test_a_member_that_climbs_out_or_is_a_link_is_not_unpacked(self):
        self.host.set_installed('v1.15.0')
        outside = 'mtx2845_escape_%d' % os.getpid()
        escape = os.path.join(tempfile.gettempdir(), outside)
        self.addCleanup(lambda: os.path.lexists(escape) and os.remove(escape))
        link = tarfile.TarInfo('link-to-etc')
        link.type = tarfile.SYMTYPE
        link.linkname = '/etc'
        r = self.run_upgrade([('../../' + outside, b'planted'), link, ('mediamtx', b'v1.16.1')])
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertFalse(os.path.lexists(escape), 'a member wrote outside the work folder')


# ---------------------------------------------------------------------------------------------
# Item 6: editor self-update checks the release checksum list
# ---------------------------------------------------------------------------------------------
class SelfUpdateChecksumTest(unittest.TestCase):
    """The same harness as the ops #1316 update tests, but the list the release carries is under control."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix='mtx_h2845_eu_')
        cls.m = load_editor(cls._tmp.name)
        cls.live = os.path.join(os.path.dirname(cls.m.USERS_FILE), 'mediamtx_config_editor.py')
        cls.klv = os.path.join(cls._tmp.name, 'klv-to-cot.py')

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def setUp(self):
        for p in glob.glob(self.live + '*') + [self.klv]:
            if os.path.exists(p):
                os.remove(p)
        with open(self.live, 'w') as f:
            f.write('CURRENT_VERSION = "v2.1.21-dev"\n# the running file\n')
        self.client = audit.admin_client(self.m)
        self.fetched = []

    def live_text(self):
        with open(self.live) as f:
            return f.read()

    def serve(self, tag='v2.1.22', code=audit.GOOD_EDITOR, list_text=None, list_status=None, sidecar=None,
              channel='main'):
        """POST the update. `list_text` is what the release's checksum list says (default: the true sums of
        GOOD_EDITOR and `sidecar`); `list_status` makes that download fail with this HTTP status."""
        sidecar = sidecar if sidecar is not None else b'x' * 600 + b'ST0601'
        if list_text is None:
            list_text = '%s  mediamtx_config_editor.py\n%s  klv-to-cot.py\n' % (
                hashlib.sha256(audit.GOOD_EDITOR.encode()).hexdigest(), hashlib.sha256(sidecar).hexdigest())

        def urlopen(req, timeout=None, context=None):
            url = req.full_url
            self.fetched.append(url)
            if url.endswith('/editor-checksums.sha256'):
                if list_status:
                    raise urllib.error.HTTPError(url, list_status, 'x', {}, None)
                return io.BytesIO(list_text.encode())
            return io.BytesIO(code.encode() if url.endswith('mediamtx_config_editor.py') else sidecar)

        release = ({'tag_name': tag, 'body': '', 'published_at': '', 'html_url': ''},
                   {'stale': False, 'checked_at': '', 'notice': ''})
        with mock.patch.object(self.m, 'github_latest_release', return_value=release), \
                mock.patch.object(self.m, 'get_update_channel', return_value=channel), \
                mock.patch.object(self.m, 'CURRENT_VERSION', 'v2.1.21-dev'), \
                mock.patch.object(self.m, 'schedule_editor_self_restart', return_value=False), \
                mock.patch.object(self.m, 'backup_config_file', return_value=None), \
                mock.patch.object(self.m, 'KLV_SIDECAR', self.klv), \
                mock.patch('urllib.request.urlopen', side_effect=urlopen):
            return self.client.post('/api/update/apply')

    def test_a_download_that_does_not_match_the_list_is_refused_and_nothing_changes(self):
        evil = audit.GOOD_EDITOR + '# a changed line\n'
        r = self.serve(code=evil)          # the list holds the sum of GOOD_EDITOR
        self.assertEqual(r.status_code, 400, r.get_json())
        self.assertIn('does not match', r.get_json()['error'])
        self.assertIn('Nothing was changed', r.get_json()['error'])
        self.assertIn('v2.1.21-dev', self.live_text())
        self.assertFalse(os.path.exists(self.live + '.new'))

    def test_a_release_with_no_list_is_refused_before_anything_is_downloaded(self):
        r = self.serve(list_status=404)
        self.assertEqual(r.status_code, 400, r.get_json())
        self.assertIn('editor-checksums.sha256', r.get_json()['error'])
        self.assertIn('Nothing was changed', r.get_json()['error'])
        self.assertIn('v2.1.21-dev', self.live_text())
        self.assertFalse([u for u in self.fetched if u.endswith('mediamtx_config_editor.py')])

    def test_a_list_that_cannot_be_downloaded_is_refused(self):
        r = self.serve(list_status=503)
        self.assertEqual(r.status_code, 400, r.get_json())
        self.assertIn('Nothing was changed', r.get_json()['error'])
        self.assertIn('v2.1.21-dev', self.live_text())

    def test_a_list_with_no_entry_for_the_editor_is_refused(self):
        r = self.serve(list_text='%s  something-else.py\n' % ('a' * 64))
        self.assertEqual(r.status_code, 400, r.get_json())
        self.assertIn('v2.1.21-dev', self.live_text())

    def test_an_empty_list_is_refused(self):
        r = self.serve(list_text='')
        self.assertEqual(r.status_code, 400, r.get_json())
        self.assertIn('v2.1.21-dev', self.live_text())

    def test_a_matching_download_is_installed_with_its_sidecar(self):
        r = self.serve()
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertIn('CURRENT_VERSION = "v2.1.22"', self.live_text())
        self.assertTrue(os.path.exists(self.klv))
        self.assertIn('https://github.com/takwerx/mediamtx-installer/releases/download/v2.1.22/editor-checksums.sha256',
                      self.fetched)

    def test_a_sidecar_that_does_not_match_is_not_installed(self):
        wrong = '%s  mediamtx_config_editor.py\n%s  klv-to-cot.py\n' % (
            hashlib.sha256(audit.GOOD_EDITOR.encode()).hexdigest(), hashlib.sha256(b'other').hexdigest())
        r = self.serve(list_text=wrong)
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertFalse(os.path.exists(self.klv), 'the sidecar was written although it does not match the list')

    def test_the_dev_channel_has_no_list_and_is_not_checked(self):
        r = self.serve(channel='dev', list_status=404)
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertFalse([u for u in self.fetched if u.endswith('editor-checksums.sha256')])


class ReleaseWorkflowTest(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(HERE, '..', '.github', 'workflows', 'release-checksums.yml'), encoding='utf-8') as f:
            self.text = f.read()
        self.code = '\n'.join(l for l in self.text.splitlines() if not l.lstrip().startswith('#'))

    def test_it_lists_both_files_at_the_tag_and_attaches_the_list(self):
        self.assertIn('published', self.code)
        self.assertIn('sha256sum mediamtx_config_editor.py klv-to-cot.py', self.code)
        self.assertIn('editor-checksums.sha256', self.code)
        self.assertIn('gh release upload', self.code)

    def test_the_token_is_read_only_at_the_top_and_writes_on_the_one_job(self):
        self.assertRegex(self.code, r'(?m)^permissions:\s*\n\s+contents: read')
        self.assertEqual(len(re.findall(r'contents: write', self.code)), 1)
        self.assertNotIn('pull_request', self.code)

    def test_the_tag_reaches_the_shell_only_as_an_environment_variable(self):
        for block in re.findall(r'run: \|\n((?:[ \t]+.*\n)+)', self.code + '\n'):
            self.assertNotIn('${{', block)


if __name__ == '__main__':
    unittest.main()
