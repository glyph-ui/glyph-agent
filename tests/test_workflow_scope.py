# -*- coding: utf-8 -*-
"""Workflow-Anbindungen: eigene Ordner, Dienste und Modell je °_Agent-Workflow."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest import mock

from core import bind_store, config, workflow_scope


class WorkflowScopeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self.va = os.path.realpath(os.path.join(self.root, "vault-a"))
        self.vb = os.path.realpath(os.path.join(self.root, "vault-b"))
        os.makedirs(self.va)
        os.makedirs(self.vb)
        import core.vaults_registry as vr
        import core.workspaces_registry as wr

        self.vr, self.wr = vr, wr
        self._saved = (vr.GLYPH_DIR, vr.USER_STORE, vr.DEFAULTS_STORE, wr.GLYPH_DIR, wr.USER_STORE)
        wr.GLYPH_DIR = self.root
        wr.USER_STORE = os.path.join(self.root, "workspaces.json")
        with open(wr.USER_STORE, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "workspaces": []}, f)
        vr.GLYPH_DIR = self.root
        vr.USER_STORE = os.path.join(self.root, "vaults.json")
        vr.DEFAULTS_STORE = os.path.join(self.root, "vaults.defaults.json")
        bind_store._mtime_cache.clear()
        with open(vr.USER_STORE, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "vaults": []}, f)
        self._env = mock.patch.dict(
            os.environ, {"GLYPH_WORKFLOWS_FILE": os.path.join(self.root, "workflows.json")}
        )
        self._env.start()
        # a: °_Agent rw, Search r · b: nur Swarm privat
        self.a = vr.attach(self.va, mode="rw")["vault"]["id"]
        vr.update_vault(self.a, {"heads": {"search": "r"}})
        self.b = vr.attach(self.vb, mode="r")["vault"]["id"]
        vr.update_vault(self.b, {"heads": {"agent": "unbound", "swarm": "private"}})
        config.reload_vault_paths()

    def tearDown(self):
        self._env.stop()
        (self.vr.GLYPH_DIR, self.vr.USER_STORE, self.vr.DEFAULTS_STORE,
         self.wr.GLYPH_DIR, self.wr.USER_STORE) = self._saved
        bind_store._mtime_cache.clear()
        config.reload_vault_paths()
        self._tmp.cleanup()

    def test_new_folders_start_unbound_for_workflows(self):
        heads = bind_store.default_heads("agent", "rw")
        for h in ("search", "write", "swarm"):
            self.assertEqual(heads[h], "unbound")

    def test_paths_follow_running_workflow(self):
        self.assertEqual(config.VAULT_PATHS, [self.va])
        with workflow_scope.activate("search"):
            self.assertEqual(config.VAULT_PATHS, [self.va])
            self.assertEqual(self.vr.writable_paths(), [])  # Search nur Lesen
        with workflow_scope.activate("write"):
            self.assertEqual(config.VAULT_PATHS, [])
            self.assertFalse(workflow_scope.has_folders())
        with workflow_scope.activate("swarm"):
            self.assertEqual(config.VAULT_PATHS, [self.vb])
            self.assertEqual(self.vr.private_paths(), [self.vb])
        with workflow_scope.activate("vault"):
            self.assertEqual(config.VAULT_PATHS, [self.va])
            self.assertEqual(self.vr.writable_paths(), [self.va])

    def test_denied_outside_bound_folders(self):
        from core import web_surface

        inside_a = os.path.join(self.va, "note.md")
        with workflow_scope.activate("write"):
            self.assertTrue(web_surface.denied(inside_a))
        with workflow_scope.activate("search"):
            self.assertFalse(web_surface.denied(inside_a))
            self.assertTrue(web_surface.denied(os.path.join(self.vb, "x.md")))
        with workflow_scope.activate("vault"):
            self.assertFalse(web_surface.denied(os.path.join(self.vb, "x.md")))
        self.assertFalse(web_surface.denied(inside_a))

    def test_services_and_model(self):
        self.assertEqual(workflow_scope.load()["search"]["services"], ["exa", "tinyfish"])
        self.assertEqual(workflow_scope.load()["write"]["services"], [])
        workflow_scope.update("search", {"services": ["tinyfish"], "model": "x/y"})
        with workflow_scope.activate("search"):
            self.assertEqual(workflow_scope.web_source("both"), "tinyfish")
            self.assertIsNone(workflow_scope.web_source("exa"))
            self.assertEqual(workflow_scope.model(), "x/y")
        with workflow_scope.activate("write"):
            self.assertIsNone(workflow_scope.web_source("both"))
            self.assertTrue(workflow_scope.web_off())
            self.assertEqual(workflow_scope.model(), "")
        # Ohne Workflow (Jobs): wie bisher beide Dienste, kein eigenes Modell.
        self.assertEqual(workflow_scope.web_source("both"), "both")
        self.assertFalse(workflow_scope.web_off())
        with self.assertRaises(ValueError):
            workflow_scope.update("vault", {"services": ["exa"]})
        with self.assertRaises(ValueError):
            workflow_scope.update("grok", {"model": "x"})

    def test_web_search_respects_services(self):
        from core import web

        with workflow_scope.activate("write"), mock.patch.object(web, "_search_ranked") as ranked:
            self.assertEqual(web.web_search("abc"), [])
            ranked.assert_not_called()

    def test_server_maps_payload_to_workflow(self):
        import server

        self.assertEqual(server._workflow_of({"swarm": True}), "swarm")
        self.assertEqual(server._workflow_of({"write": True}), "write")
        self.assertEqual(server._workflow_of({"vault_search": True}), "vault")
        self.assertEqual(server._workflow_of({"vault_search": False}), "search")
        self.assertEqual(server._workflow_of({}), "")


if __name__ == "__main__":
    unittest.main()
