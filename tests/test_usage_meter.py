# -*- coding: utf-8 -*-
import unittest

from core.usage_meter import add_payload, reset, snapshot


class UsageMeterTest(unittest.TestCase):
    def setUp(self):
        reset()

    def test_sums_prompt_and_completion(self):
        n = add_payload({
            "usage": {"prompt_tokens": 1000, "completion_tokens": 250, "total_tokens": 1250},
        })
        self.assertEqual(n, 1250)
        self.assertEqual(snapshot(), {"input": 1000, "output": 250, "total": 1250, "cost_usd": 0.0})

    def test_second_call_accumulates(self):
        add_payload({"usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}})
        add_payload({"usage": {"prompt_tokens": 400, "completion_tokens": 40, "total_tokens": 440}})
        self.assertEqual(snapshot()["total"], 560)

    def test_cache_tokens_are_not_added_twice(self):
        add_payload({
            "usage": {
                "prompt_tokens": 1000,
                "prompt_cache_hit_tokens": 800,
                "completion_tokens": 10,
                "total_tokens": 1010,
            },
        })
        self.assertEqual(snapshot()["total"], 1010)

    def test_missing_usage_adds_nothing(self):
        self.assertEqual(add_payload({"choices": []}), 0)
        self.assertEqual(snapshot()["total"], 0)

    def test_reset_clears(self):
        add_payload({"usage": {"total_tokens": 50, "cost": 0.01}})
        reset()
        self.assertEqual(snapshot()["total"], 0)
        self.assertEqual(snapshot()["cost_usd"], 0.0)

    def test_cost_accumulates_across_calls(self):
        # Form wie OpenRouter sie liefert (Probe 2026-12-19, Mistral 5 Nano).
        add_payload({"usage": {"prompt_tokens": 20, "completion_tokens": 5,
                               "total_tokens": 25, "cost": 1.8e-06}})
        add_payload({"usage": {"prompt_tokens": 4000, "completion_tokens": 300,
                               "total_tokens": 4300, "cost": 0.00034}})
        self.assertAlmostEqual(snapshot()["cost_usd"], 0.0003418, places=9)

    def test_bad_cost_values_count_zero(self):
        for bad in (None, "x", -1, float("nan"), float("inf")):
            add_payload({"usage": {"total_tokens": 1, "cost": bad}})
        self.assertEqual(snapshot()["cost_usd"], 0.0)


if __name__ == "__main__":
    unittest.main()
