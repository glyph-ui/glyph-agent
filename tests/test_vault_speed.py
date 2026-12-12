# -*- coding: utf-8 -*-
"""Vault-Tempo (2026-12-12): Texterkennung zwischenspeichern, langen Dokumenten
den zur Frage passenden Abschnitt geben, ReadPdf nicht den Anfang liefern."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import pdf_tools, tool_loop  # noqa: E402


class PdfCacheTests(unittest.TestCase):
    def setUp(self):
        pdf_tools._PAGES_CACHE.clear()
        fd, self.path = tempfile.mkstemp(suffix=".pdf")
        os.close(fd)

    def tearDown(self):
        pdf_tools._PAGES_CACHE.clear()
        os.unlink(self.path)

    def test_second_read_uses_cache_and_change_invalidates(self):
        pages = [{"page": 1, "text": "Seite eins", "engine": "lighton-ocr"}]
        info = {"engine": "lighton-ocr", "pages": 1, "ocr_pages": 1, "error": None}
        with mock.patch.object(pdf_tools, "_extract_pdf_pages",
                               return_value=(pages, info)) as ext:
            a, _ = pdf_tools.extract_pdf_pages(self.path)
            a[0]["text"] = "verändert"  # Aufrufer darf den Speicher nicht verändern
            b, _ = pdf_tools.extract_pdf_pages(self.path)
            self.assertEqual(ext.call_count, 1)
            self.assertEqual(b[0]["text"], "Seite eins")
            with open(self.path, "a") as fh:
                fh.write("x")
            pdf_tools.extract_pdf_pages(self.path)
            self.assertEqual(ext.call_count, 2)

    def test_failed_ocr_is_not_cached(self):
        pages = [{"page": 1, "text": "", "engine": "pdftotext", "ocr_error": "Zeitlimit"}]
        info = {"engine": "lighton-ocr", "pages": 1, "ocr_pages": 0, "error": "OCR lieferte keinen Text"}
        with mock.patch.object(pdf_tools, "_extract_pdf_pages",
                               return_value=(pages, info)) as ext:
            pdf_tools.extract_pdf_pages(self.path)
            pdf_tools.extract_pdf_pages(self.path)
        self.assertEqual(ext.call_count, 2)


LONG = ("Inhaltsverzeichnis " * 400) + " Brandschutzhelfer Ausbildung Brandschutzhelfer " + ("Anhang " * 3000)


class WindowTests(unittest.TestCase):
    def test_full_documents_show_matching_section(self):
        result = {"ok": True, "result": {"query": "Brandschutzhelfer Ausbildung", "results": [
            {"path": "/V/dguv.pdf", "title": "dguv.pdf"}]}}
        with mock.patch.object(pdf_tools, "read_pdf",
                               return_value={"ok": True, "content": LONG, "engine": "pdftotext"}):
            out = tool_loop._attach_full_documents(result, max_chars=4000)
        doc = out["result"]["documents"][0]
        self.assertTrue(doc["truncated"])
        self.assertIn("Brandschutzhelfer Ausbildung", doc["text"])
        self.assertEqual(doc["chars"], len(LONG.strip()))

    def test_read_pdf_tool_returns_matching_section(self):
        first = {"ok": True, "result": {"ok": True, "content": LONG[:4000], "truncated": True,
                                        "chars": len(LONG)}}
        with mock.patch.object(pdf_tools, "read_pdf",
                               return_value={"ok": True, "content": LONG}):
            out = tool_loop._window_read_pdf(first, {"path": "/V/dguv.pdf"},
                                             "Wie lange dauert die Ausbildung zum Brandschutzhelfer?")
        self.assertIn("Brandschutzhelfer Ausbildung", out["result"]["content"])
        self.assertLessEqual(len(out["result"]["content"]), 4000 + 10)

    def test_short_read_untouched(self):
        res = {"ok": True, "result": {"ok": True, "content": "kurz", "truncated": False}}
        self.assertIs(tool_loop._window_read_pdf(res, {"path": "x"}, "q"), res)


if __name__ == "__main__":
    unittest.main()
