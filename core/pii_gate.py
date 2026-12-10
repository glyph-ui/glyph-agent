# -*- coding: utf-8 -*-
"""
PII-Gate — schwärzt Personendaten, bevor Text an ein Cloud-Modell geht,
und setzt sie in der Antwort lokal wieder ein.

Pragmatische Stufe: nur Regeln (Regex), kein Modell, kein Dienst.

    mask("Frau Erika Muster, Tel. 0521 1234567")
        → "Frau [PERSON_1], Tel. [TEL_1]"
    unmask("Ruf [PERSON_1] an")  → "Ruf Erika Muster an"

Erkannt werden:
  - E-Mail-Adressen                       → [EMAIL_n]
  - IBANs (mit Prüfziffer geprüft)        → [IBAN_n]
  - Telefonnummern (deutsches Format)     → [TEL_n]
  - Namen nach Anrede (Herr/Frau/Dr. …)   → Anrede bleibt, Name → [PERSON_n]
  - Firmentoken aus dsgvo.py              → [FIRMA_n]
  - lokale Begriffsliste (optional)       → [PERSON_n] / [FIRMA_n] / [GEHEIM_n]

Lokale Begriffsliste (NICHT im Repo): ~/.glyph/pii-terms.json
(oder Env PII_TERMS_FILE), Form:
    {"personen": ["…"], "firmen": ["…"], "geheim": ["…"]}
Damit werden auch Namen ohne Anrede erfasst.

Platzhalter sind prozessweit stabil: dieselbe Angabe bekommt immer denselben
Platzhalter, auch über mehrere Runden eines Gesprächs.

Schalter: Env PII_GATE=off schaltet das Gate ab (Default: an).
Gilt für °_Agent (Vault-Modus), nicht für ^_Code.
"""
from __future__ import annotations

import json
import os
import re
import threading

from .dsgvo import _TOKEN_RE as _FIRM_TOKEN_RE

_LOCAL_PROVIDERS = {"mlx", "ollama", "local"}
_MAX_ENTRIES = 20000

_lock = threading.Lock()
_fwd: dict = {}   # (art, original) -> platzhalter
_rev: dict = {}   # platzhalter -> original
_count: dict = {}  # art -> zähler

_terms_cache = {"path": None, "mtime": None, "rules": []}


# ---------------------------------------------------------------- Muster

_EMAIL_RE = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}\b")

# IBAN: Länderkürzel + 2 Prüfziffern + 11–30 Zeichen, optional in Vierergruppen.
_IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){2,7}(?:[ ]?[A-Z0-9]{1,3})?\b")

# Telefon: +49 / 0049 / führende 0, danach Ziffern mit Leerzeichen, / oder -.
# Punkte zählen nicht als Trenner (sonst träfe es Datumsangaben).
# Normnummern wie „VDE 0100-600“ sind keine Telefonnummern.
_PHONE_RE = re.compile(
    r"(?<![\w/.-])(?<!VDE )(?<!VDE-)(?:\+\d{2,3}|00\d{2,3}|\(0\d{2,5}\)|0\d{1,5})"
    r"(?:[ /-]?\d){5,13}(?![\w/-])"
)

# Anrede (bleibt stehen) + Name (wird ersetzt). Bis zu zwei großgeschriebene
# Wörter; optional Titel und Initiale dazwischen.
_PERSON_RE = re.compile(
    r"\b((?:Herrn?|Frau|Hr\.|Fr\.|Dr\.|Prof\.)\s+)"
    r"((?:(?:Dr|Prof)\.\s+)*(?:[A-ZÄÖÜ]\.\s+)?"
    r"[A-ZÄÖÜ][a-zäöüß]+(?:-[A-ZÄÖÜ][a-zäöüß]+)?"
    r"(?:\s+[A-ZÄÖÜ][a-zäöüß]{2,}(?:-[A-ZÄÖÜ][a-zäöüß]+)?)?)"
)

# Firmen mit Rechtsform: bis zu fünf Wörter vor GmbH/AG/KG/… („Muster Bau GmbH & Co. KG“).
_FIRM_WORD = (
    r"(?!(?:GmbH|gGmbH|PartG|mbB|mbH|AG|KGaA|KG|OHG|GbR|UG|SE|eG|Co\.?)(?![\w.]))"
    r"(?:[A-ZÄÖÜ0-9][\w.&'’+-]*|&|und)"
)
_FIRM_RE = re.compile(
    r"(?<![\w])(" + _FIRM_WORD + r"(?:\s+" + _FIRM_WORD + r"){0,4})\s+"
    r"(GmbH\s*&\s*Co\.?\s*KG|gGmbH|GmbH|PartG(?:\s*mbB)?|mbB|mbH|AG|KGaA|KG|OHG|GbR"
    r"|UG(?:\s*\(haftungsbeschränkt\))?|e\.\s?V\.|eG|SE|Ltd\.?|Inc\.?|S\.A\.|B\.V\.)(?![\w])"
)
# Satzanfänge, die keine Firma sind: „Der AG“ (= Arbeitgeber), „Die SE“, „Für Muster GmbH“.
_FIRM_LEAD_SKIP = frozenset(
    "der die das den dem des ein eine einer eines einem einen jeder jede jedes "
    "dieser diese dieses unser unsere ihr ihre sein seine laut gemäß gemaess für fuer "
    "bei von vom mit nach durch an am zu zum zur auch".split()
)

_PLACEHOLDER_RE = re.compile(r"\[(PERSON|EMAIL|TEL|IBAN|FIRMA|GEHEIM)_(\d+)\]", re.IGNORECASE)

# Neutrale, nicht umkehrbare Platzhalter für Ausgaben an Fremde (glyph-ui.com).
NEUTRAL = {
    "PERSON": "[Name]",
    "EMAIL": "[E-Mail]",
    "TEL": "[Telefon]",
    "IBAN": "[IBAN]",
    "FIRMA": "[Firma]",
    "GEHEIM": "[geschwärzt]",
}


# ---------------------------------------------------------------- Schalter

def enabled(kind: str = "agent", provider=None) -> bool:
    """Gate aktiv? Nicht bei ^_Code, nicht bei lokalen Modellen, nicht bei PII_GATE=off."""
    if str(os.environ.get("PII_GATE", "on")).strip().lower() in ("0", "off", "false", "no", "aus"):
        return False
    if str(kind or "agent").lower() == "code":
        return False
    name = str(getattr(provider, "provider_name", "") or "").lower()
    return name not in _LOCAL_PROVIDERS


# ---------------------------------------------------------------- Kern

def _placeholder(art: str, original: str) -> str:
    key = (art, original)
    with _lock:
        ph = _fwd.get(key)
        if ph:
            return ph
        if len(_fwd) >= _MAX_ENTRIES:
            _fwd.clear()
            _rev.clear()
            _count.clear()
        n = _count.get(art, 0) + 1
        _count[art] = n
        ph = f"[{art}_{n}]"
        _fwd[key] = ph
        _rev[ph] = original
        return ph


def _iban_ok(raw: str) -> bool:
    s = raw.replace(" ", "")
    if not (15 <= len(s) <= 34):
        return False
    moved = s[4:] + s[:4]
    digits = "".join(str(int(c, 36)) for c in moved)
    try:
        return int(digits) % 97 == 1
    except ValueError:
        return False


def _load_terms():
    path = os.path.expanduser(os.environ.get("PII_TERMS_FILE") or "~/.glyph/pii-terms.json")
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        _terms_cache.update(path=path, mtime=None, rules=[])
        return []
    if _terms_cache["path"] == path and _terms_cache["mtime"] == mtime:
        return _terms_cache["rules"]
    rules = []
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh) or {}
        for key, art in (("personen", "PERSON"), ("firmen", "FIRMA"), ("geheim", "GEHEIM")):
            terms = [str(t).strip() for t in (data.get(key) or []) if str(t).strip()]
            terms.sort(key=len, reverse=True)  # längere zuerst ("Anna Muster" vor "Anna")
            if terms:
                pat = r"(?<![\w])(?:" + "|".join(re.escape(t) for t in terms) + r")(?![\w])"
                rules.append((art, re.compile(pat, re.IGNORECASE)))
    except Exception:
        rules = []
    _terms_cache.update(path=path, mtime=mtime, rules=rules)
    return rules


def mask(text, stats: dict | None = None):
    """Ersetzt erkannte Personendaten durch Platzhalter. Nicht-Strings unverändert."""
    if not isinstance(text, str) or not text:
        return text
    stats = stats if stats is not None else {}

    def sub(art, regex, s, check=None):
        def repl(m):
            if check and not check(m.group(0)):
                return m.group(0)
            stats[art] = stats.get(art, 0) + 1
            return _placeholder(art, m.group(0))
        return regex.sub(repl, s)

    out = sub("EMAIL", _EMAIL_RE, text)
    out = sub("IBAN", _IBAN_RE, out, check=_iban_ok)
    out = sub("TEL", _PHONE_RE, out)
    for art, regex in _load_terms():
        out = sub(art, regex, out)
    out = sub("FIRMA", _FIRM_TOKEN_RE, out)

    def firm(m):
        # Firmenname = Wörter direkt vor der Rechtsform. Schnitt nach Artikel/
        # Präposition oder Satzende („§ 45 SGB X. Der AG“ ist keine Firma).
        spans = list(re.finditer(r"\S+", m.group(1)))
        cut = 0
        for i, w in enumerate(spans):
            word = w.group(0)
            if word.lower() in _FIRM_LEAD_SKIP or word.endswith((".", ":", ";", ",")):
                cut = i + 1
        while cut < len(spans) and spans[cut].group(0).lower() in ("und", "&"):
            cut += 1  # „… und Muster GmbH“: Verbindungswort gehört nicht zum Namen
        if cut >= len(spans):
            return m.group(0)  # „Der AG“ = Arbeitgeber, keine Firma
        start = spans[cut].start()
        stats["FIRMA"] = stats.get("FIRMA", 0) + 1
        name = m.group(1)[start:] + " " + m.group(2)
        return m.group(0)[:start] + _placeholder("FIRMA", name)
    out = _FIRM_RE.sub(firm, out)

    def person(m):
        stats["PERSON"] = stats.get("PERSON", 0) + 1
        return m.group(1) + _placeholder("PERSON", m.group(2))
    out = _PERSON_RE.sub(person, out)
    return out


def mask_payload(payload, stats: dict | None = None):
    """Wie mask(), auch für multimodale Listen ({"type": "text", "text": …})."""
    if isinstance(payload, list):
        out = []
        for part in payload:
            if isinstance(part, dict) and part.get("type") == "text":
                part = dict(part, text=mask(part.get("text"), stats))
            out.append(part)
        return out
    return mask(payload, stats)


def unmask(text):
    """Setzt Platzhalter wieder durch die Originale ein (lokal)."""
    if not isinstance(text, str) or "_" not in text:
        return text

    def repl(m):
        ph = f"[{m.group(1).upper()}_{m.group(2)}]"
        with _lock:
            return _rev.get(ph, m.group(0))
    return _PLACEHOLDER_RE.sub(repl, text)


# URL-kodierte Stücke (z. B. /api/vault/file?path=Audit%20Muster%20GmbH.pdf):
# dekodieren, schwärzen, wieder kodieren — sonst rutschen Namen in Links durch.
_URLENC_RE = re.compile(r"[^\s\"'<>()\[\]]*%[0-9A-Fa-f]{2}[^\s\"'<>()\[\]]*")


def anonymize(text):
    """Dauerhaft schwärzen für Ausgaben an Fremde: erkannte Angaben → [Name], [Firma] …

    Anders als mask() gibt es kein Zurück — die Originale verlassen den Mac nicht.
    """
    if not isinstance(text, str) or not text:
        return text

    def neutral(s):
        return _PLACEHOLDER_RE.sub(lambda m: NEUTRAL[m.group(1).upper()], mask(s))

    if "%" in text:
        from urllib.parse import quote, unquote

        def enc(m):
            raw = m.group(0)
            dec = unquote(raw)
            if dec == raw:
                return raw
            new = neutral(dec)
            return raw if new == dec else quote(new, safe="/:?=&#.,_-~+")
        text = _URLENC_RE.sub(enc, text)
    return neutral(text)


def anonymize_obj(obj):
    """anonymize() auf alle Texte in dict/list (Antwort, Quellen, Schritte)."""
    if isinstance(obj, str):
        return anonymize(obj)
    if isinstance(obj, dict):
        return {k: anonymize_obj(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [anonymize_obj(v) for v in obj]
    return obj


def reset():
    """Nur für Tests: Zuordnungen leeren."""
    with _lock:
        _fwd.clear()
        _rev.clear()
        _count.clear()
    _terms_cache.update(path=None, mtime=None, rules=[])
