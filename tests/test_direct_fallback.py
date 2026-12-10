#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tests: „Fallback aktiv“ nur, wenn wirklich das Ersatzmodell geantwortet hat.

Ein Hauptmodell über OpenRouter (kostenlose Modelle) lief als Hop
„openrouter“ und galt dadurch als Fallback — bei jeder Antwort. Auch
model_name nannte dann das Ersatzmodell.

Kein Netzwerk: _chat_completion wird ersetzt.
"""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import tool_loop
from core.providers.direct import DirectProvider

PRIMARY = "meta/muse-ember-1.1:free"
FALLBACK = "nvidia/nemotron-3.5-super-vl:free"


def _provider(fail_primary=False):
    p = DirectProvider(
        url="https://api.example.invalid",
        model=PRIMARY,
        api_key="direct-test",
        fallback_model=FALLBACK,
    )
    p._or_key = "or-test"
    calls = []

    def fake(messages, temperature, timeout=None, model=None, url=None, api_key=None):
        calls.append(model)
        if fail_primary and model == PRIMARY:
            raise RuntimeError("Hauptmodell nicht erreichbar")
        return f"Antwort von {model}"

    p._chat_completion = fake
    return p, calls


class DirectFallbackTests(unittest.TestCase):
    def test_before_any_call_shows_both_models(self):
        p, _ = _provider()
        self.assertIsNone(p.used_fallback)
        self.assertEqual(p.model_name, f"{PRIMARY} → {FALLBACK}")

    def test_primary_via_openrouter_is_not_fallback(self):
        p, calls = _provider()
        text = p._with_free_fallback([{"role": "user", "content": "hi"}], 0.2)
        self.assertEqual(text, f"Antwort von {PRIMARY}")
        self.assertEqual(calls, [PRIMARY])
        self.assertEqual(p.last_used, "openrouter")
        self.assertIs(p.used_fallback, False)
        self.assertEqual(p.model_name, PRIMARY)

    def test_failed_primary_uses_fallback(self):
        p, calls = _provider(fail_primary=True)
        text = p._with_free_fallback([{"role": "user", "content": "hi"}], 0.2)
        self.assertEqual(text, f"Antwort von {FALLBACK}")
        self.assertEqual(calls, [PRIMARY, FALLBACK])
        self.assertIs(p.used_fallback, True)
        self.assertEqual(p.model_name, FALLBACK)

    def test_trace_flags_only_real_fallback(self):
        p, _ = _provider()
        p._with_free_fallback([{"role": "user", "content": "hi"}], 0.2)
        with patch("core.llm.get_provider", return_value=p):
            trace = tool_loop._build_trace([], [])
        self.assertFalse(trace["fallback_used"])
        self.assertEqual(trace["model"], PRIMARY)

        p2, _ = _provider(fail_primary=True)
        p2._with_free_fallback([{"role": "user", "content": "hi"}], 0.2)
        with patch("core.llm.get_provider", return_value=p2):
            trace2 = tool_loop._build_trace([], [])
        self.assertTrue(trace2["fallback_used"])
        self.assertEqual(trace2["model"], FALLBACK)


if __name__ == "__main__":
    unittest.main()
