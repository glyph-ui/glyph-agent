# -*- coding: utf-8 -*-
"""Web-Fläche: web-scope.json lesen, insbesondere explizit leere Listen."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import web_surface


class LoadScopeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._env = mock.patch.dict(os.environ, {"GLYPH_UI_STATE_DIR": self.tmp.name})
        self._env.start()
        self.scope_path = os.path.join(self.tmp.name, "web-scope.json")

    def tearDown(self):
        self._env.stop()
        self.tmp.cleanup()

    def _write(self, payload):
        with open(self.scope_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)

    def test_missing_file_uses_defaults(self):
        got = web_surface.load_scope()
        self.assertEqual(got["vaults"], list(web_surface.DEFAULT_SCOPE["vaults"]))
        self.assertEqual(got["denyPaths"], list(web_surface.DEFAULT_SCOPE["denyPaths"]))

    def test_missing_keys_use_defaults(self):
        self._write({})
        got = web_surface.load_scope()
        self.assertEqual(got["vaults"], list(web_surface.DEFAULT_SCOPE["vaults"]))
        self.assertEqual(got["denyPaths"], list(web_surface.DEFAULT_SCOPE["denyPaths"]))

    def test_explicit_empty_vaults_are_respected(self):
        self._write({"vaults": [], "denyPaths": ["Kunden"]})
        got = web_surface.load_scope()
        self.assertEqual(got["vaults"], [])
        self.assertEqual(got["denyPaths"], ["Kunden"])

    def test_explicit_empty_deny_paths_are_respected(self):
        self._write({"vaults": ["Wissen"], "denyPaths": []})
        got = web_surface.load_scope()
        self.assertEqual(got["vaults"], ["Wissen"])
        self.assertEqual(got["denyPaths"], [])

    def test_both_empty_lists_are_respected(self):
        self._write({"vaults": [], "denyPaths": []})
        got = web_surface.load_scope()
        self.assertEqual(got["vaults"], [])
        self.assertEqual(got["denyPaths"], [])

    def test_populated_lists_are_kept(self):
        self._write({"vaults": ["Wissen", "  QM  "], "denyPaths": ["Kunden", ""]})
        got = web_surface.load_scope()
        self.assertEqual(got["vaults"], ["Wissen", "QM"])
        self.assertEqual(got["denyPaths"], ["Kunden"])

    def test_non_list_values_fall_back_to_defaults(self):
        self._write({"vaults": "Wissen", "denyPaths": None})
        got = web_surface.load_scope()
        self.assertEqual(got["vaults"], list(web_surface.DEFAULT_SCOPE["vaults"]))
        self.assertEqual(got["denyPaths"], list(web_surface.DEFAULT_SCOPE["denyPaths"]))

    def test_empty_vaults_deny_all_paths(self):
        self._write({"vaults": [], "denyPaths": []})
        with mock.patch.object(web_surface, "vault_names", return_value={"Wissen"}):
            self.assertFalse(web_surface.path_allowed("Wissen/Normen/a.pdf"))


if __name__ == "__main__":
    unittest.main()
