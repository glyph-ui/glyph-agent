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


class NameHitTests(unittest.TestCase):
    """Namens-Treffer ohne Textauszug galten als „auszug“ (Nachtest 2026-12-23)."""

    def _trace(self, rows):
        return tool_loop._build_sources_trace([{"tool": "VaultFind", "result": {"ok": True, "result": {
            "selected": len(rows), "sources": [r["path"] for r in rows], "results": rows}}}])

    def test_selected_hit_without_text_is_name_only(self):
        result = {"answer": "Nichts genannt.", "trace": {"sources": self._trace([
            {"path": "/V/a.pdf", "text": "Auszug"},
            {"path": "/V/b.docx", "text": ""},
            {"path": "/V/c.pdf", "text": "Namens-Treffer: …", "source": "name_match"},
        ])}}
        with mock.patch.object(tool_loop, "_is_vault_dir", return_value=False):
            tool_loop._focus_sources(result)
        vault = result["trace"]["sources"]["vault"]
        self.assertEqual({f["path"]: f["treffer"] for f in vault["files"]},
                         {"/V/a.pdf": "auszug", "/V/b.docx": "name", "/V/c.pdf": "name"})
        self.assertEqual(vault["count"], 3)

    def test_uncited_folders_do_not_count(self):
        result = {"answer": "Nichts genannt.", "trace": {"sources": self._trace([
            {"path": "/V/Ordner", "text": ""}, {"path": "/V/a.pdf", "text": "x"}])}}
        with mock.patch.object(tool_loop, "_is_vault_dir", side_effect=lambda p: p.endswith("Ordner")):
            tool_loop._focus_sources(result)
        vault = result["trace"]["sources"]["vault"]
        self.assertEqual((vault["count"], vault["items"], len(vault["files"])), (1, ["/V/a.pdf"], 1))


class ContinueCutAnswerTests(unittest.TestCase):
    def _run(self, replies):
        from core.providers import openrouter as orp
        seen, queue = [], list(replies)

        def ask(msgs):
            seen.append(msgs)
            text, orp._FINISH.value = queue.pop(0)
            if isinstance(text, Exception):
                raise text
            return text

        out = tool_loop._continue_if_cut(ask, [{"role": "user", "content": "F"}])
        return out, len(seen), orp.last_finish()

    def test_rest_is_fetched_once(self):
        out, n, fin = self._run([("Satz eins. Satz zwei bricht", "length"),
                                 ("Satz zwei ganz.\n\n**Stand**\n2026", "stop")])
        self.assertEqual(out, "Satz eins. Satz zwei ganz.\n\n**Stand**\n2026")
        self.assertEqual((n, fin), (2, "stop"))

    def test_list_continues_on_new_line_without_repeat(self):
        out, _, _ = self._run([("**A**\n- Punkt eins.\n- Pun", "length"), ("- Punkt zwei.", "stop")])
        self.assertEqual(out, "**A**\n- Punkt eins.\n- Punkt zwei.")
        out, _, _ = self._run([("**A**\n- Punkt eins ist lang.\n- P", "length"),
                               ("- Punkt eins ist lang.\n- Zwei.", "stop")])
        self.assertEqual(out, "**A**\n- Punkt eins ist lang.\n- Zwei.")

    def test_complete_or_tool_answers_stay_untouched(self):
        self.assertEqual(self._run([("Fertig.", "stop")])[:2], ("Fertig.", 1))
        self.assertEqual(self._run([('{"name": "WebSearch", "arg', "length")])[1], 1)

    def test_failed_continuation_keeps_cut_marker(self):
        out, _, fin = self._run([("Eins. Zwei bri", "length"), (RuntimeError("x"), "")])
        self.assertEqual((out, fin), ("Eins. Zwei bri", "length"))


class HitMarkTests(unittest.TestCase):
    def test_partial_name_match_is_side_hit_and_last(self):
        from core import vault_preview as vp
        hits = [{"kind": "file", "path": "/V/Checkliste QM.xlsx"},
                {"kind": "file", "path": "/V/Checkliste Brandschutz.pdf"},
                {"kind": "file", "path": "/V/x.md", "excerpt": "Brandschutz im Betrieb"},
                {"kind": "folder", "path": "/V/Brandschutz"}]
        with mock.patch.object(vp, "_disk_id", side_effect=lambda p: p):
            out = vp._mark_hits("Checkliste Brandschutz", hits, {"/V/x.md"})
            self.assertEqual(out[0]["path"], "/V/Checkliste Brandschutz.pdf")
            self.assertEqual(out[1]["treffer"], "inhalt")
            self.assertTrue(out[-1]["neben"])
            one = vp._mark_hits("Welche Unterlagen gibt es zum Brandschutz?", hits[3:], set())
            self.assertFalse(one[0]["neben"])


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


class RetestPunkt3Und4Tests(unittest.TestCase):
    """Retest 2026-12-12: offene Klammer am Ende, Primärquelle nur im Text,
    Trefferart der Vault-Knöpfe."""

    def test_dangling_link_is_trimmed(self):
        t = tool_loop._trim_dangling_link
        self.assertEqual(t("**Stand**\nTRGS 400 ["), "**Stand**\nTRGS 400")
        self.assertEqual(t("Siehe [BAuA](https://www.baua.de/x"), "Siehe BAuA")
        self.assertEqual(t("ok [a](https://b.de/c)"), "ok [a](https://b.de/c)")
        self.assertEqual(t("Liste [1] fertig"), "Liste [1] fertig")
        self.assertEqual(tool_loop._public_text("Antwort [<tool_call>{}"), "Antwort")

    def test_primary_inline_link_joins_sources(self):
        result = {
            "answer": "Pflicht nach [§ 6 GefStoffV](https://www.gesetze-im-internet.de/gefstoffv_2010/__6.html), "
                      "Details [TRGS 400](https://www.baua.de/TRGS-400), "
                      "[Blog](https://blog.example/x).",
            "trace": {"sources": {"web": {"count": 1, "items": ["https://www.baua.de/TRGS-400"],
                      "files": [{"url": "https://www.baua.de/TRGS-400", "title": "TRGS 400"}]}}},
        }
        with mock.patch.object(tool_loop, "_url_reachable", return_value=True):
            tool_loop._focus_sources(result)
        web = result["trace"]["sources"]["web"]
        self.assertEqual(web["items"], [
            "https://www.baua.de/TRGS-400",
            "https://www.gesetze-im-internet.de/gefstoffv_2010/__6.html",
        ])
        self.assertEqual(web["count"], 2)

    def test_unreachable_inline_link_stays_out(self):
        result = {
            "answer": "Nach [§ 6 GefStoffV](https://www.gesetze-im-internet.de/geffstoffv_2010/__6.html) "
                      "und [TRGS 400](https://www.baua.de/TRGS-400).",
            "trace": {"sources": {"web": {"count": 1, "items": ["https://www.baua.de/TRGS-400"],
                      "files": [{"url": "https://www.baua.de/TRGS-400", "title": "TRGS 400"}]}}},
        }
        with mock.patch.object(tool_loop, "_url_reachable", return_value=False):
            tool_loop._focus_sources(result)
        self.assertEqual(result["trace"]["sources"]["web"]["items"], ["https://www.baua.de/TRGS-400"])
        self.assertEqual(result["answer"],
                         "Nach § 6 GefStoffV und [TRGS 400](https://www.baua.de/TRGS-400).")

    def test_vault_hits_get_kind(self):
        vault = {
            "files": [
                {"path": "/V/a.pdf", "full_text": True},
                {"path": "/V/b.md"},
                {"path": "/V/c.pdf"},
            ],
            "excerpts": ["/V/b.md"],
        }
        tool_loop._tag_vault_hits(vault)
        self.assertEqual([f["treffer"] for f in vault["files"]], ["gelesen", "auszug", "name"])
        self.assertNotIn("excerpts", vault)


class FolderChipTests(unittest.TestCase):
    def test_cited_folder_is_no_chip(self):
        result = {
            "answer": "- /V/Brandschutz/\n- /V/Brandschutz/a.pdf",
            "trace": {"sources": {"vault": {"items": ["/V/Brandschutz", "/V/Brandschutz/a.pdf"],
                                            "files": []}}},
        }
        with mock.patch.object(tool_loop, "_cited_vault_paths",
                               return_value=["/V/Brandschutz", "/V/Brandschutz/a.pdf"]), \
             mock.patch.object(tool_loop, "_is_vault_dir", side_effect=lambda p: not p.endswith(".pdf")):
            tool_loop._focus_sources(result)
        vault = result["trace"]["sources"]["vault"]
        self.assertEqual(vault["items"], ["/V/Brandschutz/a.pdf"])
        self.assertEqual(vault["count"], 1)


class TruncatedTailTests(unittest.TestCase):
    def test_half_sentence_is_dropped(self):
        t = tool_loop._trim_incomplete_tail
        self.assertEqual(t("**Ausnahmen**\n- Ein Jahr üblich.\n- In Betrieben nennt"),
                         "**Ausnahmen**\n- Ein Jahr üblich.")
        self.assertEqual(t("Satz eins. Satz zwei bricht ab"), "Satz eins.")
        self.assertEqual(t("Fertig."), "Fertig.")

    def test_run_trims_only_on_length(self):
        from core.providers import openrouter as orp

        def fake_core(*a, **k):
            orp._FINISH.value = "length"
            return {"answer": "Gut.\n- Halb", "trace": {}}

        with mock.patch.object(tool_loop, "_run_core", side_effect=fake_core):
            self.assertEqual(tool_loop.run("x")["answer"], "Gut.")

        def fake_stop(*a, **k):
            orp._FINISH.value = "stop"
            return {"answer": "Gut.\n- Stichpunkt ohne Punkt", "trace": {}}

        with mock.patch.object(tool_loop, "_run_core", side_effect=fake_stop):
            self.assertEqual(tool_loop.run("x")["answer"], "Gut.\n- Stichpunkt ohne Punkt")


class FocusRuleSearchTests(unittest.TestCase):
    def test_rule_text_is_attached_for_everyday_question(self):
        from core import web
        rule = "Kopf " * 400 + "Ausstattung " * 1500 + (
            "7.4.2 Instandhaltung: Feuerlöscher alle zwei Jahre. Lässt der Hersteller "
            "längere Fristen zu, können diese herangezogen werden. ") + "Anhang " * 1500

        def exa(q, count=5, include_domains=None):
            if include_domains == ["baua.de"]:
                self.assertIn("ASR A2.2", q)
                return [{"title": "ASR A2.2 Maßnahmen gegen Brände",
                         "url": "https://www.baua.de/ASR-A2-2.pdf", "_text": rule}]
            return [{"title": f"Prüffrist Feuerlöscher {i}", "url": f"https://blog{i}.example/x"}
                    for i in range(5)]

        with mock.patch.object(web, "search_exa", side_effect=exa), \
             mock.patch.object(web, "search_tinyfish", return_value=[]), \
             mock.patch.object(web, "fetch_tinyfish", return_value=""):
            rows = web.web_search("Welche Prüffrist gilt für Feuerlöscher?", count=5)
        self.assertEqual(rows[0]["url"], "https://www.baua.de/ASR-A2-2.pdf")
        self.assertIn("längere Fristen", rows[0]["text"])
