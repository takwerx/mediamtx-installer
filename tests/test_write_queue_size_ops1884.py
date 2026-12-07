"""HLS tab: Write Queue Size must be a power of two from 64 to 4096 (ops #1884).

MediaMTX stops at start with `'writeQueueSize' must be a power of two` for any other number, and the
service then restarts every 5 seconds: every stream and every protocol is down. The old form took any
whole number (its arrow keys went 512, 576, 640 ...), and the page said "saved".

Run:  python3 -m pytest tests/test_write_queue_size_ops1884.py -q   (needs flask, ruamel.yaml, requests, psutil, pytest)
Against another editor file (the proof that these fail without the fix):
      MTX_EDITOR_UNDER_TEST=/path/to/old/mediamtx_config_editor.py python3 -m pytest tests/test_write_queue_size_ops1884.py -q
"""
import importlib.util
import os
import re
import sys
from urllib.parse import unquote

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EDITOR = os.environ.get('MTX_EDITOR_UNDER_TEST') or os.path.join(REPO, 'config-editor', 'mediamtx_config_editor.py')

GOOD = (64, 128, 256, 512, 1024, 2048, 4096)
BAD = ('640', '576', '704', '100', '63', '65', '0', '1', '32', '8192', '4097', '5000', '-512', '1e3', '512.0',
       '0512', 'abc', '', ' ', '512\nrunOnInit: x')


def config(queue='512'):
    return f"""logLevel: info
hls: yes
hlsVariant: mpegts
hlsSegmentCount: 7
writeQueueSize: {queue}
pathDefaults:
  overridePublisher: yes
  maxReaders: 0
paths:
  all_others:
"""


def make_editor(tmp_path, text):
    sandbox = str(tmp_path / 'root')
    src = open(EDITOR, encoding='utf-8').read()
    src = src.replace('/usr/local/', sandbox + '/usr/local/').replace('/opt/', sandbox + '/opt/')
    os.makedirs(sandbox + '/usr/local/etc', exist_ok=True)
    os.makedirs(sandbox + '/opt/mediamtx-webeditor', exist_ok=True)
    with open(sandbox + '/usr/local/etc/mediamtx.yml', 'w') as f:
        f.write(text)
    path = str(tmp_path / 'editor_under_test.py')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(src)
    name = 'editor_under_test_%d' % id(tmp_path)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    mod.app.config['TESTING'] = True
    mod.restarts = []
    mod.mtx_restart_checked = lambda *a, **k: mod.restarts.append(1)
    mod.time.sleep = lambda *a, **k: None
    return mod, name


@pytest.fixture
def ed(tmp_path):
    mod, name = make_editor(tmp_path, config())
    yield mod
    sys.modules.pop(name, None)


def admin_client(ed):
    client = ed.app.test_client()
    with client.session_transaction() as s:
        s['logged_in'] = True
        s['role'] = 'admin'
        s['username'] = 'admin'
    return client


def text(ed):
    return open(ed.CONFIG_FILE).read()


def hls_form(queue):
    return {'hlsVariant': 'mpegts', 'hlsSegmentCount': '7', 'hlsSegmentDuration': '1s',
            'hlsPartDuration': '200ms', 'hlsSegmentMaxSize': '50M', 'hlsAlwaysRemux': 'no',
            'hlsMuxerCloseAfter': '60s', 'writeQueueSize': queue, 'rtspDemuxMpegts': 'true'}


@pytest.mark.parametrize('bad', BAD)
def test_save_hls_refuses_a_queue_size_mediamtx_refuses(ed, bad):
    before = text(ed)
    r = admin_client(ed).post('/save_hls', data=hls_form(bad))
    assert r.status_code == 302
    loc = unquote(r.headers['Location'])
    assert 'message_type=danger' in loc, loc
    assert 'power of two' in loc, loc
    assert text(ed) == before            # mediamtx.yml untouched
    assert ed.restarts == []             # and MediaMTX is not restarted


@pytest.mark.parametrize('good', GOOD)
def test_save_hls_saves_a_power_of_two(ed, good):
    r = admin_client(ed).post('/save_hls', data=hls_form(str(good)))
    assert r.status_code == 302 and 'message_type=success' in unquote(r.headers['Location'])
    assert f'writeQueueSize: {good}\n' in text(ed)
    assert ed.restarts == [1]


def test_save_hls_640_then_1024_the_case_from_the_issue(ed):
    c = admin_client(ed)
    c.post('/save_hls', data=hls_form('640'))
    assert 'writeQueueSize: 512\n' in text(ed) and '640' not in text(ed)
    c.post('/save_hls', data=hls_form('1024'))
    assert 'writeQueueSize: 1024\n' in text(ed)


def hls_page(ed):
    r = admin_client(ed).get('/')
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    m = re.search(r'<select[^>]*name="writeQueueSize"[^>]*>(.*?)</select>', html, re.S)
    assert m, 'Write Queue Size is not a select box'
    return m.group(0), re.findall(r'<option value="([^"]*)"([^>]*)>', m.group(1))


def test_page_offers_only_powers_of_two_and_selects_the_saved_one(tmp_path):
    ed, name = make_editor(tmp_path, config('1024'))
    try:
        _, options = hls_page(ed)
        assert [int(v) for v, _ in options] == list(GOOD)
        assert [int(v) for v, attrs in options if 'selected' in attrs] == [1024]
    finally:
        sys.modules.pop(name, None)


def test_page_flags_a_saved_number_mediamtx_refuses(tmp_path):
    """A box already holding 640 shows it flagged, so the operator picks a good one."""
    ed, name = make_editor(tmp_path, config('640'))
    try:
        select, options = hls_page(ed)
        values = [int(v) for v, _ in options]
        assert values[1:] == list(GOOD) and values[0] == 640
        assert [int(v) for v, attrs in options if 'selected' in attrs] == [640]
        assert 'MediaMTX refuses this number' in select
    finally:
        sys.modules.pop(name, None)


def test_hls_presets_use_allowed_queue_sizes(ed):
    """The Lan, Internet and Satellite buttons fill the box; each value must be saveable."""
    html = admin_client(ed).get('/').get_data(as_text=True)
    sizes = [int(n) for n in re.findall(r'writeQueueSize:\s*(\d+)\s*[},]', html)]
    assert sizes and all(n in GOOD for n in sizes), sizes
