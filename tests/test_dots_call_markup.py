#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dots-3 ruft Werkzeuge in eigenem Format auf (<dots_function_call><invoke …>).
Erkannt wird der Aufruf; rohes Markup erreicht den Nutzer nie (Meldung 2026-10-31).

Aufruf: python3 tests/test_dots_call_markup.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import tool_loop, tool_registry

# Echte Antworten von dots-3 aus dem Live-Test (gekürzt).
ARG_KEY = (
    '<dots_function_call>\n<invoke name<invoke name="web_search">\n'
    '<bf6b79289bf74543a6c1147d4a6be366</bf6b79289bf74543a6c1147d4a6be366>\n'
    '<arg_key>query</arg_key>\n<arg_value>Betriebsanweisung Leiter Tritte</arg_value>\n'
    '</invoke>\n</dots_function_call>'
)
WEB_FETCH = (
    '<dots_function_call>:\n<dots_function_call>\n<invoke name="WebFetch">\n'
    '<parameter name="url">https://example.com/ba.pdf</parameter>\n'
    '<parameter name="goal">Volltext</parameter>\n</invoke>\n</dots_function_call>'
)
JSON_BODY = (
    '<dots_function_call>\n<invoke name="WebSearch">\n'
    '<{"query": "Betriebsanweisung Leiter PDF", "source": "both", "count": 5}>\n'
    '</invoke>\n</dots_function_call>'
)
FETCH_URL = (
    '<dots_function_call>\n<invoke name="FetchUrl">\n'
    '<parameter name="url">https://example.com/ba.pdf</parameter>\n'
    '</invoke>\n</dots_function_call>'
)


def test_dots_calls_parse_to_our_tools():
    assert tool_registry.try_parse_tool_call(ARG_KEY) == (
        "WebSearch", {"query": "Betriebsanweisung Leiter Tritte"})
    name, args = tool_registry.try_parse_tool_call(WEB_FETCH)
    assert (name, args["url"]) == ("FetchUrl", "https://example.com/ba.pdf")
    assert tool_registry.try_parse_tool_call(JSON_BODY) == (
        "WebSearch", {"query": "Betriebsanweisung Leiter PDF", "source": "both", "count": 5})
    assert tool_registry.try_parse_tool_call(FETCH_URL) == (
        "FetchUrl", {"url": "https://example.com/ba.pdf"})


def test_json_call_missing_closing_brace():
    """dots-3 schließt bei langen Texten das äußere Objekt nicht (Live-Test 2026-11-01)."""
    raw = ('<dots_function_call>\n{"tool": "ChatDatei", "args": {"title": "BA Leitern", '
           '"format": "docx", "text": "# Betriebsanweisung\n\n*Firma und Datum ausfüllen.*"}')
    name, args = tool_registry.try_parse_tool_call(raw)
    assert name == "ChatDatei"
    assert args["text"].startswith("# Betriebsanweisung")
    assert tool_registry.try_parse_tool_call(raw + "\n</dots_function_call>")[0] == "ChatDatei"
    # Abgeschnitten mitten im Text bleibt unlesbar — kein halber Aufruf.
    assert tool_registry.try_parse_tool_call('{"tool": "ChatDatei", "args": {"text": "abgebr') is None


def test_markdown_escape_in_json_text():
    """dots-3 schreibt „\\-“ (Markdown) in den JSON-Text — ungültig, Inhalt ging verloren."""
    inner = ('{"title": "BA Leitern", "format": "docx", '
             '"text": "# BA\\n\\n## 1. Anwendungsbereich\\n\\- Leitern \\\\ Tritte"}')
    raw = '<dots_function_call>\n<invoke name="ChatDatei">\n' + inner + '\n</parameter>\n</invoke>\n</dots_function_call>'
    name, args = tool_registry.try_parse_tool_call(raw)
    assert name == "ChatDatei"
    assert args["text"] == "# BA\n\n## 1. Anwendungsbereich\n- Leitern \\ Tritte", args
    name, args = tool_registry.try_parse_tool_call('{"tool": "ChatDatei", "args": ' + inner + '}')
    assert args["text"].endswith("- Leitern \\ Tritte")


def test_unknown_invoke_name_stays_prose():
    assert tool_registry.try_parse_tool_call('Text <invoke name="Quatsch"> mehr Text') is None


def test_markup_never_visible():
    for raw in (ARG_KEY, WEB_FETCH, JSON_BODY, FETCH_URL):
        assert tool_loop._public_text(raw) == ""
    out = tool_loop._public_text("Treffer: [A](https://a.de)\n" + FETCH_URL)
    assert out == "Treffer: [A](https://a.de)"
    assert tool_loop._public_text("3 < 5 und <b>fett</b>") == "3 < 5 und <b>fett</b>"


def test_run_never_answers_with_markup():
    """Modell schickt jede Runde nur Aufrufe — die Antwort enthält trotzdem kein Markup."""
    orig_llm = tool_loop._call_llm
    orig_local = tool_loop._is_local_provider
    orig_search = tool_loop.web.web_search
    orig_fetch = tool_loop.web.fetch_tinyfish
    tool_loop._call_llm = lambda messages, **kw: FETCH_URL
    tool_loop._is_local_provider = lambda kind="agent": False
    tool_loop.web.web_search = lambda *a, **k: [
        {"title": "BA Leitern", "url": "https://example.com/ba.pdf", "snippet": "Vorlage"}]
    tool_loop.web.fetch_tinyfish = lambda *a, **k: {"content": "Betriebsanweisung Leitern"}
    try:
        res = tool_loop.run("ich suche eine Betriebsanweisung für Leitern", max_rounds=3,
                            vault_search=False)
    finally:
        tool_loop._call_llm = orig_llm
        tool_loop._is_local_provider = orig_local
        tool_loop.web.web_search = orig_search
        tool_loop.web.fetch_tinyfish = orig_fetch
    answer = res.get("answer") or ""
    assert answer.strip(), res
    assert "<invoke" not in answer and "dots_function_call" not in answer, answer


if __name__ == "__main__":
    test_dots_calls_parse_to_our_tools()
    test_json_call_missing_closing_brace()
    test_markdown_escape_in_json_text()
    test_unknown_invoke_name_stays_prose()
    test_markup_never_visible()
    test_run_never_answers_with_markup()
    print("ok")
