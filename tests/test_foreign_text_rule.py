# -*- coding: utf-8 -*-
"""Webseiten, Mails und Notizen sind Daten: Die Regel steht in jedem Prompt,
der fremde Texte zu sehen bekommt. Kein Netzwerk."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import agent, code_loop, config, swarm, tool_loop, web_surface

RULE = config.FOREIGN_TEXT_RULE


class ForeignTextRuleTests(unittest.TestCase):
    def test_names_web_and_mail(self):
        for word in ("Webseiten", "Suchtreffer", "Mails", "Notizen", "Dokumente"):
            self.assertIn(word, RULE)

    def test_agent_prompt_on_desk_and_web(self):
        for surface in ("desk", "web"):
            with web_surface.activate(surface):
                self.assertIn(RULE, tool_loop._role(), surface)

    def test_other_prompts(self):
        self.assertIn(RULE, agent.SYSTEM_PROMPT)
        self.assertIn(RULE, code_loop.code_role())
        self.assertIn(RULE, tool_loop._LOCAL_ANSWER_SYSTEM)

    def test_swarm_report_prompt(self):
        prompts = []

        def chat(system, user):
            prompts.append(system)
            return '{"queries": ["leiter prüfung"]}'

        swarm.run_swarm(
            "Leitern", chat_fn=chat,
            search_fn=lambda q, n: [{"title": "T", "url": "https://example.org", "snippet": "S"}],
        )
        self.assertIn(RULE, prompts[-1])


if __name__ == "__main__":
    unittest.main()
