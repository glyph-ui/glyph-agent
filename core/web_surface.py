# -*- coding: utf-8 -*-
"""
Web-Fläche (glyph-ui.com) — Fremde bekommen Archivinhalte, aber ohne Namen/Firmen.

Die UI kennzeichnet Anfragen von glyph-ui.com mit `surface: "web"` (Chat-Body,
/vault/find) bzw. `surface=web` (/vault/file). Für diese Anfragen gilt:

  1. Nur freigegebene Sammlungen/Ordner aus ~/.glyph-ui/web-scope.json
     (gleiche Regeln wie glyph-ui/server/webScope.mjs) — auch im Chat.
  2. Alles, was zurückgeht, wird mit pii_gate.anonymize_obj dauerhaft
     geschwärzt (siehe server.py).

Der Desktop (Admin) ist nicht betroffen.

Copyright (c) 2026 Alexander Hubert · SPDX-License-Identifier: MIT
"""
from __future__ import annotations

import contextvars
import json
import os
import unicodedata
from contextlib import contextmanager

_surface = contextvars.ContextVar("glyph_surface", default="desk")

DEFAULT_SCOPE = {
    "vaults": ["ASI, BS. UWS, QM, EM"],
    "denyPaths": [
        "00 Arbeitsfluss/Eingang",
        "00 Arbeitsfluss/Fertig",
        "99 Zwischenablage",
        "Vorlagen/Jobs",
    ],
}


def is_web_value(value) -> bool:
    return str(value or "").strip().lower() == "web"


@contextmanager
def activate(surface):
    """Für die Dauer einer Anfrage: Web-Fläche ja/nein (Thread-/Kontext-lokal)."""
    token = _surface.set("web" if is_web_value(surface) else "desk")
    try:
        yield
    finally:
        _surface.reset(token)


def is_web() -> bool:
    return _surface.get() == "web"


def _scope_file():
    base = os.environ.get("GLYPH_UI_STATE_DIR") or os.path.join(os.path.expanduser("~"), ".glyph-ui")
    return os.path.join(base, "web-scope.json")


def load_scope():
    """web-scope.json lesen (pro Aufruf, wie in der UI); fehlt sie, gilt der Anfangsstand."""
    try:
        with open(_scope_file(), encoding="utf-8") as fh:
            raw = json.load(fh) or {}
    except Exception:
        raw = {}

    def lst(v):
        return [str(s).strip() for s in v if str(s).strip()] if isinstance(v, list) else None

    v = lst(raw.get("vaults"))
    d = lst(raw.get("denyPaths"))
    return {
        "vaults": v if v is not None else list(DEFAULT_SCOPE["vaults"]),
        "denyPaths": d if d is not None else list(DEFAULT_SCOPE["denyPaths"]),
    }


def _norm(p) -> str:
    out = []
    for seg in str(p or "").replace("\\", "/").split("/"):
        if not seg or seg == ".":
            continue
        if seg == "..":
            if not out:
                return ""
            out.pop()
            continue
        out.append(seg)
    # macOS liefert Umlaute zerlegt (NFD), getippte Pfade sind meist NFC.
    # Ohne Angleich griff eine Sperre auf „…/Büro.pdf“ nur in einer Form.
    return unicodedata.normalize("NFC", "/".join(out))


def _vault_roots():
    roots = []
    try:
        from . import vaults_registry as _vr

        for v in _vr.list_vaults():
            rp = v.get("path") if isinstance(v, dict) else None
            if rp:
                roots.append(os.path.realpath(os.path.expanduser(rp)))
    except Exception:
        pass
    if not roots:
        try:
            from . import config

            roots = [os.path.realpath(r) for r in (getattr(config, "VAULT_PATHS", None) or []) if r]
        except Exception:
            roots = []
    return roots


def vault_names():
    return {os.path.basename(r) for r in _vault_roots()}


def _to_vault_rel(path) -> str:
    """„/Sammlung/rel“, „Sammlung/rel“ oder Abs-Pfad → „Sammlung/rel“ ("" = unbekannt)."""
    p = str(path or "")
    norm = _norm(p)
    if norm and norm.split("/", 1)[0] in vault_names():
        return norm
    if os.path.isabs(p):
        real = os.path.realpath(p)
        roots = _vault_roots()
        owner = max((r for r in roots if real == r or real.startswith(r + os.sep)), key=len, default=None)
        if not owner:
            return ""
        return _norm(os.path.join(os.path.basename(owner), os.path.relpath(real, owner)))
    return norm


def path_allowed(path, scope=None) -> bool:
    """Darf die Web-Fläche diesen Pfad sehen? („/Sammlung/rel“, „Sammlung/rel“ oder Abs-Pfad)."""
    scope = scope or load_scope()
    rel = _to_vault_rel(path)
    if not rel:
        return False
    vault = rel.split("/", 1)[0]
    if vault not in scope["vaults"]:
        return False
    rest = rel[len(vault) + 1:]
    for d in scope["denyPaths"]:
        dd = _norm(d)
        if dd and (rest == dd or rest.startswith(dd + "/")):
            return False
    return True


def _workflow_denied(path) -> bool:
    """Eigene Ordner je Workflow (core/workflow_scope.py) — gilt auf Desktop und Web."""
    try:
        from . import workflow_scope as _wfs

        return _wfs.denied(path)
    except Exception:
        return True


def denied(path) -> bool:
    """True bei Web-Anfragen und nicht freigegebenem Pfad, oder wenn der laufende
    Workflow (Search/Write/Swarm) diesen Ordner nicht angebunden hat."""
    if _workflow_denied(path):
        return True
    if not is_web():
        return False
    try:
        return not path_allowed(path)
    except Exception:
        return True  # im Zweifel sperren


def denied_rel(relpath) -> bool:
    """Wie denied(), aber nur für „Sammlung/rel“-Pfade mit bekanntem Sammlungsnamen.

    vault_tools._is_blocked bekommt auch vault-interne Pfade ohne Präfix; die
    lassen sich hier nicht zuordnen und bleiben den übrigen Prüfungen überlassen.
    """
    norm0 = _norm(relpath)
    if norm0 and norm0.split("/", 1)[0] in vault_names() and _workflow_denied(norm0):
        return True
    if not is_web():
        return False
    try:
        norm = _norm(relpath)
        if not norm or norm.split("/", 1)[0] not in vault_names():
            return False
        return not path_allowed(norm)
    except Exception:
        return True


# Werkzeuge, die auf glyph-ui.com erlaubt sind: suchen und lesen in freigegebenen
# Sammlungen, Web-Recherche, Zusammenfassen, Betriebsanweisung als Datei. Alles
# andere (Mail, Nachrichten, Schreiben, Wiki, Obsidian, Zeitreisen im Index)
# bleibt dem Desktop vorbehalten — vorher bekam die Web-Fläche alle Werkzeuge
# angeboten, auch MailRead und MessageSend (Prüfung 2026-12-12).
WEB_ALLOWED_TOOLS = frozenset({
    "VaultFind",
    "VaultRecall",
    "VaultSearch",
    "ListVaultDir",
    "ReadNote",
    "ReadPdf",
    "ReadDoc",
    "WebSearch",
    "BrowseUrl",
    "FetchUrl",
    "ExtractUrl",
    "Summarize",
    "ChatDatei",
})


def tool_allowed(name) -> bool:
    """True, wenn das Werkzeug hier laufen darf. Desktop: immer True."""
    if not is_web():
        return True
    return str(name or "") in WEB_ALLOWED_TOOLS
