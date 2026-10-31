#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Ein Modell-Aufruf nach dem Precheck; zweiter Aufruf nur bei Zwischenprosa.

Aufruf: python3 tests/test_one_call.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import tool_loop

ORIG_CALL_LLM = tool_loop._call_llm
ORIG_IS_LOCAL = tool_loop._is_local_provider

FINAL = (
    "Leitern und Tritte prüft eine zur Prüfung befähigte Person wiederkehrend; "
    "die Frist legt der Arbeitgeber in der Gefährdungsbeurteilung fest. Quelle: [1]."
)


def _web_hits(query, count=5, source="both", include_domains=None):
    return [{"title": "DGUV I 208-016", "url": "https://example.com/leitern",
             "snippet": "Prüfung durch befähigte Person"}]


def _setup(llm):
    tool_loop.web.web_search = _web_hits
    tool_loop._is_local_provider = lambda kind="agent": False
    tool_loop._call_llm = llm


def test_prose_after_precheck_is_final_with_one_call():
    seen = []

    def llm(messages, extra_system=None, images=None, web_only=False, allow_web=True):
        seen.append(extra_system or "")
        return FINAL

    _setup(llm)
    res = tool_loop.run("Wie oft müssen Leitern geprüft werden?", max_rounds=3, vault_search=False)
    assert res["ok"] is True
    assert len(seen) == 1, f"erwartet 1 Aufruf, waren {len(seen)}"
    assert "NUR belegen" in seen[0], "Belegregeln fehlen im ersten Aufruf"
    assert res["answer"].strip() == FINAL


def test_stub_reply_gets_second_call():
    seen = []

    def llm(messages, extra_system=None, images=None, web_only=False, allow_web=True):
        seen.append(extra_system or "")
        return "Ich prüfe das." if len(seen) == 1 else FINAL

    _setup(llm)
    res = tool_loop.run("Wie oft müssen Leitern geprüft werden?", max_rounds=3, vault_search=False)
    assert res["ok"] is True
    assert len(seen) == 2, f"erwartet 2 Aufrufe, waren {len(seen)}"
    assert res["answer"].strip() == FINAL


def test_call_llm_keeps_run_system_prompt():
    captured = {}

    def chat(system, user, temperature=0.3, **kw):
        captured["system"] = system
        return "ok"

    tool_loop._is_local_provider = lambda kind="agent": False
    old_chat = tool_loop.llm.chat
    tool_loop.llm.chat = chat
    try:
        ORIG_CALL_LLM([
            {"role": "system", "content": "MARKER-RUN-SYSTEM"},
            {"role": "user", "content": "Frage"},
        ], extra_system="MARKER-EXTRA")
    finally:
        tool_loop.llm.chat = old_chat
    assert captured["system"].startswith("MARKER-RUN-SYSTEM"), captured["system"][:80]
    assert captured["system"].rstrip().endswith("MARKER-EXTRA")


if __name__ == "__main__":
    try:
        test_prose_after_precheck_is_final_with_one_call()
        test_stub_reply_gets_second_call()
        test_call_llm_keeps_run_system_prompt()
    finally:
        tool_loop._call_llm = ORIG_CALL_LLM
        tool_loop._is_local_provider = ORIG_IS_LOCAL
    print("ok")
