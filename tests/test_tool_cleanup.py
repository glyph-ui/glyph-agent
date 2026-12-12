#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tests: Aufräumen der Werkzeuglisten (2026-12-12).

Tote (Programm fehlt), Aliase und ungenutzte Werkzeuge stehen nicht mehr im
Prompt, bleiben aber ausführbar — alte Jobs mit Alias-Namen laufen weiter.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import tool_registry, web_surface

HIDDEN_AGENT = (
    "MailList", "MailRead", "MessageSend", "ObsidianOpen",
    "VaultRecall", "VaultSearch", "WikiSearch", "WikiGet", "WikiApply",
    "RecallAsOf", "RecallChangedSince", "Summarize", "ProposeEdit", "DeepResearch",
)
KEPT_AGENT = (
    "VaultFind", "ListVaultDir", "ReadNote", "ReadPdf", "ReadDoc", "WebSearch",
    "FetchUrl", "BrowseUrl", "ExtractUrl", "CreateNote", "ApplyEdit", "ChatDatei",
    "WikiStatus", "FileHash",
)


def _listed(prompt):
    """Werkzeugnamen am Zeilenanfang der Schema-Liste."""
    return {
        line[2:].split("(", 1)[0]
        for line in prompt.splitlines()
        if line.startswith("- ")
    }


class ToolCleanupTests(unittest.TestCase):
    def test_agent_prompt_lists_only_kept_tools(self):
        with web_surface.activate("desk"):
            listed = _listed(tool_registry.tool_schema_prompt("agent"))
        for name in HIDDEN_AGENT:
            self.assertNotIn(name, listed, name)
        for name in KEPT_AGENT:
            self.assertIn(name, listed, name)
        self.assertEqual(listed, set(KEPT_AGENT))

    def test_code_and_tick_hide_only_mail(self):
        for mode in ("code", "tick"):
            listed = _listed(tool_registry.tool_schema_prompt(mode))
            self.assertNotIn("MailList", listed, mode)
            self.assertNotIn("MailRead", listed, mode)
            for name in ("ReadFile", "WriteFile", "RunCommand", "ReadMemory",
                         "RoutineJobWrite", "VaultWrite", "TaskFinish", "WikiGet"):
                self.assertIn(name, listed, f"{mode}: {name}")

    def test_hidden_tools_stay_executable(self):
        # WikiGet ist ein Alias für ReadNote — der Name wird weiter erkannt.
        with web_surface.activate("desk"):
            out = tool_registry.execute("WikiGet", {"path": "gibt-es-nicht/xyz.md"})
        self.assertNotIn("Unbekanntes Tool", str(out.get("error") or ""))

    def test_hidden_tools_still_registered(self):
        tmap = tool_registry.tool_map("agent")
        for name in HIDDEN_AGENT:
            self.assertIn(name, tmap, name)


if __name__ == "__main__":
    unittest.main()
