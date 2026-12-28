#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Make VENV_PINS in the console editor list the same versions as config-editor/requirements.txt (ops #2213).

A console Update brings only mediamtx_config_editor.py, so the editor holds its own copy of the pinned
versions (VENV_PINS) and a test fails when that copy differs from requirements.txt. Dependabot edits
requirements.txt and cannot edit VENV_PINS. After any change to requirements.txt, run:

    python3 scripts/sync_venv_pins.py            # rewrite the VENV_PINS block, print what changed
    python3 scripts/sync_venv_pins.py --check    # change nothing; exit 1 when the two differ

Only the `VENV_PINS = {...}` block is rewritten. The rest of the editor file is left byte for byte as it was.
The script reads and writes files only; it needs no packages and no network.
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
REQUIREMENTS = ROOT / 'config-editor' / 'requirements.txt'
EDITOR = ROOT / 'config-editor' / 'mediamtx_config_editor.py'

# The same pattern tests/test_python312_venv_ops1030.py uses for the pins in requirements.txt.
_REQ_LINE = re.compile(r'(?m)^([A-Za-z0-9_.-]+)==(\S+) \\$')
_BLOCK = re.compile(r'(?m)^VENV_PINS = \{\n(.*?)^\}', re.S)
_ITEM = re.compile(r"""['"]([^'"]+)['"]\s*:\s*['"]([^'"]+)['"]""")


def requirements_pins(text):
    """name -> version for every pinned package in requirements.txt, in file order, names in lower case."""
    return {m.group(1).lower(): m.group(2) for m in _REQ_LINE.finditer(text)}


def editor_pins(text):
    """name -> version of the VENV_PINS block in the editor source."""
    block = _BLOCK.search(text)
    if not block:
        raise ValueError('VENV_PINS = {...} block not found in the editor')
    return dict(_ITEM.findall(block.group(1)))


def synced_editor_text(editor_text, req_text):
    """The editor source with the VENV_PINS block rewritten from requirements.txt (order as in the file)."""
    pins = requirements_pins(req_text)
    if not pins:
        raise ValueError('no name==version lines found in requirements.txt')
    block = _BLOCK.search(editor_text)
    if not block:
        raise ValueError('VENV_PINS = {...} block not found in the editor')
    body = ''.join("    '%s': '%s',\n" % (name, version) for name, version in pins.items())
    return editor_text[:block.start(1)] + body + editor_text[block.end(1):]


def differences(editor_text, req_text):
    """Lines that say how the two lists differ; empty when they agree."""
    want, have = requirements_pins(req_text), editor_pins(editor_text)
    out = []
    for name in sorted(set(want) | set(have)):
        if want.get(name) != have.get(name):
            out.append('%s: requirements.txt %s, VENV_PINS %s' % (name, want.get(name, '(none)'), have.get(name, '(none)')))
    return out


def main(argv=None, requirements=REQUIREMENTS, editor=EDITOR):
    argv = sys.argv[1:] if argv is None else argv
    if argv not in ([], ['--check']):
        print(__doc__.strip().split('\n\n')[0] + '\n\nUsage: sync_venv_pins.py [--check]', file=sys.stderr)
        return 2
    req_text = pathlib.Path(requirements).read_text(encoding='utf-8')
    editor_text = pathlib.Path(editor).read_text(encoding='utf-8')
    diff = differences(editor_text, req_text)
    if not diff:
        print('VENV_PINS already matches requirements.txt')
        return 0
    if argv == ['--check']:
        print('VENV_PINS differs from requirements.txt. Run: python3 scripts/sync_venv_pins.py')
        print('\n'.join(diff))
        return 1
    new_text = synced_editor_text(editor_text, req_text)
    # newline='' keeps the file's own line endings as they are
    with open(editor, 'w', encoding='utf-8', newline='') as f:
        f.write(new_text)
    print('VENV_PINS rewritten from requirements.txt:')
    print('\n'.join(diff))
    return 0


if __name__ == '__main__':
    sys.exit(main())
