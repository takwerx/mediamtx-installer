"""The web editor compiles with no invalid-escape warning (ops #1702).

Before: the big non-raw HTML/JS string in config-editor/mediamtx_config_editor.py held 24 JS regex
escapes written with one backslash (`\\(`, `\\s`, `\\[`, `\\/`, `\\d`, ...). Python keeps those
as written, so the page was right, but Python 3.12 and newer print
`SyntaxWarning: invalid escape sequence` at every start of the editor (Rocky 9 venv, Ubuntu 24.04),
and a later Python version will make it an error. Now each one is written with two backslashes
(`\\\\(`), which gives the very same text at render time.

Python reports only the FIRST bad escape per string, so compiling alone cannot show how many are left.
The first test scans every non-raw string with the tokenizer and lists them all. It works on any Python
version. The second test compiles with warnings as errors, the way Python 3.12+ runs the file.
The third test checks that the one regex from the report still renders with single backslashes.

Run: python3 -I -m unittest discover -s tests -v
"""
import ast
import io
import os
import re
import subprocess
import sys
import tokenize
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
EDITOR = os.path.join(ROOT, 'config-editor', 'mediamtx_config_editor.py')

# What Python accepts after a backslash in a non-raw string. Anything else is an invalid escape.
VALID_AFTER_BACKSLASH = set('\n\\\'"abfnrtv01234567xNuU')


def invalid_escapes(path):
    """Return (line, text) for every invalid escape in every non-raw, non-bytes string of the file."""
    found = []
    with open(path, encoding='utf-8') as fh:
        source = fh.read()
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type != tokenize.STRING:
            continue
        opener = re.match(r'([A-Za-z]*)("""|\'\'\'|"|\')', tok.string)
        if {'r', 'b'} & set(opener.group(1).lower()):
            continue
        body = tok.string
        i = len(opener.group(0))
        while i < len(body):
            if body[i] == '\\':
                nxt = body[i + 1] if i + 1 < len(body) else ''
                if nxt not in VALID_AFTER_BACKSLASH:
                    found.append((tok.start[0] + body.count('\n', 0, i), body[max(0, i - 20):i + 20]))
                i += 2
            else:
                i += 1
    return found


class EditorEscapes(unittest.TestCase):
    def test_no_invalid_escape_in_any_string(self):
        found = invalid_escapes(EDITOR)
        self.assertEqual(
            found, [],
            'invalid escape sequences (write the backslash twice, the render stays the same): '
            + '; '.join('line %d: %r' % f for f in found[:10]))

    def test_compiles_with_warnings_as_errors(self):
        # SyntaxWarning on Python 3.12+, DeprecationWarning on 3.10 and 3.11.
        proc = subprocess.run(
            [sys.executable, '-I', '-W', 'error::SyntaxWarning', '-W', 'error::DeprecationWarning',
             '-c', 'import sys; compile(open(sys.argv[1], encoding="utf-8").read(), sys.argv[1], "exec")', EDITOR],
            capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr[-600:])

    def test_show_tab_regex_still_renders_with_single_backslashes(self):
        # The browser must still get /showTab\('(.+?)'(?:,\s*event)?\)/ (one backslash each).
        with open(EDITOR, encoding='utf-8') as fh:
            tree = ast.parse(fh.read())
        wanted = r"""onclick.match(/showTab\('(.+?)'(?:,\s*event)?\)/);"""
        hits = [n for n in ast.walk(tree)
                if isinstance(n, ast.Constant) and isinstance(n.value, str) and wanted in n.value]
        self.assertEqual(len(hits), 1, 'the rendered showTab regex changed')


if __name__ == '__main__':
    unittest.main()
