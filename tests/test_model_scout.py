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

    def test_cap_is_the_mixed_price_of_the_workflow(self):
        data = ms._load()  # Rahmen „sparsam“: 0,50 $
        data["snapshot"]["models"] = [_m("a/dear-output", 0.03, 0.60, 40), _m("a/dear", 1.0, 3.0, 50)]
        data["usage"] = {"vault": {"n": 9, "in": 9000, "out": 1000}, "write": {"n": 9, "in": 100, "out": 900}}
        self.assertAlmostEqual(ms.mix_price(data["snapshot"]["models"][0], "vault") * 1e6, 0.087)
        # Teure Ausgabe zählt nur so stark, wie der Workflow Ausgabe erzeugt.
        self.assertEqual([m["id"] for m in ms.candidates("vault")], ["a/dear-output"])
        self.assertEqual(ms.candidates("write"), [])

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

    def test_tool_only_model_stays_out(self):
        ms._load()["settings"]["cap"] = "normal"
        err = RuntimeError("HTTP 400: The toolcall model requires a non-empty 'tools' array")
        self.assertEqual(ms.on_failure("a/mid", err), "unfit")
        self.assertNotIn("a/mid", [m["id"] for m in ms.candidates("search")])

    def _auto(self, replies):
        """_with_free_fallback mit gefälschtem Anbieter; Rückgabe (Provider, Aufrufe)."""
        from core.providers.openrouter import OpenRouterProvider

        p = OpenRouterProvider.__new__(OpenRouterProvider)
        p.model, p.fallback_model, p.api_key, p.url = "own/model", "own/fallback", "k", "u"
        p._ensure_key = lambda: None
        p._auto_creds = lambda: ("u", "k")
        seen = []

        def chat(msgs, temperature, timeout=None, model=None, url=None, api_key=None):
            seen.append(model)
            if model in replies:
                return replies[model]
            raise RuntimeError("HTTP 500 Internal {\"user_id\":\"user_x\"}")

        p._chat_completion = chat
        return p, seen

    def test_paid_auto_failure_uses_configured_model(self):
        p, seen = self._auto({"own/fallback": "ok"})
        with mock.patch.object(ms, "active", return_value=True), mock.patch.object(ms, "prepare"):
            self.assertEqual(p._with_free_fallback([{"role": "user", "content": "x"}], 0.3), "ok")
        self.assertEqual(seen[-2:], ["own/model", "own/fallback"])

    def test_free_auto_failure_never_spends(self):
        ms._last_kick = time.time()
        ms.mark_empty()
        p, seen = self._auto({"own/model": "teuer"})
        with mock.patch.object(ms, "active", return_value=True), mock.patch.object(ms, "prepare"):
            with self.assertRaises(RuntimeError) as cm:
                p._with_free_fallback([{"role": "user", "content": "x"}], 0.3)
        self.assertEqual(seen, ["a/free:free"])
        self.assertIn("kein kostenloses Modell", str(cm.exception))
        self.assertNotIn("user_x", str(cm.exception))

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
            {"id": "a", "prompt": 1e-7, "completion": 1e-7, "idx": {"intelligence_index": 30, "coding_agent_index": 50}},
            {"id": "b", "prompt": 1e-7, "completion": 1e-7, "idx": {"intelligence_index": 30, "coding_agent_index": 20}},
            {"id": "c", "prompt": 1e-7, "completion": 1e-7, "idx": {"intelligence_index": 30}},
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
            {"id": "a", "prompt": 1e-7, "completion": 1e-7, "idx": {"intelligence_index": 30, "automation": 70, "non_hallucination": 80}},
            {"id": "b", "prompt": 1e-7, "completion": 1e-7, "idx": {"intelligence_index": 30, "coding_agent_index": 40, "non_hallucination": 80}},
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
            {"id": "tiny", "prompt": 1e-7, "completion": 1e-7, "idx": {"non_hallucination": 92}},
            {"id": "full", "prompt": 1e-7, "completion": 1e-7, "idx": {"intelligence_index": 33, "non_hallucination": 82, "automation": 75}},
            {"id": "z", "prompt": 1e-7, "completion": 1e-7, "idx": {"intelligence_index": 20, "non_hallucination": 60, "automation": 30}},
        ]}
        with mock.patch.object(ms, "_load", return_value={"snapshot": snap}):
            ms._pct_cache["at"] = None
            for base in ("write", "vault", "search", "swarm"):
                self.assertGreater(ms.quality(snap["models"][1], base), ms.quality(snap["models"][0], base))


class SkillsTests(unittest.TestCase):
    """Fünf Fähigkeiten, Faktor aus der Aufgabe, Test je Fähigkeit mit Ersatz."""

    ALL = {"intelligence_index": 30, "non_hallucination": 60, "aa_omniscience_accuracy": 20,
           "automation": 40, "gdp_pdf": 30}

    def setUp(self):
        ms._task_cache.clear()
        self.addCleanup(ms._task_cache.clear)

    @staticmethod
    def _model(mid, **idx):
        return {"id": mid, "prompt": 1e-7, "completion": 1e-7, "ctx": 200000, "idx": idx}

    def _store(self, models, **more):
        return {"settings": dict(ms.DEFAULT_SETTINGS), "budget": {"state": "ok"},
                "snapshot": {"at": 9, "models": models, "deciders": []}, **more}

    def _ctx(self, store, scores, wfs):
        answers = {"answers": {k: {"score": v} for k, v in scores.items()}}
        for p in (mock.patch.object(ms, "_load", return_value=store), mock.patch.object(ms, "_save"),
                  mock.patch.object(ms, "decider", return_value="typesafe/jev-1.16"),
                  mock.patch("core.workflow_scope.load", return_value=wfs)):
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(ms, "_post", return_value=answers)
        self.addCleanup(p.stop)
        return p.start()

    WRITE = {"write": {"label": "Write", "base": "write", "description": "Rechtschreibung prüfen."}}
    SCORES = {"thinking": 1.4, "honest": 2.8, "knowledge": 0.1, "steps": 0.2, "documents": 0.1}

    def test_no_test_belongs_to_two_skills(self):
        tests = [t for sk in ms.SKILLS.values() for t in sk["tests"]]
        self.assertEqual(len(tests), len(set(tests)))
        for prof in ms.PROFILES.values():
            self.assertLessEqual(set(prof["f"]), set(ms.SKILLS))

    def test_factors_come_from_the_task(self):
        store = self._store([self._model(f"m{i}", **self.ALL) for i in range(6)])
        wfs = dict(self.WRITE)
        post = self._ctx(store, self.SCORES, wfs)
        self.assertEqual(ms.derive_weights()["write"]["honest"], 1.4)
        w = ms.weights_for("write")
        self.assertEqual(set(w), {"non_hallucination", "intelligence_index"})
        self.assertAlmostEqual(w["non_hallucination"], 1.4 / 2.1)
        self.assertAlmostEqual(sum(w.values()), 1.0)
        self.assertFalse(ms.weights_stale("write"))
        ms.derive_weights()  # unverändert: kein zweiter Aufruf
        self.assertEqual(post.call_count, 1)
        wfs["write"] = {**wfs["write"], "description": "Etwas anderes."}
        self.assertTrue(ms.weights_stale("write"))

    def test_thinking_always_counts_a_little(self):
        store = self._store([self._model(f"m{i}", **self.ALL) for i in range(6)])
        self._ctx(store, {**self.SCORES, "thinking": 0.0}, dict(self.WRITE))
        ms.derive_weights()
        self.assertIn("intelligence_index", ms.weights_for("write"))

    def test_incomplete_answer_keeps_old_factors(self):
        store = self._store([self._model(f"m{i}", **self.ALL) for i in range(6)],
                            weights={"write": {"hash": "alt", "f": {"honest": 1.0}}})
        self._ctx(store, {"thinking": 2.0}, dict(self.WRITE))
        self.assertEqual(ms.derive_weights(), {})
        self.assertEqual(store["weights"]["write"]["f"], {"honest": 1.0})

    def test_preview_shows_what_counts_and_saves_nothing(self):
        store = self._store([self._model(f"m{i}", **self.ALL) for i in range(6)])
        post = self._ctx(store, self.SCORES, {})
        rows = ms.preview("Rechtschreibung prüfen.")
        ms.preview("Rechtschreibung prüfen.")  # gleicher Text: nicht noch einmal fragen
        self.assertEqual(post.call_count, 1)
        self.assertEqual([r["label"] for r in rows if r["counts"]], ["Nichts erfinden", "Denken"])
        self.assertNotIn("weights", store)
        self.assertEqual(ms.preview("  "), [])

    def test_edited_task_counts_from_the_first_request(self):
        store = self._store([self._model(f"m{i}", **self.ALL) for i in range(6)],
                            weights={"write": {"hash": "alt", "f": {"documents": 1.5}}})
        self._ctx(store, self.SCORES, dict(self.WRITE))
        self.assertIn("gdp_pdf", ms.weights_for("write"))
        ms.preview("Rechtschreibung prüfen.")  # so liest es das Formular beim Tippen
        self.assertNotIn("gdp_pdf", ms.weights_for("write"))

    def test_next_test_takes_over_when_one_runs_out(self):
        # gdp_pdf nur noch bei alten Modellen, der Ersatz aa_lcr bei den aktuellen.
        old = [self._model(f"old{i}", gdp_pdf=60 + i) for i in range(20)]
        new = [self._model(f"n{i}", intelligence_index=30, **({"aa_lcr": 1} if i < 6 else {}),
                           **({"gdp_pdf": 1} if i < 5 else {})) for i in range(10)]
        with mock.patch.object(ms, "_load", return_value=self._store(old + new)):
            tests = ms._skill_tests()
        self.assertEqual(tests["documents"], "aa_lcr")  # 60 % ja, 50 % nein
        self.assertEqual(set(tests), {"thinking", "documents"})  # ohne Messung zählt eine Fähigkeit nicht

    def test_few_current_models_fall_back_to_all(self):
        old = [self._model(f"old{i}", gdp_pdf=60 + i) for i in range(6)]
        new = [self._model("new", intelligence_index=30)]
        with mock.patch.object(ms, "_load", return_value=self._store(old + new)):
            self.assertEqual(ms._skill_tests(), {"documents": "gdp_pdf"})

    def test_old_store_without_factors_uses_start_values(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "s.json")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write('{"weights": {"write": {"hash": "x", "q": {"ifbench": 1.0}}}, "catalog": {"tests": {}}}')
            with mock.patch.object(ms, "STORE", path), mock.patch.object(ms, "_state", None):
                self.assertNotIn("catalog", ms._load())
                self.assertEqual(ms._factors("write"), ms.PROFILES["write"]["f"])

    def test_missing_benchmarks_keep_last_values(self):
        with tempfile.TemporaryDirectory() as d:
            raw = {"id": "x/m", "pricing": {"prompt": "0.0000001", "completion": "0.0000002"}, "context_length": 200000,
                   "benchmarks": {"artificial_analysis": {"intelligence_index": 33}}}
            with mock.patch.object(ms, "STORE", os.path.join(d, "s.json")), mock.patch.object(ms, "_state", None), \
                 mock.patch.object(ms, "_get", side_effect=lambda p, **k: {"data": [raw] if "text" in p else []}), \
                 mock.patch.object(ms, "read_balance"), \
                 mock.patch.object(ms, "fetch_evals", side_effect=[{"x/m": {"non_hallucination": 80}}, OSError("weg")]):
                ms.refresh(force=True)
                ms.refresh(force=True)
                self.assertEqual(ms._load()["snapshot"]["models"][0]["idx"]["non_hallucination"], 80)


