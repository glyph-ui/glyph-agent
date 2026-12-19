# -*- coding: utf-8 -*-
"""Testläufe dürfen nicht ins Live-Protokoll logs/actions.jsonl schreiben."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import config, log


class LogIsolationTests(unittest.TestCase):
    def test_tests_use_throwaway_log(self):
        if os.environ.get("GLYPH_LOG_FILE"):
            self.skipTest("GLYPH_LOG_FILE ausdrücklich gesetzt")
        self.assertNotEqual(os.path.realpath(config.LOG_FILE),
                            os.path.realpath(config.LIVE_LOG_FILE))

    def test_log_entry_lands_in_test_log(self):
        live = config.LIVE_LOG_FILE
        before = os.path.getsize(live) if os.path.exists(live) else 0
        log.log("log_isolation_probe")
        after = os.path.getsize(live) if os.path.exists(live) else 0
        self.assertEqual(before, after)
        self.assertEqual(log.read_recent(1)[-1]["action"], "log_isolation_probe")


class LiveLogOffTests(unittest.TestCase):
    def test_live_operation_keeps_no_action_log(self):
        import subprocess

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env = {k: v for k, v in os.environ.items() if k != "GLYPH_LOG_FILE"}
        out = subprocess.run(
            [sys.executable, "-c", "from core import config; print(repr(config.LOG_FILE))"],
            cwd=root, env=env, capture_output=True, text=True, check=True,
        ).stdout.strip()
        self.assertEqual(out, "''")

    def test_log_is_noop_without_file(self):
        old = config.LOG_FILE
        try:
            config.LOG_FILE = ""
            log.log("nichts_speichern")
            self.assertEqual(log.read_recent(5), [])
        finally:
            config.LOG_FILE = old


if __name__ == "__main__":
    unittest.main()
