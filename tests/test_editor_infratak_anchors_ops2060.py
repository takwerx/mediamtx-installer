"""infra-TAK string-patches the editor file; the three handlers changed for ops #2060 must not move its anchors.

infra-TAK (app.py, `ensure_overlay.py`, run on Deploy, on "Patch web editor" and before every editor start)
edits `mediamtx_config_editor.py` by exact text:
  - `port=5000` -> `port=int(os.environ.get("PORT", 5080))` (first hit only),
  - `host='0.0.0.0'` or `host="0.0.0.0"` -> 127.0.0.1,
  - every `9997` -> `9898`,
  - the LDAP overlay goes in after the line holding `app = Flask(` (or before `app.run(`),
  - the five share-link routes get `endpoint='..._core'` from their `def` line and the `@app.route` above it.
The counts below are what dev (v2.1.26-dev, base of this change) holds. The same patch run on the changed file
gave the same seven counts as the 2.1.26 T&E on a home VM (see the PR); this test keeps them from drifting.

Run: python3 -I -m pytest tests/test_editor_infratak_anchors_ops2060.py -q
"""
import os
import re
import unittest

EDITOR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      'config-editor', 'mediamtx_config_editor.py')

SHARE_ROUTE_DEFS = ('shared_stream_page', 'shared_hls_proxy', 'api_share_links_list',
                    'api_share_links_generate', 'api_share_links_revoke')


class InfraTakPatchAnchors(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(EDITOR, 'r') as f:
            cls.src = f.read()

    def test_port_and_bind_anchors_are_unchanged(self):
        self.assertEqual(self.src.count('port=5000'), 1, 'the port patch needs exactly one port=5000')
        self.assertEqual(self.src.count("host='0.0.0.0'"), 1, "the bind patch needs the host='0.0.0.0' text once")
        self.assertIn("app.run(host='0.0.0.0', port=5000, debug=False)", self.src)
        self.assertEqual(self.src.count('os.environ.get("PORT"'), 0,
                         'upstream must not carry the PORT patch itself (infra-TAK adds it once)')

    def test_api_port_anchor_count_is_unchanged(self):
        self.assertEqual(self.src.count('9997'), 8)
        self.assertEqual(self.src.count('9898'), 0)

    def test_overlay_injection_anchors_are_unchanged(self):
        self.assertEqual(self.src.count('app = Flask('), 1)
        self.assertEqual(self.src.count('app.run('), 1)

    def test_share_link_routes_keep_one_def_each_with_a_route_above(self):
        lines = self.src.splitlines()
        for name in SHARE_ROUTE_DEFS:
            idx = [i for i, ln in enumerate(lines) if re.search(r'\bdef ' + name + r'\s*\(', ln)]
            self.assertEqual(len(idx), 1, name)
            above = lines[idx[0] - 1].lstrip()
            self.assertTrue(above.startswith('@'), name + ': decorator block must sit directly above the def')
            block = []
            j = idx[0] - 1
            while j >= 0 and lines[j].lstrip().startswith('@'):
                block.append(lines[j])
                j -= 1
            routes = [b for b in block if '@app.route' in b and 'endpoint=' not in b]
            self.assertTrue(routes, name + ': an unstamped @app.route must sit in the def\'s decorator block')


if __name__ == '__main__':
    unittest.main()
