#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Rechtsquellen-Rang: Stufe an der URL, amtliche Treffer zuerst, nichts verwerfen."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import source_rank, web


class ClassifyTests(unittest.TestCase):
    def test_gesetz_und_urteil_sind_stufe_1(self):
        g = source_rank.classify("https://www.gesetze-im-internet.de/arbschg/")
        self.assertEqual(g["stufe"], 1)
        self.assertEqual(g["rolle"], "gesetz")
        u = source_rank.classify("https://www.bundesarbeitsgericht.de/entscheidung/1")
        self.assertEqual(u["stufe"], 1)
        self.assertEqual(u["rolle"], "rechtsprechung")
        self.assertEqual(source_rank.classify("https://dejure.org/dienste/vernetzung/rechtsprechung?Gericht=BAG")["rolle"], "rechtsprechung")

    def test_komnet_und_land_sind_stufe_2(self):
        k = source_rank.classify("https://www.komnet.nrw.de/_sitetools/dialog/1")
        self.assertEqual(k["stufe"], 2)
        self.assertEqual(k["rolle"], "behoerde")
        land = source_rank.classify("https://www.gewerbeaufsicht.niedersachsen.de/thema")
        self.assertEqual(land["stufe"], 2)
        self.assertEqual(land["rolle"], "behoerde")

    def test_dguv_vorschrift_und_regel_getrennt(self):
        v = source_rank.classify("https://www.dguv.de/de/versicherung/vorschrift-1")
        self.assertEqual(v["stufe"], 4)
        self.assertEqual(v["rolle"], "uvv")
        r = source_rank.classify("https://publikationen.dguv.de/regel-112-189")
        self.assertEqual(r["stufe"], 3)
        self.assertEqual(r["rolle"], "erlaeuterung")

    def test_ratgeber_ist_stufe_5_unbekannt_offen(self):
        b = source_rank.classify("https://www.wohnschutz.com/schimmel")
        self.assertEqual(b["stufe"], 5)
        self.assertEqual(b["rolle"], "ratgeber")
        self.assertIsNone(source_rank.classify("https://example.com/x"))


class RankSearchTests(unittest.TestCase):
    def test_unfiltered_puts_official_first_and_keeps_ratgeber(self):
        def exa(query, count=5, start_published_date=None, include_domains=None):
            if include_domains:
                self.assertIn("komnet.nrw.de", include_domains)
                self.assertIn("gesetze-im-internet.de", include_domains)
                self.assertIn("dejure.org", include_domains)
                return [{
                    "title": "ArbSchG",
                    "url": "https://www.gesetze-im-internet.de/arbschg/",
                    "snippet": "Gesetz",
                }]
            return [{
                "title": "Blog",
                "url": "https://wohnschutz.com/a",
                "snippet": "Meinung",
            }]

        def tf(query, count=5, location="DE", language="de", include_domains=None):
            return []

        with mock.patch.object(web, "search_exa", side_effect=exa), mock.patch.object(
            web, "search_tinyfish", side_effect=tf
        ), mock.patch.object(web, "fetch_tinyfish", side_effect=lambda *a, **k: ""):
            rows = web.web_search("Leiter prüfen", count=5, source="both")
        urls = [r["url"] for r in rows]
        self.assertTrue(urls[0].startswith("https://www.gesetze-im-internet.de/"))
        self.assertEqual(rows[0]["stufe"], 1)
        self.assertTrue(any("wohnschutz.com" in u for u in urls))
        self.assertEqual(rows[-1]["stufe"], 5)

    def test_explicit_domains_stay_a_hard_filter(self):
        seen = []

        def exa(query, count=5, start_published_date=None, include_domains=None):
            seen.append(include_domains)
            return [{"title": "K", "url": "https://www.komnet.nrw.de/x", "snippet": ""}]

        def tf(query, count=5, location="DE", language="de", include_domains=None):
            seen.append(include_domains)
            return []

        with mock.patch.object(web, "search_exa", side_effect=exa), mock.patch.object(
            web, "search_tinyfish", side_effect=tf
        ):
            web.web_search("PSA", count=5, source="both", include_domains=["komnet.nrw.de"])
        self.assertEqual(seen, [["komnet.nrw.de"], ["komnet.nrw.de"]])


class RelevanceTests(unittest.TestCase):
    def test_stemps_finden_formen_und_stoppwoerter_fliegen(self):
        self.assertEqual(source_rank.query_terms("Bitte such mir die Prüfung"), ["pruf"])
        self.assertIn("leit", source_rank.query_terms("Leiter prüfen"))
        self.assertEqual(source_rank.query_terms("test test test"), ["test"])

    def test_eigenes_wort_schlaegt_kompositum(self):
        eigenes = {"title": "Test für Anfänger", "url": "https://blog.example/test"}
        kompositum = {
            "title": "Coronavirus-Testverordnung",
            "url": "https://gesetze-im-internet.de/tv",
            "snippet": "Gesetz",
        }
        self.assertGreater(
            source_rank.relevance("test", eigenes),
            source_rank.relevance("test", kompositum),
        )

    def test_relevanz_schlaegt_stufe(self):
        """Amtlicher, aber nicht passender Treffer landet hinter dem passenden."""
        offen = [{
            "title": "Leiter prüfen: Anleitung",
            "url": "https://blog.example/leiter-pruefen",
            "snippet": "So prüfst du Leitern",
        }]

        def exa(query, count=5, start_published_date=None, include_domains=None):
            if include_domains:
                return [{
                    "title": "Coronavirus-Testverordnung",
                    "url": "https://www.gesetze-im-internet.de/tv",
                    "snippet": "Gesetz",
                }]
            return offen

        def tf(query, count=5, location="DE", language="de", include_domains=None):
            return []

        with mock.patch.object(web, "search_exa", side_effect=exa), mock.patch.object(
            web, "search_tinyfish", side_effect=tf
        ), mock.patch.object(web, "fetch_tinyfish", side_effect=lambda *a, **k: ""):
            rows = web.web_search("Leiter prüfen", count=5, source="both")
        self.assertIn("blog.example", rows[0]["url"])
        self.assertGreater(rows[0]["relevance"], 0)
        # nichts verworfen: der Amtstreffer steht, aber hinten
        self.assertIn("gesetze-im-internet.de", rows[-1]["url"])
        self.assertEqual(rows[-1]["relevance"], 0)


class AmtssucheNurBeiRechtsfragenTests(unittest.TestCase):
    def _run(self, query):
        seen = []

        def exa(q, count=5, start_published_date=None, include_domains=None):
            seen.append(include_domains)
            return []

        def tf(q, count=5, location="DE", language="de", include_domains=None):
            seen.append(include_domains)
            return []

        with mock.patch.object(web, "search_exa", side_effect=exa), mock.patch.object(
            web, "search_tinyfish", side_effect=tf
        ):
            web.web_search(query, count=5, source="both")
        return seen

    def test_ohne_rechtsbezug_keine_amtssuche(self):
        seen = self._run("test test test")
        self.assertTrue(all(d is None for d in seen), seen)

    def test_rechtsfrage_startet_amtssuche(self):
        seen = self._run("Leiter prüfen")
        self.assertTrue(any(d for d in seen), seen)

    def test_is_legal_query(self):
        from core import research
        self.assertFalse(research.is_legal_query("test test test"))
        self.assertFalse(research.is_legal_query("Was bedeutet dieses Wort?"))
        self.assertFalse(research.is_legal_query("finden und isolieren"))
        self.assertTrue(research.is_legal_query("Prüfung der Leiter"))
        self.assertTrue(research.is_legal_query("Was sagt das ArbSchG?"))
        self.assertTrue(research.is_legal_query("DGUV Vorschrift 1"))
        self.assertTrue(research.is_legal_query("DIN 2304"))


class TopVolltextTests(unittest.TestCase):
    def test_top2_bekommen_text_rest_bleibt_snippet(self):
        import json

        rows = [
            {"title": "A", "url": "https://a.example/1", "snippet": "test"},
            {"title": "B", "url": "https://b.example/2", "snippet": "test"},
            {"title": "C", "url": "https://c.example/3", "snippet": "test"},
        ]

        def exa(query, count=5, start_published_date=None, include_domains=None):
            return list(rows)

        def tf(query, count=5, location="DE", language="de", include_domains=None):
            return []

        def fetch(url, fmt="markdown", timeout=None):
            return json.dumps({"content": f"Volltext von {url}"})

        with mock.patch.object(web, "search_exa", side_effect=exa), mock.patch.object(
            web, "search_tinyfish", side_effect=tf
        ), mock.patch.object(web, "fetch_tinyfish", side_effect=fetch):
            out = web.web_search("test", count=5, source="both")
        self.assertIn("Volltext von", out[0].get("text", ""))
        self.assertIn("Volltext von", out[1].get("text", ""))
        self.assertNotIn("text", out[2])

    def test_fetchausfall_laesst_suche_stehen(self):
        rows = [{"title": "A", "url": "https://a.example/1", "snippet": "test"}]

        def exa(query, count=5, start_published_date=None, include_domains=None):
            return list(rows)

        def tf(query, count=5, location="DE", language="de", include_domains=None):
            return []

        with mock.patch.object(web, "search_exa", side_effect=exa), mock.patch.object(
            web, "search_tinyfish", side_effect=tf
        ), mock.patch.object(web, "fetch_tinyfish", side_effect=RuntimeError("down")):
            out = web.web_search("test", count=5, source="both")
        self.assertEqual(len(out), 1)
        self.assertNotIn("text", out[0])


if __name__ == "__main__":
    unittest.main()


class SourceDisciplineTests(unittest.TestCase):
    """Testbericht 2026-12-12 „Verbesserungen verifizieren“: V1, V2."""

    def test_canonical_url_ignores_www_tracking_session(self):
        a = source_rank.canonical_url("https://www.baua.de/DE/TRGS-400.html?utm_source=x&id=3#top")
        b = source_rank.canonical_url("http://baua.de/DE/TRGS-400.html;jsessionid=AB12?id=3")
        self.assertEqual(a, b)

    def test_regulation_id(self):
        self.assertEqual(source_rank.regulation_id("DGUV Information 205-003 Aufgaben"),
                         "dguv-information-205-003")
        self.assertEqual(source_rank.regulation_id("Technische Regel TRGS 400"), "trgs-400")
        self.assertEqual(source_rank.regulation_id("ASR A2.2 Maßnahmen gegen Brände"), "asr-a2-2")
        self.assertEqual(source_rank.regulation_id("Feuerlöscher richtig prüfen"), "")

    def test_dedupe_keeps_one_document_and_newest_edition(self):
        rows = [
            {"title": "DGUV Information 205-003", "url": "https://publikationen.dguv.de/regelwerk/3872"},
            {"title": "DGUV Information 205-003 (2014)", "url": "https://publikationen.dguv.de/media/205-003_2014.pdf"},
            {"title": "TRGS 400", "url": "https://www.baua.de/t400.pdf?__blob=publicationFile&v=1"},
            {"title": "TRGS 400", "url": "https://www.baua.de/t400"},
            {"title": "TRGS 400 erklärt", "url": "https://ratgeber.example/trgs-400"},
        ]
        out = source_rank.dedupe_sources(rows)
        urls = [r["url"] for r in out]
        self.assertEqual(len(out), 3)
        self.assertIn("https://publikationen.dguv.de/regelwerk/3872", urls)
        self.assertNotIn("https://publikationen.dguv.de/media/205-003_2014.pdf", urls)
        self.assertIn("https://ratgeber.example/trgs-400", urls)

    def test_same_rule_on_two_official_hosts_once(self):
        # Retest 2026-12-12: 205-003 bei BG Verkehr und VBG, TRGS 400 bei BGN und BAuA.
        rows = [
            {"title": "DGUV Information 205-003 - Brandschutzbeauftragte — BG Verkehr",
             "url": "https://www.bg-verkehr.de/medien/dguv-information-205-003"},
            {"title": "DGUV Information 205-003 - Brandschutzbeauftragte",
             "url": "https://regelwerk.vbg.de/vbg_dguvi/di205-003/di205-003_0_.html"},
            {"title": "TRGS 400 Gefährdungsbeurteilung", "url": "https://www.bgn.de/trgs-400"},
            {"title": "BAuA - Regelwerk - TRGS 400", "url": "https://www.baua.de/TRGS-400.pdf"},
            {"title": "Was regelt die TRGS 400?", "url": "https://blog.example/trgs-400"},
        ]
        urls = [r["url"] for r in source_rank.dedupe_sources(rows)]
        self.assertEqual(urls, [
            "https://www.bg-verkehr.de/medien/dguv-information-205-003",
            "https://www.baua.de/TRGS-400.pdf",
            "https://blog.example/trgs-400",
        ])

    def test_rule_without_kind_or_with_old_number_is_same_document(self):
        rid = source_rank.regulation_id
        self.assertEqual(rid("DGUV 205-003 Brandschutzbeauftragte"), "dguv-information-205-003")
        self.assertEqual(rid("DGUV 112-190"), "dguv-regel-112-190")
        self.assertEqual(rid("BGI 847 Brandschutz (DGUV Information 205-003)"),
                         "dguv-information-205-003")
        self.assertEqual(rid("BGI 847"), "bgi-847")

    def test_everyday_question_gets_its_rule(self):
        fq = source_rank.focus_query
        q = fq("Welche Prüffrist gilt für Feuerlöscher?")
        self.assertIn("ASR A2.2", q)
        self.assertEqual(source_rank.primary_domains_for(q), ["baua.de"])
        for same in ("Feuerlöscher Prüffrist nach § 35g StVZO", "Welcher Feuerlöscher für die Küche?",
                     "Prüffrist TRBS 1201 Feuerlöscher", "Eiffelturm Höhe"):
            self.assertEqual(fq(same), same)

    def test_rule_only_in_url_is_no_cross_host_duplicate(self):
        rows = [
            {"title": "Brandschutzbeauftragte bestellen", "url": "https://www.bgn.de/205-003"},
            {"title": "DGUV Information 205-003", "url": "https://publikationen.dguv.de/regelwerk/3872"},
        ]
        self.assertEqual(len(source_rank.dedupe_sources(rows)), 2)

    def test_rule_beats_its_amendment_sheet_and_short_overview(self):
        base = "https://www.baua.de/DE/Angebote/Regelwerk/ASR/"
        amend = {"title": "ASR A2.2 Maßnahmen gegen Brände", "url": base + "pdf/ASR-A2-2-Aenderungen-3"}
        page = {"title": "BAuA - ASR A2.2", "url": base + "ASR-A2-2", "_text": "x" * 2600}
        full = {"title": "ASR A2.2", "url": base + "pdf/ASR-A2-2.pdf", "_text": "x" * 41000}
        for rows in ([amend, page, full], [full, page, amend], [page, amend, full]):
            self.assertEqual([r["url"] for r in source_rank.dedupe_sources(rows)], [full["url"]])
        old = {"title": "DGUV Information 205-003", "url": "https://publikationen.dguv.de/205-003_2014.pdf",
               "_text": "x" * 90000}
        new = {"title": "DGUV Information 205-003", "url": "https://publikationen.dguv.de/regelwerk/3872"}
        for rows in ([old, new], [new, old]):
            self.assertEqual([r["url"] for r in source_rank.dedupe_sources(rows)], [new["url"]])

    def test_newer_dated_edition_wins(self):
        rows = [
            {"title": "ASR A2.2 Fassung 2018", "url": "https://baua.de/asr-a2-2-2018"},
            {"title": "ASR A2.2", "url": "https://baua.de/asr-a2-2", "published": "2022-05-01"},
        ]
        out = source_rank.dedupe_sources(rows)
        self.assertEqual([r["url"] for r in out], ["https://baua.de/asr-a2-2"])

    def test_official_beats_equally_relevant_blog(self):
        q = "Prüffrist ortsveränderliche elektrische Betriebsmittel"
        blog = {"title": "Prüffrist ortsveränderliche elektrische Betriebsmittel",
                "url": "https://shop.example/blog"}
        amt = source_rank.annotate({"title": "Prüffrist ortsveränderliche Betriebsmittel",
                                    "url": "https://publikationen.dguv.de/regelwerk/203-071"})
        ranked = sorted([blog, amt], key=lambda r: source_rank.rank_key(q, r))
        self.assertTrue(ranked[0]["url"].startswith("https://publikationen.dguv.de"))
        self.assertEqual(source_rank.source_kind(amt), "amtlich")
        self.assertEqual(source_rank.source_kind(blog), "sekundär")

    def test_irrelevant_official_gets_no_bonus(self):
        q = "Eiffelturm Höhe Meter"
        amt = source_rank.annotate({"title": "Testverordnung", "url": "https://www.gesetze-im-internet.de/x"})
        self.assertLess(source_rank.score(q, amt), source_rank.RELEVANCE_FLOOR)

    def test_targeted_primary_domains(self):
        self.assertEqual(
            source_rank.primary_domains_for("ASR A2.2 und DGUV Information 205-003, § 6 GefStoffV"),
            ["baua.de", "dguv.de", "gesetze-im-internet.de"],
        )
        self.assertEqual(source_rank.primary_domains_for("Eiffelturm"), [])


class BerufsgenossenschaftTests(unittest.TestCase):
    def test_bg_is_primary(self):
        for url in ("https://www.vbg.de/zeitarbeit-fb/infos/63_elb_2",
                    "https://vorschriften.bgn-branchenwissen.de/daten/asi/A9_30/12.htm"):
            row = source_rank.annotate({"title": "x", "url": url})
            self.assertEqual(source_rank.source_kind(row), "amtlich", url)
