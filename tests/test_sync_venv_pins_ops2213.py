# SPDX-License-Identifier: AGPL-3.0-or-later
"""ops #2213: scripts/sync_venv_pins.py keeps VENV_PINS in the editor in step with requirements.txt.

Dependabot edits config-editor/requirements.txt and cannot edit VENV_PINS in mediamtx_config_editor.py, so each of
its pin bumps (PR 131 idna, PR 145 urllib3) failed test_the_pins_in_the_editor_match_requirements_txt. The script
rewrites the VENV_PINS block from requirements.txt in one command.

Run: python3 -m pytest tests/test_sync_venv_pins_ops2213.py -q
"""
import importlib.util
import pathlib
import re
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / 'scripts' / 'sync_venv_pins.py'
spec = importlib.util.spec_from_file_location('sync_venv_pins', SCRIPT)
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)

REQ = (ROOT / 'config-editor' / 'requirements.txt').read_text(encoding='utf-8')
EDITOR = (ROOT / 'config-editor' / 'mediamtx_config_editor.py').read_text(encoding='utf-8')


def _bump(req_text, name, old, new):
    """What a Dependabot bump does: the version on the pin line changes, the hash lines are not our concern here."""
    out, n = re.subn(r'(?m)^%s==%s \\$' % (re.escape(name), re.escape(old)), '%s==%s \\\\' % (name, new), req_text)
    assert n == 1, (name, old)
    return out


def _version_of(name):
    return sync.requirements_pins(REQ)[name]


def test_the_repo_is_in_step_now_ops2213():
    assert sync.differences(EDITOR, REQ) == []


def test_requirements_alone_changing_is_seen_as_a_difference_ops2213():
    # The Dependabot case: urllib3 moves in requirements.txt, VENV_PINS does not.
    old = _version_of('urllib3')
    bumped = _bump(REQ, 'urllib3', old, '9.9.9')
    diff = sync.differences(EDITOR, bumped)
    assert diff == ['urllib3: requirements.txt 9.9.9, VENV_PINS %s' % old]


def test_the_sync_makes_the_editor_follow_requirements_ops2213():
    bumped = _bump(REQ, 'idna', _version_of('idna'), '9.9.9')
    fixed = sync.synced_editor_text(EDITOR, bumped)
    assert sync.differences(fixed, bumped) == []
    assert sync.editor_pins(fixed)['idna'] == '9.9.9'
    # nothing outside the VENV_PINS block moved
    block = sync._BLOCK.search(EDITOR)
    assert fixed[:block.start(1)] == EDITOR[:block.start(1)]
    assert fixed[fixed.index('\n}', block.start(1)):] == EDITOR[EDITOR.index('\n}', block.start(1)):]


def test_a_package_added_or_removed_is_followed_ops2213():
    added = REQ + 'newpkg==1.2.3 \\\n    --hash=sha256:aa\n'
    fixed = sync.synced_editor_text(EDITOR, added)
    assert sync.editor_pins(fixed)['newpkg'] == '1.2.3'
    removed = re.sub(r'(?ms)^blinker==\S+ \\\n(?:    --hash=\S+(?: \\)?\n)+', '', REQ)
    assert 'blinker' not in sync.requirements_pins(removed)
    fixed = sync.synced_editor_text(EDITOR, removed)
    assert 'blinker' not in sync.editor_pins(fixed)
    assert sync.differences(fixed, removed) == []


def test_the_synced_editor_still_compiles_ops2213():
    bumped = _bump(REQ, 'urllib3', _version_of('urllib3'), '9.9.9')
    compile(sync.synced_editor_text(EDITOR, bumped), 'mediamtx_config_editor.py', 'exec')


def test_names_are_lower_case_like_the_editor_ops2213():
    req = 'Flask==3.1.3 \\\n    --hash=sha256:aa\nruamel.yaml==0.19.1 \\\n    --hash=sha256:bb\n'
    assert sync.requirements_pins(req) == {'flask': '3.1.3', 'ruamel.yaml': '0.19.1'}


def test_a_file_without_the_block_is_an_error_ops2213():
    with pytest.raises(ValueError):
        sync.synced_editor_text('print("no pins here")\n', REQ)
    with pytest.raises(ValueError):
        sync.synced_editor_text(EDITOR, '# no pins\n')


def test_check_mode_exits_1_then_write_mode_fixes_it_ops2213(tmp_path, capsys):
    req = tmp_path / 'requirements.txt'
    editor = tmp_path / 'editor.py'
    req.write_text(_bump(REQ, 'urllib3', _version_of('urllib3'), '9.9.9'), encoding='utf-8')
    editor.write_text(EDITOR, encoding='utf-8')
    assert sync.main(['--check'], requirements=req, editor=editor) == 1
    assert 'urllib3' in capsys.readouterr().out
    assert editor.read_text(encoding='utf-8') == EDITOR             # --check changes nothing
    assert sync.main([], requirements=req, editor=editor) == 0
    assert sync.main(['--check'], requirements=req, editor=editor) == 0
    assert sync.editor_pins(editor.read_text(encoding='utf-8'))['urllib3'] == '9.9.9'


def test_a_bad_argument_changes_nothing_ops2213(tmp_path):
    editor = tmp_path / 'editor.py'
    editor.write_text(EDITOR, encoding='utf-8')
    assert sync.main(['--write-everything'], requirements=tmp_path / 'none', editor=editor) == 2
    assert editor.read_text(encoding='utf-8') == EDITOR


def test_the_script_runs_as_a_program_and_the_repo_passes_ops2213():
    r = subprocess.run([sys.executable, '-I', str(SCRIPT), '--check'], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr


def test_the_installers_do_not_ship_the_script_ops2213():
    # scripts/ is repo-only: no installer or the console updater fetches it, so it cannot reach a customer box.
    for path in list(ROOT.glob('ubuntu-22.04/*.sh')) + list(ROOT.glob('rocky-9/*.sh')):
        assert 'sync_venv_pins' not in path.read_text(encoding='utf-8', errors='replace'), path
    assert 'sync_venv_pins' not in re.sub(r'(?m)^#.*$', '', EDITOR)
