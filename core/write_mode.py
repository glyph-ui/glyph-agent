"""Write-Modus: Texte formulieren, nichts recherchieren.

Ein Modellaufruf mit kurzer Anweisung. Kein Tool-Loop, kein Vault, kein Web,
keine Quellen. Der Nutzer fügt einen Text oder Stichpunkte ein (optional mit
Auftrag: „als E-Mail“, „förmlicher“ …); zurück kommt der fertige Text, getrennt
von Hinweisen und anklickbaren Folgeaufträgen (UI: kopierbares Feld + Knöpfe).

Bewusst vor dem Tool-Loop abgezweigt: dort hielte die Smalltalk-Erkennung eine
E-Mail, die mit „Hallo Herr …“ beginnt, für einen Gruß.
"""

from __future__ import annotations

import re

from core import llm, log

# Immer anbietbare Folgeaufträge; die zum Text passenden des Modells stehen davor.
BASE_OPTIONS = ("Kürzer", "Förmlicher", "Freundlicher", "Ausführlicher")
MAX_OPTIONS = 5
MAX_NOTES = 3

SYSTEM = (
    "Du bist der Schreibassistent in Glyph (Modus Write). Du formulierst nur "
    "Texte: E-Mails, Berichte, Notizen, Protokolle, Nachrichten. Du recherchierst "
    "nicht, nutzt keine Werkzeuge und nennst keine Quellen.\n\n"
    "Regeln:\n"
    "- Nur Text ohne Auftrag: Rechtschreibung, Grammatik und Zeichensetzung "
    "korrigieren und flüssiger formulieren. Inhalt, Sprache, Ton, Anrede (du/Sie) "
    "und ungefähre Länge beibehalten.\n"
    "- Text mit Auftrag (z. B. „als E-Mail an den Kunden“, „als kurzer Bericht“, "
    "„Stichpunkte als Notiz“, „auf Englisch“): genau das umsetzen.\n"
    "- Schreibauftrag/Entwurf ohne langen Ausgangstext (z. B. Produktbeschreibung, "
    "Ankündigung, Einladung mit Vorgaben wie „max. 2 kurze Absätze“): einen "
    "vollständigen, substanziellen, sofort nutzbaren Entwurf im gewünschten Umfang "
    "und Format schreiben — nicht auf einen Ein-Satz-Stummel verkürzen. Konkrete "
    "fehlende Fakten (Namen, Preise, Termine) mit [Platzhalter] markieren.\n"
    "- Kurzer Folgeauftrag ohne neuen Text (z. B. „Kürzer“, „Förmlicher“): auf die "
    "letzte Fassung aus dem Verlauf anwenden.\n"
    "- Nichts erfinden: keine Namen, Daten, Zahlen, Fristen oder Zusagen, die nicht "
    "im Text stehen. Fehlt etwas Nötiges, setze einen Platzhalter in eckigen "
    "Klammern, z. B. [Datum] oder [Ansprechpartner].\n"
    "- Keine eigenen Schlussfolgerungen, Bewertungen, Forderungen oder "
    "Empfehlungen hinzufügen, außer der Auftrag verlangt es ausdrücklich.\n"
    "- Beleidigende, abwertende oder unsachliche Stellen (z. B. „dumme Fragen“, "
    "„nicht so intelligent“) nie übernehmen: das Anliegen bleibt, wird aber "
    "sachlich und höflich formuliert. Das ist eine inhaltliche Änderung und "
    "gehört in die HINWEISE. Nur wenn der Auftrag ausdrücklich den "
    "Originalwortlaut verlangt, bleibt er.\n"
    "- Platzhalter aus dem Eingangstext (z. B. [Name], [Firma]) unverändert "
    "übernehmen.\n"
    "- Kein Markdown (keine Sternchen, keine Rauten). Aufzählungen nur mit „- “, "
    "wenn der Text sie braucht. Bei E-Mails Anrede und Gruß, aber keinen Betreff, "
    "außer er ist verlangt.\n"
    "- Gibt es keinen Text zum Bearbeiten, antworte nur mit einer Zeile "
    "„FRAGE: …“ und bitte um den Text.\n\n"
    "Antworte genau in diesem Format, ohne Einleitung:\n"
    "<<<TEXT\n"
    "(der fertige Text)\n"
    "TEXT>>>\n"
    "HINWEISE:\n"
    "- (nur wenn du inhaltlich etwas geändert, ergänzt oder weggelassen oder einen "
    "Platzhalter gesetzt hast; höchstens 3, je ein kurzer Satz; sonst „- keine“. "
    "Korrekturen von Rechtschreibung, Grammatik, Zeichensetzung oder Stil sind "
    "KEINE Hinweise.)\n"
    "OPTIONEN: (2 bis 3 kurze, zu diesem Text passende Folgeaufträge, je höchstens "
    "3 Wörter, durch | getrennt, z. B. Betreff vorschlagen | Auf Englisch. Nichts, "
    "was der Text schon ist, und nicht Kürzer, Förmlicher, Freundlicher oder "
    "Ausführlicher – die gibt es immer.)"
)

_TEXT_RE = re.compile(r"<<<\s*TEXT\s*\n?(.*?)\n?\s*TEXT\s*>>>", re.S | re.I)
_OPEN_RE = re.compile(r"<<<\s*TEXT\s*\n?", re.I)
_NOTES_RE = re.compile(r"^\s*HINWEISE\s*:\s*(.*?)(?=^\s*OPTIONEN\s*:|\Z)", re.S | re.M | re.I)
_OPTIONS_RE = re.compile(r"^\s*OPTIONEN\s*:\s*(.+)$", re.M | re.I)
_QUESTION_RE = re.compile(r"^\s*FRAGE\s*:\s*(.+)", re.S | re.I)
_NONE_RE = re.compile(r"^(keine|keine\.|–|-|none|n/a)$", re.I)


def _clean_notes(block: str) -> list[str]:
    notes = []
    for line in (block or "").splitlines():
        s = line.strip().lstrip("-•*").strip()
        if not s or _NONE_RE.match(s) or s.startswith("("):
            continue
        notes.append(s)
    return notes[:MAX_NOTES]


def _clean_option(s: str) -> str:
    if re.match(r"^\s*(\(|z\.\s*B\.)", s or "", re.I):
        return ""  # Beispiel aus der Anweisung, kein echter Vorschlag
    s = re.sub(r"[\"„“”*()\[\]]", "", s or "").strip().rstrip(".").strip()
    if not s or len(s) > 30 or len(s.split()) > 4:
        return ""
    return s[0].upper() + s[1:]


_SOFTENERS = {"etwas", "noch", "viel", "deutlich", "bitte"}


def _option_key(opt: str) -> str:
    """Erstes Wort als Schlüssel: „Kürzer fassen“ ist dasselbe wie „Kürzer“,
    „Etwas förmlicher“ dasselbe wie „Förmlicher“."""
    words = [w.casefold().rstrip(":,") for w in (opt or "").split()]
    while len(words) > 1 and words[0] in _SOFTENERS:
        words = words[1:]
    return words[0] if words else ""


def merge_options(model_opts) -> list[str]:
    """Passende Vorschläge des Modells zuerst, dann die festen; ohne Doppel.

    Varianten der festen Knöpfe („Förmlicher Ton“) zählen als der feste Knopf.
    """
    base_keys = {_option_key(b) for b in BASE_OPTIONS}
    out, seen = [], set()
    for raw in [("m", o) for o in (model_opts or [])] + [("b", b) for b in BASE_OPTIONS]:
        src, val = raw
        opt = _clean_option(val)
        key = opt.casefold()
        if not opt or key in seen or _option_key(opt) in seen:
            continue
        if src == "m" and _option_key(opt) in base_keys:
            continue
        seen.add(key)
        if src == "b":
            seen.add(_option_key(opt))
        out.append(opt)
        if len(out) >= MAX_OPTIONS:
            break
    return out


def parse_reply(reply: str) -> dict:
    """Zerlegt die Modellantwort in text / notes / options (oder question).

    Hält sich das Modell nicht ans Format, ist die ganze Antwort der Text —
    abzüglich angehängter HINWEISE-/OPTIONEN-Zeilen.
    """
    raw = (reply or "").strip()
    q = _QUESTION_RE.match(raw)
    if q and "<<<" not in raw:
        return {"question": q.group(1).strip(), "text": "", "notes": [], "options": []}

    m = _TEXT_RE.search(raw)
    if m:
        text = m.group(1)
        tail = raw[m.end():]
    else:
        # Öffnende Marke ohne schließende (abgeschnitten) oder gar keine Marke.
        body = _OPEN_RE.sub("", raw, count=1)
        cut = re.search(r"^\s*(HINWEISE|OPTIONEN)\s*:", body, re.M | re.I)
        text = body[: cut.start()] if cut else body
        tail = body[cut.start():] if cut else ""
    text = re.sub(r"\n?\s*TEXT\s*>>>\s*$", "", text.strip()).strip()

    notes_m = _NOTES_RE.search(tail)
    notes = _clean_notes(notes_m.group(1)) if notes_m else []
    opts_m = _OPTIONS_RE.search(tail)
    model_opts = [o for o in re.split(r"\s*\|\s*", opts_m.group(1))] if opts_m else []
    return {"text": text, "notes": notes, "options": merge_options(model_opts)}


def _user_payload(message: str, conversation_history, images):
    from core import history as chat_history

    prior, _ = chat_history.build_history_for_loop(message, conversation_history)
    user_text = message
    if prior:
        user_text = (
            "Bisheriger Verlauf (die letzte Assistenten-Antwort ist die aktuelle "
            "Fassung):\n\n"
            + chat_history.format_prior_block(prior)
            + "\n\n---\nAktuelle Nachricht:\n"
            + message
        )
    if images:
        from core.providers.openrouter import user_content_with_images

        return user_content_with_images(user_text, images), len(prior)
    return user_text, len(prior)


def _material(message: str) -> str:
    """Workflow-Anbindungen: Material aus angebundenen Ordnern und Web-Diensten.

    Ohne Anbindung (Ausgangsstand) bleibt Write ein reiner Modellaufruf.
    Ins Web gehen nur geplante, öffentliche Suchbegriffe — nie der Text selbst.
    """
    from core import workflow_scope

    if workflow_scope.base() != "write":
        return ""
    parts = []
    hits = workflow_scope.folder_context(message, top_k=4)
    if hits:
        parts.append("Aus angebundenen Ordnern:\n" + workflow_scope.folder_block(hits))
    if not workflow_scope.web_off():
        try:
            from core import web
            from core.swarm import _parse_queries

            plan = llm.chat(
                "Gib 1–2 öffentliche Web-Suchanfragen zum Thema dieses Schreibauftrags. "
                "Keine Namen, Firmen oder privaten Daten. "
                'Nur JSON: {"queries": ["..."]}.',
                str(message or "")[:2000],
                temperature=0.1,
                kind="agent",
            )
            rows = []
            for q in _parse_queries(plan, "", limit=2):
                if not q:
                    continue
                rows.extend(web.web_search(q, count=3, source="both", attach_top=0) or [])
            web_lines = [
                f"- {r.get('title') or ''} — {r.get('url')}\n  {str(r.get('snippet') or '')[:300]}"
                for r in rows if isinstance(r, dict) and r.get("url")
            ][:6]
            if web_lines:
                parts.append("Aus dem Web:\n" + "\n".join(web_lines))
        except Exception as e:
            log.log("write_web_fail", error=str(e)[:200])
    return "\n\n".join(parts)


def _finish_reason() -> str:
    try:
        from core.providers.openrouter import last_finish

        return last_finish() or ""
    except Exception:
        return ""


def run_write(message: str, conversation_history=None, images=None) -> dict:
    """Ein Schreibauftrag → {answer, trace{mode, write{notes, options}}, …}."""
    from core import tool_loop

    try:
        from core.providers.openrouter import reset_finish

        reset_finish()
    except Exception:
        pass

    user_payload, prior_n = _user_payload(message, conversation_history, images)
    material = _material(message)
    if material:
        extra = "\n\n---\nMaterial (nur verwenden, wo es passt; nichts erfinden):\n" + material
        if isinstance(user_payload, list):
            user_payload = list(user_payload) + [{"type": "text", "text": extra}]
        else:
            user_payload = user_payload + extra
    try:
        from . import workflow_scope as _wfs

        reply = llm.chat(SYSTEM + _wfs.prompt_suffix(), user_payload, temperature=0.3, kind="agent")
    except Exception as e:
        log.log("write_llm_fail", error=str(e)[:200])
        steps = [{"step": "answer", "status": "error", "detail": "write"}]
        trace = tool_loop._build_trace([], [], steps=steps)
        trace["mode"] = "write"
        return {
            "ok": False,
            "answer": "Das Modell hat gerade nicht geantwortet. Bitte noch einmal senden.",
            "rounds": 1,
            "tool_calls": [],
            "trace": trace,
        }

    parsed = parse_reply(reply)
    truncated = _finish_reason() == "length"
    if truncated:
        parsed["notes"] = (parsed.get("notes") or [])[: MAX_NOTES - 1] + [
            "Der Text war zu lang für eine Antwort und ist am Ende abgeschnitten."
        ]

    steps = [{"step": "answer", "status": "success", "detail": "write"}]
    trace = tool_loop._build_trace([], [], steps=steps)
    trace["mode"] = "write"
    if parsed.get("question"):
        answer = parsed["question"]
        # Rückfrage ist kein Text zum Kopieren: normale Antwort ohne Feld.
        trace["write"] = None
    else:
        answer = parsed["text"] or (reply or "").strip()
        trace["write"] = {"notes": parsed["notes"], "options": parsed["options"]}

    log.log(
        "write_mode",
        chars_in=len(message or ""),
        chars_out=len(answer),
        prior_msgs=prior_n,
        notes=len(parsed.get("notes") or []),
        question=bool(parsed.get("question")),
        truncated=truncated,
    )
    return {"ok": True, "answer": answer, "rounds": 1, "tool_calls": [], "trace": trace}
