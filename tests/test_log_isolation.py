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


if __name__ == "__main__":
    unittest.main()
