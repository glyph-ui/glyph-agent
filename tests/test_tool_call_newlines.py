#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tool-Aufruf mit echten Zeilenumbrüchen im String (dots-3) wird erkannt, nicht als Antwort ausgegeben.

Aufruf: python3 tests/test_tool_call_newlines.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import tool_registry


def test_raw_newlines_in_string_value():
    text = (
        '<dots_function_call> {"tool": "ChatDatei", "args": {"title": "BA Leitern", '
        '"format": "docx", "text": "# Betriebsanweisung\n\n## 1. Anwendungsbereich\n- Leitern"}}'
    )
    parsed = tool_registry.try_parse_tool_call(text)
    assert parsed is not None, "Aufruf mit Zeilenumbrüchen nicht erkannt"
    name, args = parsed
    assert name == "ChatDatei"
    assert args["text"].startswith("# Betriebsanweisung\n\n")


def test_plain_prose_is_no_tool_call():
    assert tool_registry.try_parse_tool_call("Laut DGUV {siehe Abschnitt 3} gilt …") is None


def _excluded_tools_for(message):
    from core import tool_loop
    seen = {}
    orig_schema = tool_registry.tool_schema_prompt
    orig_llm = tool_loop._call_llm
    orig_local = tool_loop._is_local_provider
    orig_search = tool_loop.web.web_search

    def schema(exclude=None):
        seen.setdefault("exclude", list(exclude or []))
        return orig_schema(exclude=exclude)

    def llm(messages, **kw):
        seen.setdefault("system", next((m["content"] for m in messages if m.get("role") == "system"), ""))
        seen.setdefault("extra", kw.get("extra_system") or "")
        seen.setdefault("last_user", next((m["content"] for m in reversed(messages) if m.get("role") == "user"), ""))
        return "Antwort aus den Treffern mit Quelle [DGUV](https://example.com/dguv), ausreichend lang für eine Endfassung."

    tool_registry.tool_schema_prompt = schema
    tool_loop._call_llm = llm
    tool_loop._is_local_provider = lambda kind="agent": False
    tool_loop.web.web_search = lambda *a, **k: [{"title": "DGUV", "url": "https://example.com/dguv", "snippet": "x"}]
    try:
        tool_loop.run(message, max_rounds=2, vault_search=False)
    finally:
        tool_registry.tool_schema_prompt = orig_schema
        tool_loop._call_llm = orig_llm
        tool_loop._is_local_provider = orig_local
        tool_loop.web.web_search = orig_search
    return seen


def test_search_does_not_offer_chatdatei():
    seen = _excluded_tools_for("ich suche eine Betriebsanweisung für Leitern und Tritte")
    assert "ChatDatei" in seen["exclude"]
    assert "DATEI IM CHAT" not in seen["system"]


def test_create_still_offers_chatdatei():
    seen = _excluded_tools_for("Betriebsanweisung erstellen für Leitern und Tritte")
    assert "ChatDatei" not in seen["exclude"]
    assert "DATEI IM CHAT" in seen["system"]
    assert "TREFFERLISTE" not in seen["extra"]


def test_find_request_answers_with_hit_list_only():
    seen = _excluded_tools_for("ich suche eine Betriebsanweisung für Leiter und Tritte")
    assert "TREFFERLISTE" in seen["extra"]
    # Die Vault-Regel „Inhalt wiedergeben" würde die Trefferliste überstimmen.
    assert "deren Inhalt wiedergeben" not in seen["extra"]
    # Antwortform steht direkt hinter den Treffern, nicht nur im System-Prompt.
    assert "Antwortform:" in seen["last_user"]


def test_fact_question_keeps_normal_answer():
    seen = _excluded_tools_for("Wie oft müssen Leitern geprüft werden?")
    assert "TREFFERLISTE" not in seen["extra"]
    assert "deren Inhalt wiedergeben" in seen["extra"]
    assert "Antwortform:" not in seen["last_user"]


def test_find_intent():
    from core import tool_loop
    assert tool_loop._is_find_request("wo finde ich die DGUV 208-016")
    assert tool_loop._is_find_request("gibt es eine Vorlage für Leitern")
    assert not tool_loop._is_find_request("gibt es eine Frist für die Leiterprüfung")


if __name__ == "__main__":
    test_raw_newlines_in_string_value()
    test_plain_prose_is_no_tool_call()
    test_search_does_not_offer_chatdatei()
    test_create_still_offers_chatdatei()
    test_find_request_answers_with_hit_list_only()
    test_fact_question_keeps_normal_answer()
    test_find_intent()
    print("ok")
