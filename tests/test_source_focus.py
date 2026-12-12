#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Quellen unter der Antwort = zitierte Belege (Testbericht 2026-12-12, V3/V7)."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import tool_loop, vault_tools

V = "/Sammlung A"


def _result(answer, web_files=None, vault_items=None, vault_files=None):
    return {
        "answer": answer,
        "trace": {"sources": {
            "web": {"count": len(web_files or []), "items": [f["url"] for f in web_files or []],
                    "files": list(web_files or [])},
            "vault": {"count": 4, "items": list(vault_items or []), "files": list(vault_files or [])},
        }},
    }


class FocusTests(unittest.TestCase):
    def setUp(self):
        p1 = mock.patch.object(vault_tools, "_bound_vault_names", return_value={"Sammlung A"})
        p2 = mock.patch.object(vault_tools, "_resolve_vault_path", side_effect=lambda p: "/abs" + p)
        p4 = mock.patch.object(tool_loop.os.path, "isfile", return_value=True)
        p3 = mock.patch.object(vault_tools, "canon_vault_path", side_effect=lambda p: p)
        for p in (p1, p2, p3, p4):
            p.start()
            self.addCleanup(p.stop)

    def test_web_list_only_cited_urls(self):
        r = _result(
            "Laut [TRGS 400](https://www.baua.de/t400?utm_source=x) gilt …",
            web_files=[{"url": "https://baua.de/t400", "title": "TRGS 400"},
                       {"url": "https://blog.example/a", "title": "Blog"}],
        )
        tool_loop._focus_sources(r)
        web = r["trace"]["sources"]["web"]
        self.assertEqual([f["url"] for f in web["files"]], ["https://baua.de/t400"])
        self.assertEqual(web["count"], 1)

    def test_web_list_kept_when_nothing_cited(self):
        files = [{"url": "https://baua.de/t400", "title": "TRGS 400"}]
        r = _result("Ohne Link.", web_files=files)
        tool_loop._focus_sources(r)
        self.assertEqual(r["trace"]["sources"]["web"]["files"], files)

    def test_vault_text_list_and_count_match(self):
        items = [f"{V}/Brandschutz/Ordnung.pdf", f"{V}/Brandschutz/Plan.pdf",
                 f"{V}/Umwelt/Immissionsschutz.md", f"{V}/Brandschutz/Alt.pdf"]
        answer = (f"Brandschutzordnung: {V}/Brandschutz/Ordnung.pdf. Dazu Plan.pdf "
                  f"und die Liste {V}/Brandschutz/Pruefliste.docx.")
        r = _result(answer, vault_items=items)
        tool_loop._focus_sources(r)
        vault = r["trace"]["sources"]["vault"]
        self.assertEqual(vault["items"], [f"{V}/Brandschutz/Ordnung.pdf",
                                          f"{V}/Brandschutz/Plan.pdf",
                                          f"{V}/Brandschutz/Pruefliste.docx"])
        self.assertEqual(vault["count"], 3)
        self.assertEqual(vault["files"][2]["kind"], "docx")

    def test_vault_count_is_unique_hits_when_nothing_cited(self):
        items = [f"{V}/a.pdf", f"{V}/b.pdf"]
        r = _result("Keine Datei genannt.", vault_items=items,
                    vault_files=[{"path": f"{V}/a.pdf", "title": "a.pdf"}])
        tool_loop._focus_sources(r)
        self.assertEqual(r["trace"]["sources"]["vault"]["count"], 2)

    def test_session_suffix_removed_from_titles(self):
        self.assertEqual(
            tool_loop._clean_title("Notfall.pdf;jsessionid=105E4DEF876C575DB0353AD8D7B87CDC.pdf"),
            "Notfall.pdf")
        self.assertEqual(
            tool_loop._clean_title("BekBS-1113.pdf_jsessionid=C54497D4CE915EFF.1_cid333.pdf"),
            "BekBS-1113.pdf")
        self.assertEqual(tool_loop._clean_title("Normal 2020.pdf"), "Normal 2020.pdf")


class RelevantWindowTests(unittest.TestCase):
    def test_window_contains_asked_section(self):
        from core import web

        text = ("Titel DGUV Information 205-003\n" + "Vorwort. " * 600
                + "Bestellung durch den Unternehmer, Qualifikation 64 Unterrichtseinheiten. "
                + "Anhang. " * 900)
        part, cut = web._relevant_window(text, "Bestellung Qualifikation Brandschutzbeauftragter", 4000)
        self.assertTrue(cut)
        self.assertIn("Bestellung durch den Unternehmer", part)
        self.assertTrue(part.startswith("Titel DGUV"))


if __name__ == "__main__":
    unittest.main()


class SessionPathTests(FocusTests.__bases__[0]):
    def setUp(self):
        FocusTests.setUp(self)

    def test_double_extension_path_is_one_file(self):
        p = f"{V}/Info/Notfall.pdf_jsessionid=105E4DEF.pdf"
        r = _result(f"Siehe {p} — Infoblätter.", vault_items=[p])
        tool_loop._focus_sources(r)
        self.assertEqual(r["trace"]["sources"]["vault"]["items"], [p])


class NamedSourceTests(unittest.TestCase):
    def test_sources_named_without_link_are_kept(self):
        r = _result(
            "Nach ASI 9.30 (BGN) und ASR A2.2 gilt … laut coredinate.de …",
            web_files=[
                {"url": "https://vorschriften.bgn-branchenwissen.de/asi/A9_30", "title": "ASI 9.30: Brandschutz"},
                {"url": "https://www.baua.de/asr-a2-2", "title": "ASR A2.2 Maßnahmen gegen Brände"},
                {"url": "https://coredinate.de/checkliste", "title": "Checkliste"},
                {"url": "https://portal.example/arbeitshilfen", "title": "Arbeitshilfen"},
            ],
        )
        tool_loop._focus_sources(r)
        urls = [f["url"] for f in r["trace"]["sources"]["web"]["files"]]
        self.assertEqual(len(urls), 3)
        self.assertNotIn("https://portal.example/arbeitshilfen", urls)


class InlineTextTests(unittest.TestCase):
    """V9: Exa-Volltext wiederverwenden statt die Seite erneut abzurufen."""

    def test_inline_text_skips_fetch_and_is_stripped(self):
        from core import web
        rows = [{"title": "A", "url": "https://a.de/x", "_text": "Kopf " + "Brandschutz " * 400},
                {"title": "B", "url": "https://b.de/y"}]
        with mock.patch.object(web, "fetch_tinyfish", return_value="B-Text") as f:
            out = web._attach_contents(rows, 2, "Brandschutz")
        f.assert_called_once()  # nur B wird abgerufen
        self.assertTrue(all("_text" not in r for r in out))
        self.assertIn("Brandschutz", out[0]["text"])
        self.assertEqual(out[1]["text"], "B-Text")

    def test_dedupe_keeps_inline_text_of_duplicate(self):
        from core import web
        rows = [{"title": "T", "url": "https://www.a.de/x"},
                {"title": "E", "url": "https://a.de/x", "_text": "voll"}]
        out = web._dedupe_rows(rows)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["_text"], "voll")
