# -*- coding: utf-8 -*-
"""
Workflow-Anbindungen: eigene Ordner, Web-Dienste und Modell je Workflow.

°_Agent hat vier Workflows (UI-Modi): Search, Write, Vault, Swarm.

  * Ordner: je Workflow ein eigener Kopf in ~/.glyph/vaults.json
    (heads.search / heads.write / heads.swarm). Vault nutzt weiter
    heads.agent — das sind die bisherigen °_Agent-Rechte.
  * Web-Dienste (Exa, TinyFish) und Modell: ~/.glyph/workflows.json.

Während einer Anfrage gilt der Workflow über activate() (Kontext-lokal wie
web_surface). Ohne aktiven Workflow (Jobs, Kompatibilität) gilt °_Agent.

Copyright (c) 2026 Alexander Hubert · SPDX-License-Identifier: MIT
"""
from __future__ import annotations

import contextvars
import json
import os
import threading
from contextlib import contextmanager

# Workflows mit eigenem Ordner-Kopf. Vault teilt sich den Kopf mit °_Agent.
FOLDER_HEADS = ("search", "write", "swarm")
WORKFLOWS = ("search", "write", "vault", "swarm")
SERVICES = ("exa", "tinyfish")

# Bisheriges Verhalten als Ausgangsstand: Search und Swarm suchen über beide
# Dienste, Write und Vault ohne Web. Kein Workflow hat ein eigenes Modell.
DEFAULTS = {
    "search": {"services": ["exa", "tinyfish"], "model": ""},
    "write": {"services": [], "model": ""},
    "vault": {"services": [], "model": ""},
    "swarm": {"services": ["exa", "tinyfish"], "model": ""},
}

_workflow = contextvars.ContextVar("glyph_workflow", default="")
_lock = threading.Lock()


def _store_path() -> str:
    base = os.environ.get("GLYPH_WORKFLOWS_FILE")
    if base:
        return base
    return os.path.join(os.path.expanduser("~/.glyph"), "workflows.json")


def normalize_workflow(value) -> str:
    wf = str(value or "").strip().lower()
    return wf if wf in WORKFLOWS else ""


@contextmanager
def activate(workflow):
    """Für die Dauer einer Anfrage: welcher Workflow läuft ("" = °_Agent allgemein)."""
    token = _workflow.set(normalize_workflow(workflow))
    try:
        yield
    finally:
        _workflow.reset(token)


def current() -> str:
    return _workflow.get()


def head() -> str:
    """Ordner-Kopf des laufenden Workflows: search|write|swarm, sonst agent."""
    wf = current()
    return wf if wf in FOLDER_HEADS else "agent"


def _normalize_entry(wf: str, raw) -> dict:
    base = dict(DEFAULTS[wf])
    if not isinstance(raw, dict):
        return {"services": list(base["services"]), "model": base["model"]}
    services = raw.get("services", base["services"])
    if not isinstance(services, list):
        services = base["services"]
    clean = [s for s in SERVICES if s in {str(x).strip().lower() for x in services}]
    model = str(raw.get("model") or "").strip()[:200]
    return {"services": clean, "model": model}


def load() -> dict:
    """Alle Workflows mit Diensten und Modell (fehlende Datei = Ausgangsstand)."""
    try:
        with open(_store_path(), encoding="utf-8") as fh:
            raw = json.load(fh) or {}
    except Exception:
        raw = {}
    items = raw.get("workflows") if isinstance(raw, dict) else None
    items = items if isinstance(items, dict) else {}
    return {wf: _normalize_entry(wf, items.get(wf)) for wf in WORKFLOWS}


def update(wf, patch) -> dict:
    """Dienste und/oder Modell eines Workflows ändern; liefert alle Workflows."""
    wf = normalize_workflow(wf)
    if not wf:
        raise ValueError("Unbekannter Workflow")
    if not isinstance(patch, dict):
        raise ValueError("Änderung fehlt")
    with _lock:
        data = load()
        entry = dict(data[wf])
        if "services" in patch:
            if wf == "vault":
                raise ValueError("Vault nutzt keine Web-Dienste")
            entry["services"] = patch["services"]
        if "model" in patch:
            entry["model"] = patch["model"]
        data[wf] = _normalize_entry(wf, entry)
        path = _store_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"workflows": data}, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    return data


def settings(wf=None) -> dict:
    wf = normalize_workflow(wf if wf is not None else current())
    if not wf:
        return {"services": list(SERVICES), "model": ""}
    return load()[wf]


def services() -> list:
    """Erlaubte Web-Dienste des laufenden Workflows (ohne Workflow: beide)."""
    return list(settings().get("services") or [])


def web_source(requested="both"):
    """Websuche-Quelle für web.web_search, eingeschränkt auf die Dienste des Workflows.

    None = dieser Workflow darf nicht ins Web.
    """
    src = str(requested or "both").strip().lower()
    wanted = set(SERVICES) if src == "both" else {src}
    allowed = [s for s in services() if s in wanted]
    if not allowed:
        return None
    return "both" if len(allowed) == 2 else allowed[0]


def web_off() -> bool:
    return current() != "" and not services()


def model() -> str:
    """Eigenes Modell des laufenden Workflows ("" = Modell von °_Agent)."""
    if not current():
        return ""
    return str(settings().get("model") or "")


def folder_paths() -> list:
    """Ordner des laufenden Workflows (Vault/°_Agent: die bisherigen)."""
    from . import vaults_registry as _vr

    return list(_vr.paths_for_agent() or [])


def has_folders() -> bool:
    return bool(folder_paths())


def denied(path) -> bool:
    """True, wenn ein eigener Workflow (Search/Write/Swarm) diesen Pfad nicht sehen darf.

    Vault und °_Agent allgemein: immer False (dort gelten die bisherigen Rechte).
    """
    if head() == "agent" or not path:
        return False
    try:
        from .vault_scope import path_in_roots

        return not path_in_roots(path, folder_paths())
    except Exception:
        return True  # im Zweifel sperren


def folder_context(query, top_k=5, chars=700) -> list:
    """Treffer aus den angebundenen Ordnern des laufenden Workflows (für Write/Swarm).

    Privat-Ordner und nicht angebundene Ordner bleiben draußen.
    """
    if head() == "agent" or not str(query or "").strip() or not has_folders():
        return []
    try:
        from . import retrieval
        from .vault_scope import is_private_hit

        res = retrieval.vault_find(str(query)[:500], top_k=top_k, roots=folder_paths()) or {}
    except Exception:
        return []
    out = []
    for r in res.get("results") or []:
        p = (r or {}).get("path")
        if not p or denied(p) or is_private_hit(p):
            continue
        out.append({
            "path": str(p),
            "title": str(r.get("title") or p)[:200],
            "text": str(r.get("text") or "")[:chars],
        })
    return out


def folder_block(hits) -> str:
    return "\n".join(f"- {h['title']} — {h['path']}\n  {h['text']}" for h in hits or [])
