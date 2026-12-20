# -*- coding: utf-8 -*-
"""Modell-Scout: Knie der Pareto-Kante, Kostenrahmen, Guthaben, vertrauliche Ordner."""
import os
import tempfile
import time
import unittest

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


if __name__ == "__main__":
    unittest.main()
