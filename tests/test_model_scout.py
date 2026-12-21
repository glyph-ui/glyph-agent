# -*- coding: utf-8 -*-
"""Modell-Scout: Knie der Pareto-Kante, Kostenrahmen, Guthaben, vertrauliche Ordner."""
import os
import tempfile
import time
import unittest
from unittest import mock

from core import model_scout as ms


def _m(mid, p_in, p_out, intel, multi=None, agentic=None, ctx=200000, vision=False):
    idx = {"intelligence_index": intel}
    if multi is not None:
        idx["multilingual_index"] = multi
    if agentic is not None:
        idx["agentic_index"] = agentic
    return {"id": mid, "name": mid, "prompt": p_in / 1e6, "completion": p_out / 1e6,
            "ctx": ctx, "vision": vision, "reasoning": False, "idx": idx}


MODELS = [
    _m("a/tiny", 0.02, 0.05, 10),
    _m("a/cheap", 0.04, 0.12, 30),
    _m("a/mid", 0.10, 0.30, 38),
    _m("a/good", 0.20, 0.45, 41),
    _m("a/top", 3.0, 15.0, 60),            # Spitzenmodell: weit über jedem Rahmen
    _m("a/free:free", 0.0, 0.0, 25, vision=True),
]


class ScoutTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        ms.reset_for_tests(os.path.join(self.tmp.name, "scout.json"))
        data = ms._load()
        data["snapshot"] = {"at": int(time.time()), "models": list(MODELS),
                            "deciders": [{"id": "typesafe/jev-1.16", "prompt": 2e-8, "ctx": 262144,
                                          "created": 2, "free": False},
                                         {"id": "x/decide:free", "prompt": 0, "ctx": 262144,
                                          "created": 3, "free": True}]}
        data["settings"]["decider"] = False

    def tearDown(self):
        self.tmp.cleanup()
        ms.reset_for_tests()

    def test_never_top_model_and_cap_holds(self):
        for cap in ms.CAPS:
            ms._load()["settings"]["cap"] = cap
            for level in range(4):
                ranked = ms._rank("search", level, free=False, vision=False)
                self.assertTrue(ranked)
                self.assertNotEqual(ranked[0]["id"], "a/top")
                self.assertFalse(ranked[0]["id"].endswith(":free"))

    def test_knee_starts_cheap_and_hard_tasks_go_higher(self):
        ms._load()["settings"]["cap"] = "normal"
        easy = ms._rank("vault", 0, free=False, vision=False)[0]
        hard = ms._rank("vault", 3, free=False, vision=False)[0]
        self.assertLessEqual(easy["cost"], hard["cost"])
        self.assertNotEqual(easy["id"], "a/tiny")  # unter der Untergrenze

    def test_402_switches_to_free(self):
        self.assertEqual(ms.plan("write", "Hallo")["free"], False)
        ms._last_kick = time.time()  # kein echter Abgleich im Test
        ms.mark_empty()
        p = ms.plan("write", "Hallo")
        self.assertTrue(p["free"])
        self.assertEqual(p["models"][0], "a/free:free")
        # Nach der Wartezeit versucht der nächste Lauf wieder zu bezahlen.
        ms._load()["budget"]["since"] = int(time.time()) - ms.FREE_RETRY_S - 1
        b = ms._load()["budget"]
        if b.get("state") == "empty" and time.time() - b["since"] >= ms.FREE_RETRY_S:
            b.update(state="ok", since=None)
        self.assertFalse(ms.free_mode())

    def test_settings_and_decider_choice(self):
        st = ms.update_settings({"mode": "auto", "cap": "normal", "monthly": "5,50"})
        self.assertEqual(st["settings"]["mode"], "auto")
        self.assertEqual(st["settings"]["monthly"], 5.5)
        self.assertEqual(ms.decider(), "typesafe/jev-1.16")  # nie der kostenlose
        with self.assertRaises(ValueError):
            ms.update_settings({"cap": "egal"})
        self.assertIn("write", st["choices"])

    def test_rating_is_off_by_default_and_not_claimed(self):
        self.assertFalse(ms.DEFAULT_SETTINGS["decider"])
        with mock.patch.object(ms, "_post") as post:
            plan = ms.plan("write", "Eine Frage")
        post.assert_not_called()  # die Frage verlässt den Mac nicht Richtung Entscheider
        self.assertEqual(plan["difficulty"], 1)
        self.assertNotIn("normal", plan["reason"])
        self.assertNotIn("eingeschätzt", plan["reason"])

    def test_slow_or_failing_models_drop_out(self):
        ms._load()["settings"]["cap"] = "normal"
        first = ms._rank("search", 1, free=False, vision=False)[0]["id"]
        for _ in range(3):
            ms.record(first, 500.0, True)
        self.assertNotEqual(ms._rank("search", 1, free=False, vision=False)[0]["id"], first)

    def test_vanished_model_drops_out_at_once(self):
        ms._last_kick = time.time()  # kein echter Abgleich im Test
        ms._load()["settings"]["cap"] = "normal"
        first = ms._rank("search", 1, free=False, vision=False)[0]["id"]
        self.assertEqual(ms.on_failure(first, RuntimeError("HTTP 404 Not Found von Modell x")), "gone")
        self.assertNotIn(first, [m["id"] for m in ms.candidates("search")])
        self.assertEqual(ms.on_failure("a/mid", RuntimeError("HTTP 500 Internal")), "error")
        self.assertIn("a/mid", [m["id"] for m in ms._load()["snapshot"]["models"]])

    def test_measured_tokens_replace_estimate(self):
        est = ms.tokens("swarm")
        self.assertFalse(est[2])
        for _ in range(3):
            ms.record_usage("swarm", 1000, 500)
        self.assertEqual(ms.tokens("swarm"), (1000, 500, True))
        c = ms.choices_overview()["swarm"]
        self.assertTrue(c["measured"])
        self.assertAlmostEqual(c["per_request"], 1000 * c["in_per_m"] / 1e6 + 500 * c["out_per_m"] / 1e6, places=6)

    def test_reserve_reads_real_balance_per_request(self):
        balance = {"v": 6.0}
        calls = []

        def fake_get(path, timeout=20):
            calls.append(path)
            return {"data": {"total_credits": 10.0, "total_usage": 10.0 - balance["v"]}}

        orig = ms._get
        ms._get = fake_get
        try:
            with ms.request("Hallo"):
                ms.prepare()
                ms.prepare()                 # zweiter Modellaufruf derselben Anfrage: kein neuer Abruf
            self.assertEqual(calls, ["/credits"])
            self.assertEqual(ms.budget_state(), "ok")
            balance["v"] = 2.5               # unter 3 $
            with ms.request("Hallo"):
                ms.prepare()
            self.assertEqual(ms.budget_state(), "reserve")
            self.assertTrue(ms.plan("write", "Hallo")["free"])
            balance["v"] = 4.0               # aufgeladen, aber unter 5 $
            with ms.request("Hallo"):
                ms.prepare()
            self.assertEqual(ms.budget_state(), "reserve")
            balance["v"] = 10.0
            with ms.request("Hallo"):
                ms.prepare()
            self.assertEqual(ms.budget_state(), "ok")
            self.assertFalse(ms.plan("write", "Hallo")["free"])
            ms.mark_empty()                  # 402 mitten in der Anfrage
            self.assertTrue(ms.plan("write", "Hallo")["free"])
            with ms.request("Hallo"):        # nächste Anfrage liest echt: 10 $ → bezahlt
                ms.prepare()
            self.assertEqual(ms.budget_state(), "ok")
        finally:
            ms._get = orig
        with self.assertRaises(ValueError):
            ms.update_settings({"reserve_low": 5, "reserve_high": 2})

    def test_compact_model_filters(self):
        raw = {"id": "x/music", "architecture": {"output_modalities": ["text", "audio"]},
               "pricing": {"prompt": "0", "completion": "0"}}
        self.assertIsNone(ms.compact_model(raw))
        raw = {"id": "openrouter/auto", "pricing": {"prompt": "-1", "completion": "-1"}}
        self.assertIsNone(ms.compact_model(raw))
        raw = {"id": "x/ok", "architecture": {"output_modalities": ["text"]},
               "pricing": {"prompt": "0.0000001", "completion": "0.0000002"},
               "context_length": 131072,
               "benchmarks": {"artificial_analysis": {"intelligence_index": 33, "agentic_index": None}}}
        m = ms.compact_model(raw)
        self.assertEqual(m["idx"], {"intelligence_index": 33})


class DeciderPrivacyTests(unittest.TestCase):
    """Was an den Entscheider geht, ist geschwärzt wie der Chat."""

    def _sent(self, call):
        sent = []

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return b'{"answers": {"schwierigkeit": {"score": 1}}}'

        def urlopen(req, timeout=0):
            sent.append(req.data.decode("utf-8"))
            return Resp()

        ms._decision_cache.clear()
        with mock.patch.dict(os.environ, {"PII_GATE": "on"}), \
             mock.patch.object(ms, "settings", return_value={"decider": True}), \
             mock.patch.object(ms, "decider", return_value="typesafe/jev-1.16"), \
             mock.patch.object(ms.urllib.request, "urlopen", urlopen):
            call()
        self.assertEqual(len(sent), 1)
        return sent[0]

    def test_question_is_masked(self):
        out = self._sent(lambda: ms.difficulty(
            "Schreibe Herrn Max Mustermann, max.mustermann@example.org, eine Absage.", "write"))
        self.assertNotIn("ustermann", out)
        self.assertIn("[EMAIL_", out)
        self.assertIn("Absage", out)

    def test_nested_state_is_masked(self):
        out = self._sent(lambda: ms._post("/decisions", {"model": "x", "state": {
            "workflow": "Write", "aufgabe": ["Mail an erika@example.org"]}}))
        self.assertNotIn("erika@", out)

    def test_clip_never_cuts_a_word(self):
        text = "a " * 1990 + "max.mustermann@example.org Ende"
        with ms.request(text):
            self.assertNotIn("max", ms.request_info()[0])
        self.assertEqual(ms._clip("kurz"), "kurz")
        self.assertEqual(ms._clip("eins zwei", 4), "eins")
        self.assertLessEqual(len(ms._clip("wort " * 3000)), 4000)


if __name__ == "__main__":
    unittest.main()


class SubstituteIndexTests(unittest.TestCase):
    def test_agentic_falls_back_to_coding_agent_before_intelligence(self):
        """Fehlt agentic_index, zählt coding_agent_index (gleiche Arbeit), nicht nur Intelligenz."""
        snap = {"at": 1, "models": [
            {"id": "a", "idx": {"intelligence_index": 30, "coding_agent_index": 50}},
            {"id": "b", "idx": {"intelligence_index": 30, "coding_agent_index": 20}},
            {"id": "c", "idx": {"intelligence_index": 30}},
        ]}
        with mock.patch.object(ms, "_load", return_value={"snapshot": snap}):
            ms._pct_cache["at"] = None
            qa = ms.quality(snap["models"][0], "swarm")
            qb = ms.quality(snap["models"][1], "swarm")
            qc = ms.quality(snap["models"][2], "swarm")
        self.assertGreater(qa, qb)
        self.assertGreater(qa, qc)

    def test_automation_falls_back_to_coding_agent(self):
        snap = {"at": 2, "models": [
            {"id": "a", "idx": {"intelligence_index": 30, "automation": 70, "non_hallucination": 80}},
            {"id": "b", "idx": {"intelligence_index": 30, "coding_agent_index": 40, "non_hallucination": 80}},
        ]}
        with mock.patch.object(ms, "_load", return_value={"snapshot": snap}):
            ms._pct_cache["at"] = None
            self.assertIsNotNone(ms.quality(snap["models"][1], "swarm"))


class EvalsTests(unittest.TestCase):
    def test_fetch_evals_prefers_max_variant_and_fills_gaps(self):
        body = {"data": [
            {"openrouter_slug": "x/m", "aa_name": "M (Low)",
             "benchmark_data": {"evaluations": {"aa_omniscience_non_hallucination_rate": 0.5,
                                                 "automationbench_aa": 0.4}}},
            {"openrouter_slug": "x/m", "aa_name": "M (Max)",
             "benchmark_data": {"evaluations": {"aa_omniscience_non_hallucination_rate": 0.824,
                                                 "automationbench_aa": None}}},
        ]}

        class R:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                import json
                return json.dumps(body).encode()

        with mock.patch.object(ms.urllib.request, "urlopen", return_value=R()):
            ev = ms.fetch_evals()
        self.assertEqual(ev["x/m"]["non_hallucination"], 82.4)
        self.assertEqual(ev["x/m"]["automation"], 40.0)

    def test_single_strong_value_does_not_win(self):
        """Nur Nicht-Halluzination, keine Fähigkeit: darf ein vollständiges Modell nicht schlagen."""
        snap = {"at": 3, "models": [
            {"id": "tiny", "idx": {"non_hallucination": 92}},
            {"id": "full", "idx": {"intelligence_index": 33, "non_hallucination": 82, "automation": 75}},
            {"id": "z", "idx": {"intelligence_index": 20, "non_hallucination": 60, "automation": 30}},
        ]}
        with mock.patch.object(ms, "_load", return_value={"snapshot": snap}):
            ms._pct_cache["at"] = None
            for base in ("write", "vault", "search", "swarm"):
                self.assertGreater(ms.quality(snap["models"][1], base), ms.quality(snap["models"][0], base))


class WeightsTests(unittest.TestCase):
    def test_parse_catalog(self):
        js = ('x,automationbench_aa:{description:"SaaS workflow automation",fullDescription:"long",'
              'officialLink:s,evaluator:e.t,domain:"Agentic Tool Use"},'
              'cwe_bench_aa_refusal_rate:{description:"declined",fullDescription:"l",domain:"Vuln"}')
        cat = ms.parse_catalog(js)
        self.assertEqual(cat["automation"]["domain"], "Agentic Tool Use")
        self.assertNotIn("cwe_bench_aa_refusal_rate", cat)

    def test_derive_weights_from_task_scores(self):
        models = [{"id": f"m{i}", "prompt": 1e-7, "completion": 1e-7, "ctx": 200000,
                   "idx": {"intelligence_index": 30 + i, "automation": 50 + i, "ifbench": 40}} for i in range(6)]
        store = {"settings": dict(ms.DEFAULT_SETTINGS), "budget": {"state": "ok"},
                 "snapshot": {"at": 9, "models": models, "deciders": []},
                 "catalog": {"tests": {"automation": {"desc": "SaaS automation", "domain": "Agentic Tool Use"},
                                       "ifbench": {"desc": "Instruction following", "domain": "Instruction Following"}}}}
        wfs = {"write": {"label": "Write", "base": "write", "description": "Text umformulieren."}}
        answers = {"answers": {"automation": {"score": 0.2}, "ifbench": {"score": 2.8},
                               "intelligence_index": {"score": 2.0}}}
        with mock.patch.object(ms, "_load", return_value=store), \
             mock.patch.object(ms, "_save"), \
             mock.patch.object(ms, "decider", return_value="typesafe/jev-1.16"), \
             mock.patch.object(ms, "_post", return_value=answers) as post, \
             mock.patch("core.workflow_scope.load", return_value=wfs):
            done = ms.derive_weights()
            self.assertEqual(set(done["write"]), {"ifbench", "intelligence_index"})
            self.assertGreater(done["write"]["ifbench"], done["write"]["intelligence_index"])
            post.reset_mock()
            ms.derive_weights()  # unverändert: kein zweiter Aufruf
            post.assert_not_called()

    def _store(self, models, tests=None):
        return {"settings": dict(ms.DEFAULT_SETTINGS), "budget": {"state": "ok"},
                "snapshot": {"at": 9, "models": models, "deciders": []},
                "catalog": {"tests": tests or {"ifbench": {"desc": "x", "domain": "IF"},
                                               "gdp_pdf": {"desc": "x", "domain": "PDF"}}}}

    @staticmethod
    def _model(mid, **idx):
        return {"id": mid, "prompt": 1e-7, "completion": 1e-7, "ctx": 200000, "idx": idx}

    def test_test_without_current_models_does_not_count(self):
        # ifbench nur bei alten Modellen gemessen (oft genug für die alte Regel), gdp_pdf bei den neuen.
        old = [self._model(f"old{i}", ifbench=60 + i) for i in range(20)]
        new = [self._model(f"new{i}", intelligence_index=30 + i, gdp_pdf=40 + i) for i in range(8)]
        with mock.patch.object(ms, "_load", return_value=self._store(old + new)):
            self.assertEqual(ms._weight_keys(), ["gdp_pdf", "intelligence_index"])

    def test_cover_share_boundary(self):
        new = [self._model(f"n{i}", intelligence_index=30, **({"gdp_pdf": 1} if i < 6 else {}),
                           **({"ifbench": 1} if i < 5 else {})) for i in range(10)]
        with mock.patch.object(ms, "_load", return_value=self._store(new)):
            self.assertEqual(ms._weight_keys(), ["gdp_pdf", "intelligence_index"])  # 60 % ja, 50 % nein

    def test_undescribed_single_test_does_not_count(self):
        new = [self._model(f"n{i}", intelligence_index=30, legal_index=20, aa_personalitybench_slop_index=50)
               for i in range(8)]
        with mock.patch.object(ms, "_load", return_value=self._store(new)):
            self.assertEqual(ms._weight_keys(), ["intelligence_index", "legal_index"])

    def test_few_current_models_fall_back_to_all(self):
        old = [self._model(f"old{i}", ifbench=60 + i) for i in range(6)]
        new = [self._model("new", intelligence_index=30)]
        with mock.patch.object(ms, "_load", return_value=self._store(old + new)):
            self.assertEqual(ms._weight_keys(), ["ifbench"])

    def test_single_important_test_is_filled_up(self):
        models = [self._model(f"m{i}", intelligence_index=30 + i, ifbench=40, gdp_pdf=20) for i in range(6)]
        wfs = {"write": {"label": "Write", "base": "write", "description": "Text umformulieren."}}
        answers = {"answers": {"ifbench": {"score": 2.8}, "intelligence_index": {"score": 1.2}, "gdp_pdf": {"score": 1.1}}}
        with mock.patch.object(ms, "_load", return_value=self._store(models)), mock.patch.object(ms, "_save"), \
             mock.patch.object(ms, "decider", return_value="typesafe/jev-1.16"), \
             mock.patch.object(ms, "_post", return_value=answers), \
             mock.patch("core.workflow_scope.load", return_value=wfs):
            self.assertEqual(set(ms.derive_weights()["write"]), {"ifbench", "intelligence_index"})

    def test_weights_and_catalog_survive_reload(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "s.json")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write('{"weights": {"write": {"q": {"ifbench": 1.0}}}, "catalog": {"tests": {}}}')
            with mock.patch.object(ms, "STORE", path), mock.patch.object(ms, "_state", None):
                data = ms._load()
                self.assertEqual(data["weights"]["write"]["q"], {"ifbench": 1.0})
                self.assertIn("catalog", data)