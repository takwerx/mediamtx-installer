# SPDX-License-Identifier: AGPL-3.0-or-later
"""ops #2213: Dependabot must leave the console's pinned packages to a hand bump.

Every package in config-editor/requirements.txt is also listed in VENV_PINS in mediamtx_config_editor.py,
because a console Update brings only that file. Dependabot edits requirements.txt and not VENV_PINS, so each of
its PRs went red on test_the_pins_in_the_editor_match_requirements_txt (PR 131, idna 3.21 to 3.22). The
Dependabot config therefore ignores every VENV_PINS package in the /config-editor pip block.

Run: python3 -m pytest tests/test_dependabot_venv_pins_ops2213.py -q   (needs ruamel.yaml)
"""
import pathlib
import re

from ruamel.yaml import YAML

ROOT = pathlib.Path(__file__).resolve().parent.parent
EDITOR = ROOT / 'config-editor' / 'mediamtx_config_editor.py'


def _norm(name):
    return re.sub(r'[-_.]+', '-', name).lower()


def _venv_pins():
    text = EDITOR.read_text(encoding='utf-8')
    block = re.search(r'(?m)^VENV_PINS\s*=\s*\{(.*?)\}', text, re.S)
    assert block, 'VENV_PINS not found in the editor'
    return {_norm(n) for n in re.findall(r"""['"]([^'"]+)['"]\s*:\s*['"][^'"]+['"]""", block.group(1))}


def _editor_pip_block():
    cfg = YAML(typ='safe').load((ROOT / '.github' / 'dependabot.yml').read_text(encoding='utf-8'))
    blocks = [u for u in cfg['updates'] if u['package-ecosystem'] == 'pip' and u['directory'] == '/config-editor']
    assert len(blocks) == 1, 'expected one pip block for /config-editor'
    return blocks[0]


def _ignored_whole(block):
    """Names ignored for every version (an entry with no versions and no update-types)."""
    return {_norm(i['dependency-name']) for i in block['ignore']
            if 'versions' not in i and 'update-types' not in i and i['dependency-name'] != '*'}


def test_dependabot_leaves_every_venv_pin_to_a_hand_bump_ops2213():
    pins = _venv_pins()
    assert len(pins) >= 13, pins
    missing = sorted(pins - _ignored_whole(_editor_pip_block()))
    assert not missing, ('VENV_PINS packages Dependabot may still bump (its PR goes red on the pins test): %s; '
                         'add a dependency-name line for each to the /config-editor pip block' % missing)


def test_psutil_stays_open_to_dependabot_ops2213():
    # psutil is in requirements-psutil.txt only, not in VENV_PINS, so a bump of it breaks no test.
    assert 'psutil' not in _venv_pins()
    assert 'psutil' not in _ignored_whole(_editor_pip_block())


def test_major_version_rule_is_kept_ops2213():
    assert any(i['dependency-name'] == '*' and i.get('update-types') == ['version-update:semver-major']
               for i in _editor_pip_block()['ignore'])
