"""Protocols tab: an SRT passphrase must reach mediamtx.yml, and RTSPS must not crash (ops #1818).

Two bugs, both seen on a test box:
  1. `rtspServerKey:` / `rtspServerCert:` with no value load as None. save_protocols called
     `.get('rtspServerKey', '').strip()` on that None and the user saw
     "Failed to save settings: 'NoneType' object has no attribute 'strip'" instead of
     "Cannot enable RTSP encryption: Certificate paths not configured".
  2. A config whose pathDefaults holds neither `overridePublisher:` nor `maxReaders:` (every infra-TAK
     template) took no SRT passphrase: the edit found nothing to insert after, did nothing, and the page
     said "saved". Boxes from the stand-alone Ubuntu installer have those lines, so they always worked.

Run:  python3 -m pytest tests/test_protocols_save_ops1818.py -q   (needs flask, ruamel.yaml, requests, psutil, pytest)
Run against another editor file (the proof that these fail without the fix):
      MTX_EDITOR_UNDER_TEST=/path/to/old/mediamtx_config_editor.py python3 -m pytest tests/test_protocols_save_ops1818.py -q
"""
import importlib.util
import os
import sys
from urllib.parse import unquote

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EDITOR = os.environ.get('MTX_EDITOR_UNDER_TEST') or os.path.join(REPO, 'config-editor', 'mediamtx_config_editor.py')

CERT = '/var/lib/caddy/certs/stream.example.com/stream.example.com.crt'
KEY = '/var/lib/caddy/certs/stream.example.com/stream.example.com.key'

HEAD = """logLevel: info
rtspAddress: :8554
rtspEncryption: "optional"
"""

# pathDefaults as infra-TAK deploys it (test12): one key, no overridePublisher, no maxReaders.
INFRATAK_TAIL = """pathDefaults:
  rtspDemuxMpegts: true

paths:
  all_others:
"""
# pathDefaults as the stand-alone Ubuntu installer writes it, passphrase lines already there and empty.
UBUNTU_TAIL = """pathDefaults:
  overridePublisher: yes
  maxReaders: 0
  srtPublishPassphrase:
  srtReadPassphrase:

paths:
  all_others:
"""
BARE_TAIL = """paths:
  all_others:
"""

KEYS_SET = f"rtspServerKey: {KEY}\nrtspServerCert: {CERT}\n"
KEYS_WRAPPED = f"rtspServerKey: \n  {KEY}\nrtspServerCert: \n  {CERT}\n"   # the way Caddy's installer and the editor's own YAML save write them
KEYS_EMPTY = "rtspServerKey:\nrtspServerCert:\n"
KEYS_BLANK_WITH_SPACE = "rtspServerKey: \nrtspServerCert: \n"
KEYS_ABSENT = ""


def make_editor(tmp_path, config_text):
    sandbox = str(tmp_path / 'root')
    src = open(EDITOR, encoding='utf-8').read()
    src = src.replace('/usr/local/', sandbox + '/usr/local/').replace('/opt/', sandbox + '/opt/')
    os.makedirs(sandbox + '/usr/local/etc', exist_ok=True)
    os.makedirs(sandbox + '/opt/mediamtx-webeditor', exist_ok=True)
    with open(sandbox + '/usr/local/etc/mediamtx.yml', 'w') as f:
        f.write(config_text)
    path = str(tmp_path / 'editor_under_test.py')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(src)
    name = 'editor_under_test_%d' % id(tmp_path)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    mod.app.config['TESTING'] = True
    mod.mtx_restart_checked = lambda *a, **k: None
    mod.time.sleep = lambda *a, **k: None
    mod.cert_file_exists = lambda p: True
    mod.fw_apply = lambda *a, **k: []
    return mod, name


@pytest.fixture
def editor(tmp_path):
    made = []

    def build(config_text):
        mod, name = make_editor(tmp_path, config_text)
        made.append(name)
        return mod
    yield build
    for name in made:
        sys.modules.pop(name, None)


def admin_client(ed):
    client = ed.app.test_client()
    with client.session_transaction() as s:
        s['logged_in'] = True
        s['role'] = 'admin'
        s['username'] = 'admin'
    return client


def save(ed, **form):
    form.setdefault('current_tab', 'protocols')
    r = admin_client(ed).post('/save_protocols', data=form)
    assert r.status_code == 302
    return unquote(r.headers['Location'])


def text(ed):
    return open(ed.CONFIG_FILE).read()


# --- 1. RTSPS with no certificate paths ------------------------------------------------------

@pytest.mark.parametrize('keys', [KEYS_EMPTY, KEYS_BLANK_WITH_SPACE, KEYS_ABSENT])
@pytest.mark.parametrize('mode', ['optional', 'strict'])
def test_rtsps_without_cert_paths_says_so_instead_of_crashing(editor, keys, mode):
    ed = editor(HEAD + keys + INFRATAK_TAIL)
    before = text(ed)
    msg = save(ed, rtspEncryption=mode, srtPublishPassphrase='a-good-passphrase-1')
    assert 'NoneType' not in msg
    assert 'Cannot enable RTSP encryption: Certificate paths not configured' in msg
    assert 'message_type=danger' in msg
    assert text(ed) == before            # refused before anything was written


@pytest.mark.parametrize('keys', [KEYS_SET, KEYS_WRAPPED])
def test_rtsps_with_cert_paths_still_saves(editor, keys):
    ed = editor(HEAD + keys + INFRATAK_TAIL)
    msg = save(ed, rtspEncryption='strict')
    assert 'message_type=success' in msg
    assert 'rtspEncryption: "strict"\n' in text(ed)


def test_rtsps_off_needs_no_cert_paths(editor):
    ed = editor(HEAD + KEYS_EMPTY + INFRATAK_TAIL)
    msg = save(ed, rtspEncryption='no')
    assert 'message_type=success' in msg
    assert 'rtspEncryption: "no"\n' in text(ed)


# --- 2. SRT passphrases ----------------------------------------------------------------------

def stored(ed, key):
    return ed.load_config()['pathDefaults'].get(key)


@pytest.mark.parametrize('tail', [INFRATAK_TAIL, UBUNTU_TAIL], ids=['infratak-template', 'ubuntu-template'])
def test_both_passphrases_reach_the_file_and_load_back(editor, tail):
    ed = editor(HEAD + KEYS_SET + tail)
    msg = save(ed, rtspEncryption='no', srtPublishPassphrase='publish-pass-123', srtReadPassphrase='read-pass-12345')
    assert 'message_type=success' in msg
    assert stored(ed, 'srtPublishPassphrase') == 'publish-pass-123'
    assert stored(ed, 'srtReadPassphrase') == 'read-pass-12345'
    assert text(ed).count('srtPublishPassphrase:') == 1
    assert text(ed).count('srtReadPassphrase:') == 1
    assert 'rtspDemuxMpegts: true' in text(ed) or 'overridePublisher: yes' in text(ed)   # other keys kept


def test_only_the_read_passphrase(editor):
    ed = editor(HEAD + KEYS_SET + INFRATAK_TAIL)
    save(ed, rtspEncryption='no', srtReadPassphrase='read-pass-12345')
    assert stored(ed, 'srtReadPassphrase') == 'read-pass-12345'
    assert stored(ed, 'srtPublishPassphrase') is None


@pytest.mark.parametrize('value', ['a/b&c passphrase 123', 'pass:word:12345', 'hash#inside#1234', 'two words #tag 1',
                                   "it's a passphrase", '*starts-with-star1', '- dash first 123', '1234567890',
                                   'yes yes yes yes', 'null null null', '{curly} [square] 1', '"quoted" pass 1'])
@pytest.mark.parametrize('tail', [INFRATAK_TAIL, UBUNTU_TAIL], ids=['infratak-template', 'ubuntu-template'])
def test_passphrase_with_special_characters_is_read_back_unchanged(editor, tail, value):
    ed = editor(HEAD + KEYS_SET + tail)
    msg = save(ed, rtspEncryption='no', srtPublishPassphrase=value, srtReadPassphrase=value)
    assert 'message_type=success' in msg
    assert stored(ed, 'srtPublishPassphrase') == value
    assert stored(ed, 'srtReadPassphrase') == value


def test_new_passphrase_replaces_the_old_one_and_an_empty_field_clears_it(editor):
    ed = editor(HEAD + KEYS_SET + INFRATAK_TAIL)
    save(ed, rtspEncryption='no', srtPublishPassphrase='first-pass-12345')
    save(ed, rtspEncryption='no', srtPublishPassphrase='second-pass-12345')
    assert stored(ed, 'srtPublishPassphrase') == 'second-pass-12345'
    assert text(ed).count('srtPublishPassphrase:') == 1
    save(ed, rtspEncryption='no', srtPublishPassphrase='')
    assert not stored(ed, 'srtPublishPassphrase')
    assert text(ed).count('srtPublishPassphrase:') == 1     # the line stays, blank


def test_empty_fields_on_a_config_without_the_keys_add_nothing(editor):
    ed = editor(HEAD + KEYS_SET + INFRATAK_TAIL)
    before = text(ed)
    save(ed, rtspEncryption='no')
    assert 'Passphrase' not in text(ed)
    assert 'rtspEncryption: "no"' in text(ed) and before != text(ed)


def test_a_passphrase_that_cannot_be_written_is_an_error_and_changes_nothing(editor):
    ed = editor(HEAD + KEYS_SET + BARE_TAIL)       # no pathDefaults section to put it in
    before = text(ed)
    msg = save(ed, rtspEncryption='strict', rtspAddress='8555', srtPublishPassphrase='publish-pass-123')
    assert 'message_type=danger' in msg
    assert 'SRT Publish Passphrase could not be written' in msg
    assert 'saved and MediaMTX restarted' not in msg
    assert text(ed) == before


def test_passphrase_length_rule_still_applies(editor):
    ed = editor(HEAD + KEYS_SET + INFRATAK_TAIL)
    msg = save(ed, rtspEncryption='no', srtReadPassphrase='short')
    assert 'must be 10-79 characters' in msg
    assert 'Passphrase' not in text(ed)


# --- 3. The Protocols tab shows what is saved ---------------------------------------------------

def page(ed):
    r = admin_client(ed).get('/')
    assert r.status_code == 200
    return r.get_data(as_text=True)


def test_page_says_saved_or_not_set(editor):
    ed = editor(HEAD + KEYS_SET + INFRATAK_TAIL)
    assert page(ed).count('not set</strong>') >= 2
    save(ed, rtspEncryption='no', srtPublishPassphrase='publish-pass-123')
    html = page(ed)
    assert 'saved (16 characters)' in html
    assert 'value="publish-pass-123"' in html


def test_page_renders_with_an_empty_webrtc_address(editor):
    ed = editor(HEAD + KEYS_SET + "webrtcAddress:\n" + INFRATAK_TAIL)
    html = page(ed)
    assert 'name="webrtcAddress" value="8889"' in html


# --- 4. What else reads or rewrites the passphrase lines ----------------------------------------

@pytest.mark.parametrize('value', ['publish-pass-123', 'two words #tag 1', '1234567890'])
def test_test_mode_toggle_takes_the_passphrase_out_and_puts_the_same_one_back(editor, value):
    ed = editor(HEAD + KEYS_SET + INFRATAK_TAIL)
    save(ed, rtspEncryption='no', srtPublishPassphrase=value, srtReadPassphrase=value)
    client = admin_client(ed)
    off = client.post('/api/srt-passphrase/toggle', json={'enabled': True})
    assert off.status_code == 200
    assert not stored(ed, 'srtPublishPassphrase')
    on = client.post('/api/srt-passphrase/toggle', json={'enabled': False})
    assert on.status_code == 200
    assert stored(ed, 'srtPublishPassphrase') == value
    assert stored(ed, 'srtReadPassphrase') == value


def test_status_api_sees_a_passphrase_saved_on_an_infratak_config(editor):
    ed = editor(HEAD + KEYS_SET + INFRATAK_TAIL)
    save(ed, rtspEncryption='no', srtPublishPassphrase='publish-pass-123')
    got = admin_client(ed).get('/api/srt-passphrase/status').get_json()
    assert got['publishPassphrase'] == 'publish-pass-123'
    assert got['readPassphrase'] == ''
