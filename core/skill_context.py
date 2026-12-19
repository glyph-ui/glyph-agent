"""Vom Nutzer gewählter Ablauf (Slash-Skill) für die Dauer einer Anfrage.

Die ACP-Brücke (glyph-ui) schickt bei „/name …“ die Skill-Anleitung als eigenes
Feld `skill: {name, text}`. Sie gehört in den System-Prompt, nicht in die
Nachricht: sonst landet die Anleitung als Suchanfrage in der Websuche und das
Modell hält sie für die Frage (Live-Test 2026-12-19).
"""
from contextlib import contextmanager
from contextvars import ContextVar
import re

MAX_TEXT = 6000
_skill = ContextVar("glyph_skill", default=None)


def normalize(raw):
    """dict {name, text} → (name, text) oder None."""
    if not isinstance(raw, dict):
        return None
    name = re.sub(r"[^a-z0-9_-]", "", str(raw.get("name") or "").lower())[:64]
    text = str(raw.get("text") or "").strip()
    if not name or not text:
        return None
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT].rstrip() + "\n…"
    return (name, text)


@contextmanager
def activate(raw):
    token = _skill.set(normalize(raw))
    try:
        yield
    finally:
        _skill.reset(token)


def current():
    return _skill.get()


def prompt_suffix() -> str:
    cur = _skill.get()
    if not cur:
        return ""
    name, text = cur
    return (
        f"\n\nGEWÄHLTER ABLAUF /{name} (vom Nutzer aufgerufen — befolge diese "
        f"Anleitung für das Gespräch; die Nachricht des Nutzers ist die Eingabe "
        f"dafür):\n{text}\n"
    )
