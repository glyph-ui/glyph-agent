# -*- coding: utf-8 -*-
"""PII-Gate: Schwärzen vor dem Cloud-Call, Zurücksetzen danach.

Nur erfundene Beispieldaten (Repo ist öffentlich).
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import llm, pii_gate


class FakeProvider:
    provider_name = "openrouter"

    def __init__(self, reply="ok"):
        self.reply = reply
        self.seen = []

    def chat(self, system, user, temperature=0.3, num_ctx=8192, timeout=None):
        self.seen.append((system, user))
        return self.reply(system, user) if callable(self.reply) else self.reply


class MaskTests(unittest.TestCase):
    def setUp(self):
        pii_gate.reset()
        self._env = mock.patch.dict(os.environ, {"PII_TERMS_FILE": "/nonexistent/pii.json"})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        pii_gate.reset()

    def test_email_phone_iban(self):
        text = (
            "Kontakt: erika.muster@example.org, Tel. 0521 1234567 oder +49 170 1234567. "
            "IBAN DE89 3704 0044 0532 0130 00."
        )
        out = pii_gate.mask(text)
        for secret in ("erika.muster@example.org", "0521 1234567", "170 1234567", "3704 0044"):
            self.assertNotIn(secret, out)
        self.assertIn("[EMAIL_1]", out)
        self.assertIn("[IBAN_1]", out)
        self.assertEqual(pii_gate.unmask(out), text)

    def test_invalid_iban_untouched(self):
        text = "Nummer DE00 1234 5678 9012 3456 78 ist keine gültige IBAN."
        self.assertNotIn("[IBAN_", pii_gate.mask(text))

    def test_person_keeps_salutation(self):
        out = pii_gate.mask("Schreiben an Frau Dr. Erika Muster und Herrn Max Beispiel.")
        self.assertIn("Frau [PERSON_1]", out)
        self.assertIn("Herrn [PERSON_2]", out)
        self.assertNotIn("Muster", out)
        self.assertNotIn("Beispiel", out)

    def test_dates_norms_paragraphs_untouched(self):
        text = "Frist bis 01.02.2027, VDE 0100-600, § 45 Abs. 2 SGB X, DIN EN ISO 9001:2015, 33602 Bielefeld."
        self.assertEqual(pii_gate.mask(text), text)

    def test_same_value_same_placeholder(self):
        a = pii_gate.mask("Frau Muster")
        b = pii_gate.mask("Antwort an Frau Muster")
        self.assertIn("[PERSON_1]", a)
        self.assertIn("[PERSON_1]", b)

    def test_unmask_tolerates_case(self):
        out = pii_gate.mask("Herr Beispiel")
        self.assertEqual(pii_gate.unmask(out.replace("PERSON", "Person")), "Herr Beispiel")

    def test_unknown_placeholder_kept(self):
        self.assertEqual(pii_gate.unmask("siehe [PERSON_99]"), "siehe [PERSON_99]")

    def test_local_terms_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "pii-terms.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"personen": ["Muster", "Erika Muster"], "firmen": ["Beispiel GmbH"]}, fh)
            with mock.patch.dict(os.environ, {"PII_TERMS_FILE": path}):
                out = pii_gate.mask("Erika Muster arbeitet bei der Beispiel GmbH; Muster sagt ja.")
        self.assertNotIn("Muster", out)
        self.assertNotIn("Beispiel GmbH", out)
        self.assertIn("[FIRMA_1]", out)

    def test_multimodal_payload(self):
        payload = [{"type": "text", "text": "Frau Muster"}, {"type": "image_url", "image_url": {"url": "x"}}]
        out = pii_gate.mask_payload(payload)
        self.assertEqual(out[0]["text"], "Frau [PERSON_1]")
        self.assertEqual(out[1], payload[1])


class LlmIntegrationTests(unittest.TestCase):
    def setUp(self):
        pii_gate.reset()
        self._env = mock.patch.dict(os.environ, {"PII_TERMS_FILE": "/nonexistent/pii.json", "PII_GATE": "on"})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        pii_gate.reset()

    def test_cloud_sees_placeholders_user_sees_names(self):
        def reply(system, user):
            # Modell antwortet mit dem Platzhalter, den es gesehen hat.
            return 'Bitte Frau [PERSON_1] anrufen. {"tool": "ReadFile", "path": "/V/[PERSON_1].md"}'

        fake = FakeProvider(reply)
        with mock.patch.object(llm, "get_provider", return_value=fake):
            out = llm.chat("System", "Was schrieb Frau Muster? Mail: erika@example.org")
        sent_system, sent_user = fake.seen[0]
        self.assertNotIn("Muster", sent_user)
        self.assertNotIn("erika@example.org", sent_user)
        self.assertIn("Bitte Frau Muster anrufen.", out)
        self.assertIn("/V/Muster.md", out)

    def test_code_mode_not_masked(self):
        fake = FakeProvider("ok")
        with mock.patch.object(llm, "get_provider", return_value=fake):
            llm.chat("System", "Frau Muster", kind="code")
        self.assertEqual(fake.seen[0][1], "Frau Muster")

    def test_switch_off(self):
        fake = FakeProvider("ok")
        with mock.patch.dict(os.environ, {"PII_GATE": "off"}), \
                mock.patch.object(llm, "get_provider", return_value=fake):
            llm.chat("System", "Frau Muster")
        self.assertEqual(fake.seen[0][1], "Frau Muster")

    def test_local_provider_not_masked(self):
        fake = FakeProvider("ok")
        fake.provider_name = "mlx"
        with mock.patch.object(llm, "get_provider", return_value=fake):
            llm.chat("System", "Frau Muster")
        self.assertEqual(fake.seen[0][1], "Frau Muster")



class AnonymizeTests(unittest.TestCase):
    """Dauerhafte Schwärzung für glyph-ui.com (keine Rückübersetzung)."""

    def setUp(self):
        pii_gate.reset()
        self._env = mock.patch.dict(os.environ, {"PII_TERMS_FILE": "/nonexistent/pii.json"})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        pii_gate.reset()

    def test_neutral_labels(self):
        out = pii_gate.anonymize("Herr Max Beispiel, max@example.org, 0521 1234567")
        self.assertEqual(out, "Herr [Name], [E-Mail], [Telefon]")

    def test_firms_with_legal_form(self):
        out = pii_gate.anonymize("Prüfung durch Muster Bau GmbH & Co. KG und Beispiel Technik AG.")
        self.assertNotIn("Muster", out)
        self.assertNotIn("Beispiel", out)
        self.assertEqual(out.count("[Firma]"), 2)

    def test_arbeitgeber_abbreviation_kept(self):
        text = "Der AG muss unterweisen; Pflichten des AG nach ArbSchG."
        self.assertEqual(pii_gate.anonymize(text), text)

    def test_firm_edge_cases(self):
        self.assertEqual(pii_gate.anonymize("§ 45 SGB X. Der AG muss unterweisen."), "§ 45 SGB X. Der AG muss unterweisen.")
        for text, leak in (("Beispiel & Söhne GmbH", "Beispiel"), ("Muster und Partner mbB", "Muster"),
                           ("Beispiel UG (haftungsbeschränkt)", "Beispiel")):
            self.assertNotIn(leak, pii_gate.anonymize(text))

    def test_url_encoded_names(self):
        out = pii_gate.anonymize("/api/vault/file?path=V%2FAudit%20Muster%20Bau%20GmbH.pdf")
        self.assertNotIn("Muster", out)
        self.assertIn("%5BFirma%5D", out)

    def test_obj_deep(self):
        obj = {"type": "answer", "text": "Frau Muster", "sources": [{"path": "V/Frau Muster.md"}]}
        out = pii_gate.anonymize_obj(obj)
        self.assertEqual(out["type"], "answer")
        self.assertEqual(out["text"], "Frau [Name]")
        self.assertEqual(out["sources"][0]["path"], "V/Frau [Name].md")


class WebSurfaceTests(unittest.TestCase):
    def setUp(self):
        from core import web_surface

        self.ws = web_surface
        self.tmp = tempfile.TemporaryDirectory()
        with open(os.path.join(self.tmp.name, "web-scope.json"), "w", encoding="utf-8") as fh:
            json.dump({"vaults": ["Wissen"], "denyPaths": ["Kunden", "A/B"]}, fh)
        self._env = mock.patch.dict(os.environ, {"GLYPH_UI_STATE_DIR": self.tmp.name})
        self._env.start()
        self._names = mock.patch.object(web_surface, "vault_names", return_value={"Wissen", "Privat"})
        self._names.start()

    def tearDown(self):
        self._names.stop()
        self._env.stop()
        self.tmp.cleanup()

    def test_path_rules(self):
        ok = self.ws.path_allowed
        self.assertTrue(ok("/Wissen/Normen/a.pdf"))
        self.assertTrue(ok("Wissen/A/x.md"))
        self.assertFalse(ok("Wissen/Kunden/x.pdf"))
        self.assertFalse(ok("Wissen/A/B/x.pdf"))
        self.assertFalse(ok("Privat/x.md"))
        self.assertFalse(ok("Wissen/../Privat/x.md"))

    def test_umlaut_paths_both_forms(self):
        import unicodedata as ud
        scope = {"vaults": ["Wissen"], "denyPaths": [ud.normalize("NFD", "A/Büro.pdf")]}
        for form in ("NFC", "NFD"):
            self.assertFalse(self.ws.path_allowed(ud.normalize(form, "Wissen/A/Büro.pdf"), scope))
        scope = {"vaults": ["Wissen"], "denyPaths": [ud.normalize("NFC", "A/Büro.pdf")]}
        for form in ("NFC", "NFD"):
            self.assertFalse(self.ws.path_allowed(ud.normalize(form, "Wissen/A/Büro.pdf"), scope))
        self.assertTrue(self.ws.path_allowed("Wissen/A/Bureau.pdf", scope))

    def test_denied_only_on_web(self):
        self.assertFalse(self.ws.denied("Privat/x.md"))  # Desktop: alles wie bisher
        with self.ws.activate("web"):
            self.assertTrue(self.ws.denied("Privat/x.md"))
            self.assertFalse(self.ws.denied("Wissen/Normen/a.pdf"))
            self.assertTrue(self.ws.denied_rel("Wissen/Kunden/x.pdf"))
            self.assertFalse(self.ws.denied_rel("Kunden/x.pdf"))  # ohne Sammlungspräfix: andere Prüfungen
        self.assertFalse(self.ws.is_web())


if __name__ == "__main__":
    unittest.main()
