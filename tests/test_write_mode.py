"""Write-Modus: Antwort zerlegen, Optionen, ein Aufruf ohne Werkzeuge."""

import unittest
from unittest import mock

from core import write_mode

REPLY = """<<<TEXT
Sehr geehrte Frau [Name],

vielen Dank für Ihre Nachricht. Den Termin bestätige ich gern.

Mit freundlichen Grüßen
TEXT>>>
HINWEISE:
- Anrede auf „Sie“ umgestellt.
- Platzhalter [Name] übernommen.
OPTIONEN: Betreff vorschlagen | Auf Englisch | Kürzer
"""


class ParseReplyTests(unittest.TestCase):
    def test_text_notes_options_split(self):
        r = write_mode.parse_reply(REPLY)
        self.assertTrue(r["text"].startswith("Sehr geehrte Frau [Name],"))
        self.assertTrue(r["text"].endswith("Mit freundlichen Grüßen"))
        self.assertNotIn("TEXT>>>", r["text"])
        self.assertEqual(len(r["notes"]), 2)
        # Modellvorschläge zuerst, „Kürzer“ nicht doppelt, auf 5 begrenzt.
        self.assertEqual(
            r["options"],
            ["Betreff vorschlagen", "Auf Englisch", "Kürzer", "Förmlicher", "Freundlicher"],
        )
        self.assertIn("KEINE Hinweise", write_mode.SYSTEM)
        # Abwertende Stellen sachlich formulieren und als Hinweis nennen.
        self.assertIn("Beleidigende, abwertende oder unsachliche Stellen", write_mode.SYSTEM)
        # Schreibauftrag ohne langen Ausgangstext: vollständiger Entwurf, keine Stummel.
        self.assertIn("Schreibauftrag/Entwurf ohne langen Ausgangstext", write_mode.SYSTEM)
        self.assertIn("nicht auf einen Ein-Satz-Stummel verkürzen", write_mode.SYSTEM)
        self.assertIn("[Platzhalter]", write_mode.SYSTEM)

    def test_no_notes_when_keine(self):
        r = write_mode.parse_reply("<<<TEXT\nHallo.\nTEXT>>>\nHINWEISE:\n- keine\nOPTIONEN: Kürzer")
        self.assertEqual(r["text"], "Hallo.")
        self.assertEqual(r["notes"], [])

    def test_without_markers_whole_reply_is_text(self):
        r = write_mode.parse_reply("Guten Tag,\n\nanbei der Bericht.\n\nHINWEISE:\n- keine\nOPTIONEN: Kürzer")
        self.assertEqual(r["text"], "Guten Tag,\n\nanbei der Bericht.")
        self.assertEqual(r["options"][0], "Kürzer")

    def test_cut_off_reply_keeps_text(self):
        r = write_mode.parse_reply("<<<TEXT\nErster Absatz.\nZweiter Abs")
        self.assertEqual(r["text"], "Erster Absatz.\nZweiter Abs")
        self.assertEqual(r["options"], list(write_mode.BASE_OPTIONS))

    def test_question_when_no_text(self):
        r = write_mode.parse_reply("FRAGE: Welchen Text soll ich überarbeiten?")
        self.assertEqual(r["question"], "Welchen Text soll ich überarbeiten?")

    def test_variants_of_base_options_merge(self):
        self.assertEqual(
            write_mode.merge_options(["Etwas förmlicher", "Noch kürzer"])[:2], ["Kürzer", "Förmlicher"]
        )
        opts = write_mode.merge_options(["Förmlicher Ton", "Kürzer fassen", "Als E-Mail", "Als Notiz"])
        self.assertEqual(opts, ["Als E-Mail", "Als Notiz", "Kürzer", "Förmlicher", "Freundlicher"])

    def test_bad_options_dropped(self):
        opts = write_mode.merge_options(
            ["(z. B. Betreff)", "Das ist ein viel zu langer Vorschlag für einen Knopf", "auf englisch"]
        )
        self.assertIn("Auf englisch", opts)
        self.assertFalse(any("Betreff" in o for o in opts))
        self.assertFalse(any("viel zu lang" in o for o in opts))


class RunWriteTests(unittest.TestCase):
    def test_one_call_no_tools_trace_carries_options(self):
        with mock.patch.object(write_mode.llm, "chat", return_value=REPLY) as chat:
            res = write_mode.run_write("hallo frau x termin passt", conversation_history=[])
        self.assertEqual(chat.call_count, 1)
        self.assertEqual(res["tool_calls"], [])
        self.assertTrue(res["answer"].startswith("Sehr geehrte"))
        self.assertEqual(res["trace"]["mode"], "write")
        self.assertIn("Betreff vorschlagen", res["trace"]["write"]["options"])
        self.assertNotIn("sources", res["trace"].get("write") or {})

    def test_follow_up_sends_last_version(self):
        hist = [
            {"role": "user", "content": "text bitte glätten"},
            {"role": "assistant", "content": "Erste Fassung des Textes."},
        ]
        with mock.patch.object(write_mode.llm, "chat", return_value="<<<TEXT\nKurz.\nTEXT>>>") as chat:
            write_mode.run_write("Kürzer", conversation_history=hist)
        user_payload = chat.call_args[0][1]
        self.assertIn("Erste Fassung des Textes.", user_payload)
        self.assertIn("Aktuelle Nachricht:\nKürzer", user_payload)

    def test_greeting_is_not_smalltalk(self):
        with mock.patch.object(write_mode.llm, "chat", return_value="<<<TEXT\nHallo Herr [Name],\nTEXT>>>") as chat:
            res = write_mode.run_write("Hallo Herr Muster, danke")
        self.assertEqual(chat.call_count, 1)
        self.assertIn("Write", chat.call_args[0][0])
        self.assertEqual(res["answer"], "Hallo Herr [Name],")

    def test_question_has_no_write_card(self):
        with mock.patch.object(write_mode.llm, "chat", return_value="FRAGE: Welcher Text?"):
            res = write_mode.run_write("Kürzer")
        self.assertEqual(res["answer"], "Welcher Text?")
        self.assertIsNone(res["trace"]["write"])

    def test_llm_failure_is_friendly(self):
        with mock.patch.object(write_mode.llm, "chat", side_effect=RuntimeError("boom")):
            res = write_mode.run_write("Text")
        self.assertFalse(res["ok"])
        self.assertNotIn("boom", res["answer"])


if __name__ == "__main__":
    unittest.main()
