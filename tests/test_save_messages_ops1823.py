"""Every save in the console says "saved" or says why it did not (ops #1823).

Before: turning on Auto-Record only changed the page; the setting saved when the Save button
below was pressed, and nothing said so. Many other saves showed nothing when the sign-in had
ended, when the server crashed (an HTML error page the page's .json() could not read), or when
MediaMTX did not restart. Forms said "saved" for a file MediaMTX had not loaded yet.

Now one message box (mtxToast / mtxSend / mtxSave) serves every save, and every /api/ route
answers JSON. These tests check:
  1. the answers (signed out, viewer, bad body, empty config),
  2. each changed save writes mediamtx.yml and reads back, with the message the user sees,
  3. the message box itself, run in node on the page's own code,
  4. that no converted control still has its own silent fetch.

Run: python3 -I -m unittest discover -s tests -v   (needs flask, ruamel.yaml, psutil; node for the page tests)
"""
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_download_pins import EditorTestCase  # noqa: E402

CONFIG = """logLevel: info
readTimeout: 10s
writeTimeout: 10s
rtspAddress: :8554
hls: yes
hlsVariant: mpegts
authInternalUsers:
- user: any
  pass: ''
  ips: ['127.0.0.1']
  permissions:
  - action: publish
pathDefaults:
  overridePublisher: yes
paths:
  all_others:
"""


def flash(resp):
    """(message, message_type) a form redirect carries."""
    q = urllib.parse.parse_qs(urllib.parse.urlparse(resp.headers['Location']).query)
    return q.get('message', [''])[0], q.get('message_type', [''])[0]


class ConsoleCase(EditorTestCase):
    def setUp(self):
        super().setUp()
        self.mod.CONFIG_FILE = os.path.join(self._tmp.name, 'mediamtx.yml')
        self.write_config(CONFIG)
        self.restarts = []

        def fake_restart(*a, **k):
            self.restarts.append(1)
        self.mod.mtx_restart_checked = fake_restart
        self.mod.time.sleep = lambda *a, **k: None

    def write_config(self, text):
        with open(self.mod.CONFIG_FILE, 'w') as f:
            f.write(text)

    def config(self):
        with open(self.mod.CONFIG_FILE) as f:
            return f.read()

    def client_as(self, role):
        c = self.mod.app.test_client()
        with c.session_transaction() as s:
            s['logged_in'] = True
            s['role'] = role
            s['username'] = 'someone'
        return c

    def fail_restart(self, text='unit is masked'):
        def boom(*a, **k):
            raise RuntimeError('Failed to restart MediaMTX: ' + text)
        self.mod.mtx_restart_checked = boom


# --- 1. the answers --------------------------------------------------------------------------

# Every /api/ route that saves something and is safe to call in a test (no network, no root).
SAVE_ROUTES = [
    '/api/recordings/settings',
    '/api/recordings/delete/x.mp4',
    '/api/protocols/toggle',
    '/api/public-access/toggle',
    '/api/teststream-viewer/toggle',
    '/api/mediamtx/users/add',
    '/api/mediamtx/users/update',
    '/api/mediamtx/users/revoke',
    '/api/webeditor/users/add',
    '/api/webeditor/users/delete',
    '/api/webeditor/users/update',
    '/api/webeditor/registration/toggle',
    '/api/webeditor/registrations/approve',
    '/api/webeditor/registrations/deny',
    '/api/webeditor/email/config',
    '/api/share-mode',
    '/api/theme/logo/remove',
    '/api/test/delete/x.mp4',
    '/api/test/remote/profiles/save',
    '/api/test/remote/profiles/delete',
    '/api/external-sources/add',
    '/api/external-sources/edit',
    '/api/external-sources/delete',
    '/api/external-sources/toggle',
    '/api/external-sources/switch-mode',
    '/api/stream-keys/create',
    '/api/stream-keys/rotate',
    '/api/stream-keys/revoke',
]


class ApiAnswersAreAlwaysJson(ConsoleCase):
    def test_signed_out_gets_json_401_not_the_login_page(self):
        anon = self.mod.app.test_client()
        for url in SAVE_ROUTES:
            with self.subTest(url=url):
                r = anon.post(url, json={})
                self.assertEqual(r.status_code, 401, url)
                self.assertTrue(r.is_json, url)
                self.assertFalse(r.get_json()['success'])
                self.assertIn('sign-in ended', r.get_json()['error'])

    def test_pages_still_redirect_to_the_login_page(self):
        r = self.mod.app.test_client().get('/')
        self.assertEqual(r.status_code, 302)
        self.assertIn('/login', r.headers['Location'])

    def test_a_viewer_on_an_admin_route_gets_a_plain_json_403(self):
        viewer = self.client_as('viewer')
        r = viewer.post('/api/mediamtx/users/add', json={'username': 'a'})
        self.assertEqual(r.status_code, 403)
        self.assertTrue(r.is_json)
        self.assertIn('Only an admin', r.get_json()['error'])

    def test_a_body_that_is_not_json_never_gives_an_html_page(self):
        for url in SAVE_ROUTES:
            for body in ({'data': 'not json', 'content_type': 'text/plain'}, {'json': {}}, {'json': {'username': None, 'email': None, 'name': None}}):
                with self.subTest(url=url, body=list(body)):
                    r = self.client.post(url, **body)
                    self.assertTrue(r.is_json, '%s answered %s with a non-JSON page: %r' % (url, r.status_code, r.data[:80]))
                    self.assertLess(r.status_code, 600)

    def test_an_unexpected_crash_in_an_api_route_gives_words_not_a_python_error(self):
        def crash(*a, **k):
            raise ZeroDivisionError('secret internal detail')
        self.mod.load_users = crash
        r = self.client.post('/api/webeditor/users/add', json={'username': 'u', 'password': 'a-good-one-123', 'email': 'a@b.c'})
        self.assertEqual(r.status_code, 500)
        body = r.get_json()
        self.assertFalse(body['success'])
        self.assertIn('internal error', body['error'])
        self.assertNotIn('secret internal detail', body['error'])
        self.assertIn('Live Logs', body['error'])

    def test_http_errors_on_api_routes_keep_their_status_but_answer_json(self):
        for url, code in (('/api/no-such-route', 404), ('/api/recordings/delete/x.mp4', 405)):
            r = self.client.get(url)
            self.assertEqual(r.status_code, code)
            self.assertTrue(r.is_json, url)
            self.assertFalse(r.get_json()['success'])
            self.assertIn('HTTP %d' % code, r.get_json()['error'])
        # a page that does not exist is still Flask's own page
        r = self.client.get('/no-such-page')
        self.assertEqual(r.status_code, 404)
        self.assertFalse(r.is_json)

    def test_a_too_large_upload_or_a_refused_request_says_so_in_words(self):
        from werkzeug.exceptions import RequestEntityTooLarge, UnsupportedMediaType
        with self.mod.app.test_request_context('/api/theme/logo', method='POST'):
            resp, code = self.mod._api_internal_error(RequestEntityTooLarge())
            self.assertEqual(code, 413)
            self.assertIn('too large', resp.get_json()['error'])
            resp, code = self.mod._api_internal_error(UnsupportedMediaType())
            self.assertEqual(code, 415)
            self.assertIn('HTTP 415', resp.get_json()['error'])
        with self.mod.app.test_request_context('/some/page', method='POST'):
            err = RequestEntityTooLarge()
            self.assertIs(self.mod._api_internal_error(err), err, 'a page keeps its own error page')

    def test_a_signed_out_page_navigation_still_goes_to_the_login_page(self):
        anon = self.mod.app.test_client()
        for url in ('/api/recordings/download/x.mp4', '/api/recordings/play/x.mp4'):
            r = anon.get(url, headers={'Accept': 'text/html,application/xhtml+xml'})
            self.assertEqual(r.status_code, 302, url)
            self.assertIn('/login', r.headers['Location'])
            # the page's own fetch() asks for anything and gets the JSON words
            r = anon.get(url, headers={'Accept': '*/*'})
            self.assertEqual(r.status_code, 401, url)
            self.assertTrue(r.is_json)

    def test_an_empty_or_unreadable_config_gives_a_plain_sentence(self):
        self.mod.load_config = lambda *a, **k: None
        r = self.client.post('/api/mediamtx/users/add', json={'username': 'bob', 'password': 'pw12345', 'permissions': ['read']})
        self.assertEqual(r.status_code, 500)
        self.assertIn('nothing was saved', r.get_json()['error'])
        self.assertIn('Advanced YAML', r.get_json()['error'])
        r = self.client.post('/api/mediamtx/users/update', json={'username': 'bob', 'password': 'pw12345', 'permissions': ['read']})
        self.assertEqual(r.status_code, 500)
        r = self.client.post('/api/mediamtx/users/revoke', json={'username': 'bob'})
        self.assertEqual(r.status_code, 500)
        self.assertTrue(r.is_json)


# --- 2. each save writes the file and says so ---------------------------------------------------

class RecordingSettings(ConsoleCase):
    def test_save_on_writes_yml_restarts_and_reads_back(self):
        r = self.client.post('/api/recordings/settings', json={'enabled': True, 'retention': '168h'})
        body = r.get_json()
        self.assertTrue(body['success'])
        self.assertTrue(body['enabled'])
        self.assertEqual(body['retention'], '168h')
        self.assertTrue(body['restarted'])
        self.assertNotIn('warning', body)
        self.assertIn('  record: yes\n', self.config())
        self.assertEqual(len(self.restarts), 1)
        self.assertEqual(self.client.get('/api/recordings/settings').get_json()['enabled'], True)

    def test_save_off_reads_back_off(self):
        self.client.post('/api/recordings/settings', json={'enabled': True, 'retention': '24h'})
        body = self.client.post('/api/recordings/settings', json={'enabled': False, 'retention': '0'}).get_json()
        self.assertFalse(body['enabled'])
        self.assertEqual(body['retention'], '0s')
        self.assertIn('  record: no\n', self.config())

    def test_missing_pathdefaults_block_is_created(self):
        self.write_config('logLevel: info\npaths:\n  all_others:\n')
        body = self.client.post('/api/recordings/settings', json={'enabled': True, 'retention': '72h'}).get_json()
        self.assertTrue(body['success'])
        self.assertTrue(body['enabled'])
        self.assertIn('record: yes', self.config())

    def test_a_failed_restart_is_saved_but_with_a_warning_not_an_error(self):
        self.fail_restart()
        r = self.client.post('/api/recordings/settings', json={'enabled': True, 'retention': '168h'})
        body = r.get_json()
        self.assertEqual(r.status_code, 200)
        self.assertTrue(body['success'], 'the file was written, so it is saved')
        self.assertFalse(body['restarted'])
        self.assertIn('did not restart', body['warning'])
        self.assertIn('Service Control', body['warning'])
        self.assertIn('  record: yes\n', self.config())

    def test_a_config_that_would_not_parse_is_left_alone_and_says_so(self):
        before = self.config()
        with mock.patch.object(self.mod, '_set_path_defaults_keys', lambda *a, **k: None):
            r = self.client.post('/api/recordings/settings', json={'enabled': True, 'retention': '168h'})
        self.assertEqual(r.status_code, 500)
        self.assertIn('left unchanged', r.get_json()['error'])
        self.assertEqual(self.config(), before)

    def test_no_body_or_a_body_without_the_setting_saves_nothing_and_says_so(self):
        before = self.config()
        for kw in ({'data': 'x', 'content_type': 'text/plain'}, {'json': {}}, {'json': {'retention': '24h'}}):
            with self.subTest(body=list(kw)):
                r = self.client.post('/api/recordings/settings', **kw)
                self.assertEqual(r.status_code, 400)
                self.assertIn('Nothing was saved', r.get_json()['error'])
                self.assertEqual(self.config(), before, 'a malformed request must not switch recording off')
        self.assertEqual(self.restarts, [])

    def test_an_unreadable_config_tells_the_page_instead_of_showing_off(self):
        self.mod.CONFIG_FILE = os.path.join(self._tmp.name, 'missing', 'mediamtx.yml')
        body = self.client.get('/api/recordings/settings').get_json()
        self.assertIn('Could not read', body['error'])


class MediaMTXUsers(ConsoleCase):
    def add(self, **over):
        data = {'groupName': 'Team', 'username': 'bob', 'password': 'pw12345', 'permissions': ['read']}
        data.update(over)
        return self.client.post('/api/mediamtx/users/add', json=data)

    def test_add_saves_and_restarts(self):
        body = self.add().get_json()
        self.assertEqual(body, {'success': True})
        self.assertIn('user: bob', self.config())
        self.assertEqual(len(self.restarts), 1)

    def test_add_with_a_failed_restart_warns_instead_of_a_quiet_success(self):
        self.fail_restart()
        body = self.add().get_json()
        self.assertTrue(body['success'])
        self.assertIn('did not restart', body['warning'])
        self.assertIn('user: bob', self.config())

    def test_null_values_are_a_400_with_words_not_a_crash(self):
        r = self.add(username=None, groupName=None, password=None)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.get_json()['error'], 'Username required')

    def test_revoke_with_a_failed_restart_warns(self):
        self.add()
        self.fail_restart()
        listed = [u for u in self.mod.load_config()['authInternalUsers'] if u.get('user') == 'bob'][0]
        body = self.client.post('/api/mediamtx/users/revoke', json={
            'username': 'bob', 'ips': list(listed.get('ips') or []), 'pass': str(listed.get('pass') or ''),
            'permissions': [{'action': 'read'}]}).get_json()
        self.assertTrue(body['success'], body)
        self.assertIn('did not restart', body['warning'])
        self.assertNotIn('user: bob', self.config())


class WebUsers(ConsoleCase):
    def test_add_with_null_email_is_a_400_not_a_crash(self):
        r = self.client.post('/api/webeditor/users/add', json={'username': 'u', 'password': 'a-good-one-123', 'email': None})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.get_json()['error'], 'Email required')

    def test_a_role_that_is_not_allowed_says_which_roles_are(self):
        # ops #1823 box run: "Invalid role" told the person nothing, and an edit with no role at all said it too
        bodies = [
            ('/api/webeditor/users/add', {'username': 'u', 'password': 'a-good-one-123', 'email': 'a@b.c', 'role': 'god'}),
            ('/api/webeditor/users/update', {'username': 'admin', 'email': 'a@b.c', 'role': 'god'}),
            ('/api/webeditor/users/update', {}),
            ('/api/webeditor/registrations/approve', {'username': 'x', 'role': 'god'}),
        ]
        for url, body in bodies:
            with self.subTest(url=url, body=body):
                r = self.client.post(url, json=body)
                self.assertEqual(r.status_code, 400)
                err = r.get_json()['error']
                self.assertIn('admin or viewer', err)
                self.assertIn('Nothing was changed', err)

    def test_delete_of_a_user_that_is_not_there_says_so(self):
        r = self.client.post('/api/webeditor/users/delete', json={'username': 'nobody'})
        self.assertEqual(r.status_code, 404)
        self.assertIn('was not found', r.get_json()['error'])

    def test_add_then_delete_round_trip(self):
        r = self.client.post('/api/webeditor/users/add', json={'username': 'carol', 'password': 'a-good-one-123', 'email': 'c@example.test', 'role': 'viewer'})
        self.assertTrue(r.get_json()['success'])
        self.assertIn('carol', [u['username'] for u in self.mod.load_users()])
        r = self.client.post('/api/webeditor/users/delete', json={'username': 'carol'})
        self.assertTrue(r.get_json()['success'])
        self.assertNotIn('carol', [u['username'] for u in self.mod.load_users()])

    def test_registration_toggle_writes_and_removes_the_flag(self):
        flag = '/opt/mediamtx-webeditor/registration_enabled'
        flag = flag if flag.startswith(self._tmp.name) else os.path.join(self._tmp.name, 'opt', 'mediamtx-webeditor', 'registration_enabled')
        self.assertTrue(self.client.post('/api/webeditor/registration/toggle', json={'enabled': True}).get_json()['success'])
        self.assertTrue(self.client.get('/api/webeditor/registration/status').get_json()['enabled'])
        self.assertTrue(self.client.post('/api/webeditor/registration/toggle', json={'enabled': False}).get_json()['success'])
        self.assertFalse(self.client.get('/api/webeditor/registration/status').get_json()['enabled'])

    def _pending(self):
        self.mod.save_pending_registrations([{
            'full_name': 'Pat Doe', 'email': 'pat@example.test', 'agency': 'Fire', 'username': 'pat',
            'password': 'a-good-one-123', 'reason': 'x', 'requested_at': '2026-12-01'}])

    def test_approve_says_when_the_email_did_not_go_out(self):
        self._pending()
        self.mod.send_email = lambda *a, **k: (False, 'Email not configured')
        body = self.client.post('/api/webeditor/registrations/approve', json={'username': 'pat', 'role': 'viewer'}).get_json()
        self.assertTrue(body['success'])
        self.assertIn('approval email was not sent', body['warning'])
        self.assertIn('Tell the person yourself', body['warning'])
        self.assertIn('pat', [u['username'] for u in self.mod.load_users()])

    def test_approve_with_a_working_email_has_no_warning(self):
        self._pending()
        self.mod.send_email = lambda *a, **k: (True, '')
        body = self.client.post('/api/webeditor/registrations/approve', json={'username': 'pat', 'role': 'viewer'}).get_json()
        self.assertEqual(body, {'success': True})

    def test_deny_says_when_the_email_did_not_go_out(self):
        self._pending()
        self.mod.send_email = lambda *a, **k: (False, 'SMTP login refused')
        body = self.client.post('/api/webeditor/registrations/deny', json={'username': 'pat'}).get_json()
        self.assertTrue(body['success'])
        self.assertIn('denial email was not sent (SMTP login refused)', body['warning'])
        self.assertEqual(self.mod.load_pending_registrations(), [])


class EmailSettings(ConsoleCase):
    """A value check gets a test for each setting it can reject: empty, missing and set."""

    def save(self, **fields):
        return self.client.post('/api/webeditor/email/config', json=fields)

    def test_smtp_with_no_host_is_refused_with_what_to_do(self):
        for host in ('', None, '   '):
            with self.subTest(host=host):
                r = self.save(method='smtp', smtp_host=host, smtp_port='587')
                self.assertEqual(r.status_code, 400)
                self.assertIn('enter the SMTP server name', r.get_json()['error'])
        r = self.save(method='smtp', smtp_port='587')  # key missing
        self.assertEqual(r.status_code, 400)

    def test_smtp_port_empty_missing_set_and_bad(self):
        ok = self.save(method='smtp', smtp_host='mail.example.test', smtp_port='')
        self.assertTrue(ok.get_json()['success'], 'an empty port means the default 587')
        ok = self.save(method='smtp', smtp_host='mail.example.test')
        self.assertTrue(ok.get_json()['success'], 'a missing port means the default 587')
        ok = self.save(method='smtp', smtp_host='mail.example.test', smtp_port='465')
        self.assertTrue(ok.get_json()['success'])
        self.assertEqual(self.client.get('/api/webeditor/email/config').get_json()['config']['smtp_port'], '465')
        for bad in ('abc', '0', '70000', '-1', '58 7'):
            with self.subTest(port=bad):
                r = self.save(method='smtp', smtp_host='mail.example.test', smtp_port=bad)
                self.assertEqual(r.status_code, 400)
                self.assertIn('port must be a number', r.get_json()['error'])

    def test_a_body_without_a_method_saves_nothing(self):
        self.save(method='gmail', gmail_address='a@gmail.test', gmail_app_password='x')
        for kw in ({'data': 'x', 'content_type': 'text/plain'}, {'json': {}}):
            r = self.client.post('/api/webeditor/email/config', **kw)
            self.assertEqual(r.status_code, 400)
            self.assertIn('Nothing was saved', r.get_json()['error'])
        self.assertEqual(self.client.get('/api/webeditor/email/config').get_json()['config']['method'], 'gmail',
                         'a malformed request must not switch email off')

    def test_a_blank_port_is_saved_as_587_not_as_nothing(self):
        for port in ('', None, '  '):
            self.save(method='smtp', smtp_host='mail.example.test', smtp_port=port)
            self.assertEqual(self.client.get('/api/webeditor/email/config').get_json()['config']['smtp_port'], '587', repr(port))

    def test_gmail_and_disabled_need_no_smtp_fields(self):
        self.assertTrue(self.save(method='gmail', gmail_address='a@gmail.test', gmail_app_password='x').get_json()['success'])
        self.assertTrue(self.save(method='disabled').get_json()['success'])
        self.assertEqual(self.client.get('/api/webeditor/email/config').get_json()['config']['method'], 'disabled')


class FormSavesTellTheTruth(ConsoleCase):
    def test_basic_settings_says_it_applies_after_a_restart(self):
        r = self.client.post('/save_basic', data={'logLevel': 'debug', 'readTimeout': '20s', 'writeTimeout': '30s'})
        msg, kind = flash(r)
        self.assertEqual(kind, 'success')
        self.assertIn('Restart in Service Control', msg)
        self.assertIn('logLevel: debug', self.config())
        self.assertEqual(self.restarts, [], 'this form never restarted MediaMTX; the message must not claim it did')

    def test_basic_settings_bad_value_names_the_value_and_the_fix(self):
        msg, kind = flash(self.client.post('/save_basic', data={'logLevel': 'loud', 'readTimeout': '20s', 'writeTimeout': '30s'}))
        self.assertEqual(kind, 'danger')
        self.assertIn('Basic settings were not saved', msg)
        self.assertIn('Invalid value for Log Level. Fix that value and press Save again.', msg)

    def test_yaml_save_says_it_is_not_applied_until_restart(self):
        msg, kind = flash(self.client.post('/save_yaml', data={'yaml_content': CONFIG + 'readBufferCount: 1024\n'}))
        self.assertEqual(kind, 'success')
        self.assertIn('YAML saved to mediamtx.yml', msg)
        self.assertIn('press Restart in Service Control', msg)
        self.assertIn('readBufferCount: 1024', self.config())

    def test_yaml_with_a_syntax_error_says_nothing_was_saved(self):
        before = self.config()
        msg, kind = flash(self.client.post('/save_yaml', data={'yaml_content': 'a: [unclosed\nb: 1\n'}))
        self.assertEqual(kind, 'danger')
        self.assertIn('Invalid YAML syntax', msg)
        self.assertIn('Nothing was saved', msg)
        self.assertEqual(self.config(), before)

    def test_yaml_that_is_valid_but_cannot_be_written_is_not_called_a_syntax_error(self):
        real_open = open

        def deny(path, mode='r', *a, **k):
            if path == self.mod.CONFIG_FILE and 'w' in mode:
                raise PermissionError(13, 'Permission denied')
            return real_open(path, mode, *a, **k)
        with mock.patch('builtins.open', deny):
            msg, kind = flash(self.client.post('/save_yaml', data={'yaml_content': CONFIG}))
        self.assertEqual(kind, 'danger')
        self.assertNotIn('Invalid YAML syntax', msg)
        self.assertIn('valid but was not saved', msg)
        self.assertIn('the console may not write there', msg)
        self.assertNotIn('Permission denied', msg, 'the raw Python text stays in the log')

    def test_yaml_with_no_settings_is_refused_and_the_file_is_kept(self):
        """Empty text, only comments, or a bare word is valid YAML but would wipe every setting."""
        before = self.config()
        for text in ('', '   \n\n', '# only a comment\n', 'hello\n', '- a\n- b\n'):
            with self.subTest(text=text):
                msg, kind = flash(self.client.post('/save_yaml', data={'yaml_content': text}))
                self.assertEqual(kind, 'danger')
                self.assertIn('Nothing was saved', msg)
                self.assertIn('mediamtx.yml is unchanged', msg)
                self.assertEqual(self.config(), before)

    def test_yaml_with_no_text_sent_is_a_message_not_a_crash(self):
        msg, kind = flash(self.client.post('/save_yaml', data={}))
        self.assertEqual(kind, 'danger')
        self.assertIn('Nothing was saved', msg)

    def test_a_failure_gives_plain_words_and_the_raw_text_goes_to_the_log(self):
        boom = RuntimeError('disk said: a&b #1 100% done\nline two /secret/path')
        for route, form, patch_name in (
                ('/save_basic', {'logLevel': 'info', 'readTimeout': '10s', 'writeTimeout': '10s'}, 'set_config_line'),
                ('/save_hls', {'hlsVariant': 'mpegts'}, 'set_config_line'),
        ):
            with self.subTest(route=route):
                with mock.patch.object(self.mod, patch_name, side_effect=boom):
                    msg, kind = flash(self.client.post(route, data=form))
                self.assertEqual(kind, 'danger')
                self.assertIn('an unexpected problem. Try again.', msg)
                self.assertNotIn('secret', msg)
                self.assertNotIn('Traceback', msg)
                self.assertIn('Live Logs', msg)

    def test_service_restart_failure_says_what_to_do_not_a_python_error(self):
        self.mod.mtx_systemctl = lambda action: subprocess.CompletedProcess(['x'], 1, b'', b'Unit mediamtx.service is masked.')
        msg, kind = flash(self.client.post('/service/restart'))
        self.assertEqual(kind, 'danger')
        self.assertIn('Could not restart MediaMTX: the MediaMTX service is masked.', msg)
        self.assertIn('Live Logs', msg)
        self.assertNotIn('CalledProcessError', msg)
        self.assertNotIn('non-zero exit status', msg)

    def test_service_start_stop_restart_success(self):
        seen = []
        self.mod.mtx_systemctl = lambda action: (seen.append(action), subprocess.CompletedProcess(['x'], 0, b'', b''))[1]
        for action, word in (('start', 'started'), ('stop', 'stopped'), ('restart', 'restarted')):
            msg, kind = flash(self.client.post('/service/' + action))
            self.assertEqual((kind, msg), ('success', 'Service %s successfully' % word))
        self.assertEqual(seen, ['start', 'stop', 'restart'])

    def test_failed_restore_stays_on_the_service_tab(self):
        os.makedirs(self.mod.BACKUP_DIR, exist_ok=True)
        with open(os.path.join(self.mod.BACKUP_DIR, 'b1'), 'w') as f:
            f.write(CONFIG)
        with mock.patch.object(self.mod.subprocess, 'run', side_effect=OSError('cp: disk full')):
            r = self.client.post('/restore/b1', data={'current_tab': 'service'})
        self.assertIn('tab=service', r.headers['Location'])
        msg, kind = flash(r)
        self.assertEqual(kind, 'danger')
        self.assertIn('The backup was not restored', msg)

    def test_a_flash_message_stays_long_enough_to_read(self):
        page = self.client.get('/?message=Saved&message_type=success').get_data(as_text=True)
        self.assertIn('}, 6000);', page)
        page = self.client.get('/?message=Bad&message_type=danger').get_data(as_text=True)
        self.assertIn('}, 15000);', page)


class SavedButMediaMTXDidNotRestart(ConsoleCase):
    """The file is written, then the restart fails. Every save says so ("saved, but ..."), never "not saved"."""

    def setUp(self):
        super().setUp()
        self.fail_restart()

    def assert_saved_with_warning(self, r):
        body = r.get_json()
        self.assertEqual(r.status_code, 200, body)
        self.assertTrue(body['success'], body)
        self.assertIn('did not restart', body['warning'])
        self.assertTrue(body['warning'].startswith('Saved to mediamtx.yml, but MediaMTX did not restart'), body['warning'])
        return body

    def test_protocol_switch(self):
        r = self.client.post('/api/protocols/toggle', json={'protocol': 'hls', 'enabled': False})
        self.assert_saved_with_warning(r)
        self.assertIn('hls: no', self.config())

    def test_public_access_switch(self):
        r = self.client.post('/api/public-access/toggle')
        self.assert_saved_with_warning(r)
        self.assertIn('PUBLIC', json.dumps(self.mod.load_group_metadata()))

    def test_teststream_viewer_switch(self):
        r = self.client.post('/api/teststream-viewer/toggle')
        self.assert_saved_with_warning(r)
        self.assertIn('teststream', self.config())

    def test_external_source_add_toggle_delete(self):
        r = self.client.post('/api/external-sources/add', json={'name': 'cam1', 'sourceUrl': 'rtsp://10.0.0.9/x', 'onDemand': True})
        self.assert_saved_with_warning(r)
        self.assertIn('cam1', self.config())
        r = self.client.post('/api/external-sources/toggle', json={'name': 'cam1'})
        self.assert_saved_with_warning(r)
        r = self.client.post('/api/external-sources/delete', json={'name': 'cam1'})
        self.assert_saved_with_warning(r)
        self.assertNotIn('cam1', self.config())

    def test_a_firewall_problem_and_a_restart_problem_are_both_said(self):
        self.mod.set_udp_firewall = lambda *a, **k: 'ufw is not installed'
        self.mod.firewall_warning = lambda *a, **k: 'Could not open UDP port 5000 in the firewall.'
        r = self.client.post('/api/external-sources/add', json={'name': 'udp1', 'sourceUrl': 'udp://0.0.0.0:5000', 'onDemand': False})
        body = r.get_json()
        self.assertTrue(body['success'], body)
        self.assertIn('did not restart', body['warning'])

    def test_hls_form_says_saved_but_did_not_restart_in_a_warning_banner(self):
        msg, kind = flash(self.client.post('/save_hls', data={'hlsVariant': 'mpegts'}))
        self.assertEqual(kind, 'warning')
        self.assertTrue(msg.startswith('HLS settings saved to mediamtx.yml, but MediaMTX did not restart'), msg)
        self.assertIn('Service Control', msg)

    def test_restore_form_says_the_backup_is_back_but_mediamtx_did_not_restart(self):
        os.makedirs(self.mod.BACKUP_DIR, exist_ok=True)
        with open(os.path.join(self.mod.BACKUP_DIR, 'b1'), 'w') as f:
            f.write(CONFIG)
        msg, kind = flash(self.client.post('/restore/b1', data={'current_tab': 'service'}))
        self.assertEqual(kind, 'warning')
        self.assertTrue(msg.startswith('Backup restored to mediamtx.yml, but MediaMTX did not restart'), msg)
        self.assertEqual(self.config(), CONFIG)


class PlainReasons(ConsoleCase):
    """The page gets plain words from a fixed list; the raw error goes to the log."""

    def test_known_causes_get_their_sentence(self):
        for raw, want in (
                ('Failed to restart MediaMTX: Unit mediamtx.service is masked.', 'masked'),
                ("[Errno 28] No space left on device: '/usr/local/etc/mediamtx.yml'", 'disk is full'),
                ('[Errno 13] Permission denied: /usr/local/etc/mediamtx.yml', 'may not write'),
                ('takwerx_broker: DENIED: path not in allow-list: /tmp/x', 'may not restart'),
                ('Unit mediamtx.service could not be found.', 'not found'),
                ('Command timed out after 25 seconds', 'too long'),
                ('Job for mediamtx.service failed because the control process exited with error code.', 'did not come back up')):
            with self.subTest(raw=raw):
                self.assertIn(want, self.mod.plain_reason(raw))

    def test_an_unknown_error_is_not_echoed(self):
        raw = "KeyError: 'secret-token' at /opt/mediamtx-webeditor/x.py line 9"
        self.assertEqual(self.mod.plain_reason(raw), 'an unexpected problem')

    def test_a_failed_restart_warning_has_plain_words_not_the_systemctl_line(self):
        self.fail_restart('Unit mediamtx.service is masked. /etc/systemd/system/x')
        body = self.client.post('/api/recordings/settings', json={'enabled': True, 'retention': '24h'}).get_json()
        self.assertIn('(the MediaMTX service is masked)', body['warning'])
        self.assertNotIn('/etc/systemd', body['warning'])
        self.assertIn('Live Logs shows why', body['warning'])


# --- 3. the message box, run in node on the page's own code -----------------------------------

def function_source(html, name):
    m = re.search(r'function %s\(' % name, html)
    assert m, 'the page has no %s()' % name
    i = html.index('{', m.start())
    depth = 0
    for j in range(i, len(html)):
        depth += {'{': 1, '}': -1}.get(html[j], 0)
        if depth == 0:
            return html[m.start():j + 1]
    raise AssertionError('unbalanced braces in %s()' % name)


NODE_SCENARIOS = r"""
const toasts = [];
function mkEl(tag) {
  return {tag, className: '', textContent: '', children: [], attrs: {}, parentNode: null,
    setAttribute(k, v) { this.attrs[k] = v; },
    appendChild(c) { c.parentNode = this; this.children.push(c); toasts.push(c); return c; },
    removeChild(c) { this.children = this.children.filter(x => x !== c); c.parentNode = null; }};
}
const body = mkEl('body');
const document = {body, createElement: mkEl, getElementById: (id) => body.children.find(c => c.id === id) || null};
global.setTimeout = (fn, ms) => { timers.push(ms); return 0; };
const timers = [];
function reply(status, ct, payload, redirected) {
  return Promise.resolve({ok: status >= 200 && status < 300, status, redirected: !!redirected,
    headers: {get: () => ct}, json: () => Promise.resolve(payload)});
}
let next = null;
global.fetch = (url, init) => { calls.push([url, init]); return next(); };
const calls = [];
%(src)s
function shown() {
  const box = document.getElementById('mtx-toasts');
  return box ? box.children.map(c => [c.className, c.attrs.role, c.children[0].textContent]) : [];
}
async function scenario(name, make, fn) {
  body.children.length = 0; next = make;
  const res = await fn();
  return {name, res: {ok: res.ok, error: res.error, warning: res.warning}, shown: shown(), calls: calls.length};
}
(async () => {
  const out = [];
  out.push(await scenario('signed_out_redirect', () => reply(200, 'text/html', null, true), () => mtxSave('/api/x', {a: 1}, {saved: 'Saved it.'})));
  out.push(await scenario('json_401', () => reply(401, 'application/json', {success: false, error: 'Your sign-in ended'}), () => mtxSave('/api/x', null, {saved: 'Saved it.'})));
  out.push(await scenario('html_500', () => reply(500, 'text/html', null), () => mtxSave('/api/x', null, {saved: 'Saved it.', failed: 'Not saved.'})));
  out.push(await scenario('network_down', () => Promise.reject(new TypeError('Failed to fetch')), () => mtxSave('/api/x', null, {saved: 'Saved it.'})));
  out.push(await scenario('success', () => reply(200, 'application/json', {success: true}), () => mtxSave('/api/x', {a: 1}, {saved: 'Saved it.'})));
  out.push(await scenario('ok_shape', () => reply(200, 'application/json', {ok: true}), () => mtxSave('/api/x', null, {saved: 'Mode set.'})));
  out.push(await scenario('warning', () => reply(200, 'application/json', {success: true, warning: 'Saved, but MediaMTX did not restart.'}), () => mtxSave('/api/x', null, {saved: 'Saved it.'})));
  out.push(await scenario('server_error', () => reply(400, 'application/json', {success: false, error: 'Username required'}), () => mtxSave('/api/x', null, {saved: 'Saved it.', failed: 'The user was not added.'})));
  out.push(await scenario('ok_false', () => reply(200, 'application/json', {ok: false, error: 'No such stream'}), () => mtxSave('/api/x', null, {saved: 'Saved it.'})));
  out.push(await scenario('error_only_500', () => reply(500, 'application/json', {error: 'boom'}), () => mtxSave('/api/x', null, {saved: 'Saved it.'})));
  out.push(await scenario('send_is_quiet', () => reply(200, 'application/json', {success: true}), () => mtxSend('/api/x', null)));
  next = () => reply(200, 'application/json', {success: true});
  await mtxSend('/api/y', {k: 'v'});
  const post = calls[calls.length - 1];
  out.push({name: 'request_shape', method: post[1].method, creds: post[1].credentials, ct: post[1].headers['Content-Type'], body: post[1].body});
  await mtxSend('/api/z', null, {method: 'GET'});
  const get = calls[calls.length - 1];
  out.push({name: 'get_shape', method: get[1].method, body: get[1].body === undefined});
  body.children.length = 0; timers.length = 0;
  mtxToast('success', 'ok'); mtxToast('error', 'bad'); mtxToast('warning', 'hmm'); mtxToast('info', 'busy', 90000);
  out.push({name: 'lifetimes', timers: timers.slice(), shown: shown()});
  console.log(JSON.stringify(out));
})();
"""


@unittest.skipUnless(shutil.which('node'), 'node is needed to run the page script')
class MessageBoxInNode(ConsoleCase):
    @classmethod
    def run_scenarios(cls, html):
        src = '\n'.join(function_source(html, n) for n in ('mtxToast', 'mtxToastRemove', 'mtxSend', 'mtxSave'))
        out = subprocess.run(['node', '-e', NODE_SCENARIOS % {'src': src}], capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, out.stderr
        return {s['name']: s for s in json.loads(out.stdout)}

    def setUp(self):
        super().setUp()
        html = self.client.get('/').get_data(as_text=True)
        self.r = self.run_scenarios(html)

    def toast(self, name, i=0):
        return self.r[name]['shown'][i]

    def test_a_signed_out_page_says_so_in_plain_words(self):
        r = self.r['signed_out_redirect']
        self.assertFalse(r['res']['ok'])
        self.assertIn('sign-in ended', r['res']['error'])
        self.assertIn('repeat the change', r['res']['error'])
        self.assertEqual(self.toast('signed_out_redirect')[0], 'mtx-toast mtx-toast-error')
        self.assertEqual(self.toast('signed_out_redirect')[1], 'alert')
        self.assertEqual(len(r['shown']), 1, 'no success box next to the error')

    def test_json_401_is_a_signed_out_message_too(self):
        self.assertIn('sign-in ended', self.r['json_401']['res']['error'])

    def test_an_html_error_page_is_a_message_not_silence(self):
        r = self.r['html_500']
        self.assertFalse(r['res']['ok'])
        self.assertIn('unexpected answer (HTTP 500)', r['res']['error'])
        self.assertTrue(self.toast('html_500')[2].startswith('❌ Not saved. The console sent'))

    def test_a_dead_console_is_a_message_that_says_what_to_check(self):
        r = self.r['network_down']
        self.assertFalse(r['res']['ok'])
        self.assertIn('Could not reach the console', r['res']['error'])
        self.assertIn('mediamtx-webeditor', r['res']['error'])
        self.assertEqual(len(r['shown']), 1)

    def test_success_shows_one_green_saved_message(self):
        r = self.r['success']
        self.assertTrue(r['res']['ok'])
        self.assertEqual(r['shown'], [['mtx-toast mtx-toast-success', 'status', '✅ Saved it.']])

    def test_the_ok_answer_shape_counts_as_saved(self):
        self.assertEqual(self.toast('ok_shape')[2], '✅ Mode set.')

    def test_saved_with_a_catch_is_yellow_and_says_the_catch(self):
        r = self.r['warning']
        self.assertTrue(r['res']['ok'])
        self.assertEqual(r['shown'], [['mtx-toast mtx-toast-warning', 'status', '⚠️ Saved, but MediaMTX did not restart.']])

    def test_a_server_refusal_is_red_with_its_own_words(self):
        r = self.r['server_error']
        self.assertFalse(r['res']['ok'])
        self.assertEqual(r['shown'], [['mtx-toast mtx-toast-error', 'alert', '❌ The user was not added. Username required']])
        self.assertFalse(self.r['ok_false']['res']['ok'])
        self.assertFalse(self.r['error_only_500']['res']['ok'])

    def test_mtxsend_alone_shows_nothing(self):
        self.assertEqual(self.r['send_is_quiet']['shown'], [])
        self.assertTrue(self.r['send_is_quiet']['res']['ok'])

    def test_request_is_a_post_with_json_and_the_session_cookie(self):
        r = self.r['request_shape']
        self.assertEqual((r['method'], r['creds'], r['ct']), ('POST', 'same-origin', 'application/json'))
        self.assertEqual(json.loads(r['body']), {'k': 'v'})
        self.assertEqual((self.r['get_shape']['method'], self.r['get_shape']['body']), ('GET', True))

    def test_errors_stay_longer_than_saved_messages(self):
        r = self.r['lifetimes']
        self.assertEqual(r['timers'], [5000, 15000, 15000, 90000])
        self.assertEqual(len(r['shown']), 4)


# --- 4. no converted control keeps its own silent fetch ------------------------------------------

CONVERTED = [
    '/api/recordings/settings', '/api/recordings/delete/', '/api/protocols/toggle', '/api/public-access/toggle',
    '/api/teststream-viewer/toggle', '/api/mediamtx/users/add', '/api/mediamtx/users/update',
    '/api/mediamtx/users/revoke', '/api/webeditor/users/add', '/api/webeditor/users/delete',
    '/api/webeditor/users/update', '/api/webeditor/registration/toggle', '/api/webeditor/registrations/approve',
    '/api/webeditor/registrations/deny', '/api/webeditor/email/config', '/api/webeditor/email/test',
    '/api/share-mode', '/api/netbird/disconnect', '/api/update-channel', '/api/firewall/add', '/api/firewall/remove',
    '/api/theme/logo/remove', '/api/test/delete/', '/api/test/stream/start/', '/api/test/stream/stop',
    '/api/test/remote/stop', '/api/test/remote/profiles/save', '/api/test/remote/profiles/delete',
    '/api/external-sources/delete', '/api/external-sources/toggle', '/api/external-sources/switch-mode',
]


class PageUsesTheOnePattern(ConsoleCase):
    def setUp(self):
        super().setUp()
        self.html = self.client.get('/').get_data(as_text=True)

    def test_each_converted_save_goes_through_the_message_box(self):
        for url in CONVERTED:
            with self.subTest(url=url):
                self.assertIsNone(re.search(r"fetch\(\s*'%s[^)]*?\{[^}]*method:\s*'POST'" % re.escape(url), self.html),
                                  '%s still has its own POST fetch()' % url)
                self.assertRegex(self.html, r"mtx(Save|Send)\(\s*'%s" % re.escape(url))

    def test_add_and_edit_external_source_use_the_pattern(self):
        self.assertIn("mtxSave(endpoint,", self.html)
        self.assertNotIn("fetch(endpoint", self.html)

    def test_stream_keys_use_the_pattern(self):
        self.assertIn("return mtxSend(url, body).then", self.html)

    def test_the_page_has_the_message_box_and_its_style(self):
        for name in ('mtxToast', 'mtxSend', 'mtxSave', 'mtxToastRemove'):
            self.assertIn('function %s(' % name, self.html)
        for css in ('#mtx-toasts', '.mtx-toast-success', '.mtx-toast-warning', '.mtx-toast-error'):
            self.assertIn(css, self.html)

    def test_the_message_box_writes_text_never_html(self):
        # a server error such as '<img onerror=...>' must stay text
        body = function_source(self.html, 'mtxToast')
        self.assertIn('span.textContent', body)
        self.assertNotIn('innerHTML', body)

    def test_auto_record_says_it_is_not_saved_until_save_is_pressed(self):
        self.assertIn('<input type="checkbox" id="recording-enabled" onchange="markRecordingUnsaved()">', self.html)
        self.assertIn('<select id="recording-retention" onchange="markRecordingUnsaved()"', self.html)
        self.assertIn('id="recording-save-status"', self.html)
        self.assertIn('The switch above does not save by itself. Press Save', self.html)
        self.assertIn('Not saved yet. Press "Save Recording Settings"', self.html)
        self.assertIn('(read back from mediamtx.yml at', self.html)


# --- 5. it must still compile on the Python of the oldest supported box -------------------------

class OldPythonGrammar(unittest.TestCase):
    """Ubuntu 22.04 runs Python 3.10 and Rocky 9 runs 3.9. Before Python 3.12 an f-string could not reuse its
    own quote character or hold a backslash inside {...}. CI and the Studio run 3.12 and newer, which accept
    both, so a plain compile in CI does not see it: the first line written that way stopped the console from
    starting on a box (ops #1823, caught on Ubuntu 22.04). This reads every f-string of the file and refuses
    the ones an older Python cannot read."""

    @unittest.skipUnless(sys.version_info >= (3, 12), 'needs the 3.12 parser to find the f-strings exactly')
    def test_no_f_string_needs_python_3_12(self):
        import ast
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'config-editor', 'mediamtx_config_editor.py')
        with open(path, encoding='utf-8') as f:
            src = f.read()
        offenders = []
        for node in ast.walk(ast.parse(src)):
            if not isinstance(node, ast.JoinedStr):
                continue
            text = ast.get_source_segment(src, node)
            if not text:
                continue
            i = 0
            while text[i] in 'fFrRbBuU':
                i += 1
            quote = text[i:i + 3] if text[i:i + 3] in ("'''", '"""') else text[i]
            for part in node.values:
                if isinstance(part, ast.FormattedValue):
                    expr = ast.get_source_segment(src, part.value) or ''
                    if quote in expr or '\\' in expr or ('\n' in expr and len(quote) == 1):
                        offenders.append('line %d: %s' % (node.lineno, expr[:80]))
        self.assertEqual(offenders, [], 'these f-strings do not compile before Python 3.12: ' + '; '.join(offenders))


if __name__ == '__main__':
    unittest.main()
