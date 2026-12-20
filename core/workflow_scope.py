# -*- coding: utf-8 -*-
"""
Workflows von °_Agent als Baukasten.

Bausteine (``base``) sind die vier Abläufe im Code: Search, Write, Vault,
Swarm. Ein Workflow wird aus einem Baustein zusammengesteckt und hat eigenen
Namen, eigene Beschreibung, eigene Ordner, eigene Dienste, eigenes Modell und
eine eigene Anweisung im System-Prompt. Jeder Workflow lässt sich löschen —
auch die vier der Startbelegung (Kennungen search, write, vault, swarm).

  * Ordner: je Workflow ein Kopf in ~/.glyph/vaults.json (heads.<id>).
    Der Workflow „vault“ der Startbelegung nutzt heads.agent — die
    bisherigen °_Agent-Rechte; sein Löschen ändert an denen nichts.
  * Web-Dienste: Exa und TinyFish (offene Suche) sowie eigene Quellen, die
    die Suche auf bestimmte Websites begrenzen (Website-Liste + Suchmaschine).
  * Alles andere: ~/.glyph/workflows.json.

Während einer Anfrage gilt der Workflow über activate() (Kontext-lokal wie
web_surface). Ohne aktiven Workflow (Jobs, Kompatibilität) gilt °_Agent.

Copyright (c) 2026 Alexander Hubert · SPDX-License-Identifier: MIT
"""
from __future__ import annotations

import contextvars
import json
import os
import re
import secrets
import threading
from contextlib import contextmanager

BASES = ("search", "write", "vault", "swarm")
BUILTIN = BASES
ENGINES = ("exa", "tinyfish")
# Kompatibilität (ältere Aufrufer)
WORKFLOWS = BUILTIN
SERVICES = ENGINES
FOLDER_HEADS = ("search", "write", "swarm")

BUILTIN_LABELS = {"search": "Search", "write": "Write", "vault": "Vault", "swarm": "Swarm"}

# Bausteine: was der Ablauf im Code kann (fest, nur zur Auswahl).
MODULES = {
    "search": "Sucht im Web und in angebundenen Ordnern und antwortet mit Quellen.",
    "write": "Formuliert Texte wie E-Mails, Berichte oder Notizen; Ordner und Dienste liefern Material.",
    "vault": "Durchsucht Ordner und zeigt Fundstellen, die man in die nächste Frage mitnehmen kann.",
    "swarm": "Plant Suchanfragen, sucht in mehreren Quellen und schreibt einen Bericht mit Belegen.",
}

# Startbelegung: je Baustein ein Workflow, wie es vorher fest eingebaut war.
SEED_DESCRIPTIONS = {
    # Die Aufgabe eines Workflows: danach bestimmt der Modell-Scout, welche Tests zählen.
    "search": "Fragen mit Websuche beantworten: mehrere Suchen, Seiten lesen, "
              "Antwort auf Deutsch mit Belegen, nichts erfinden.",
    "write": "Vorgegebenen Text auf Deutsch umformulieren oder als Brief oder E-Mail fassen, "
             "Anweisungen genau befolgen; keine Recherche, keine Werkzeuge, keine neuen Fakten.",
    "vault": "In eigenen Ordnern suchen, lange PDFs lesen, Fundstellen wörtlich und genau "
             "wiedergeben, nichts erfinden.",
    "swarm": "Große Recherche in mehreren Schritten: planen, viele Quellen suchen und lesen, "
             "Ergebnisse zusammenführen, jede Aussage belegt.",
}
BUILTIN_SERVICES = {
    "exa": {"label": "Exa", "engine": "exa", "domains": []},
    "tinyfish": {"label": "TinyFish", "engine": "tinyfish", "domains": []},
}

# Bisheriges Verhalten als Ausgangsstand: Search und Swarm suchen über beide
# Dienste, Write und Vault ohne Web. Kein Workflow hat ein eigenes Modell.
DEFAULTS = {
    "search": {"services": ["exa", "tinyfish"], "model": ""},
    "write": {"services": [], "model": ""},
    "vault": {"services": [], "model": ""},
    "swarm": {"services": ["exa", "tinyfish"], "model": ""},
}

MAX_LABEL = 40
MAX_DESCRIPTION = 300
MAX_INSTRUCTIONS = 4000
MAX_DOMAINS = 20
MAX_CUSTOM = 40

_ID_RE = re.compile(r"^(wf|svc)-[a-z0-9-]{1,60}$")
_DOMAIN_RE = re.compile(r"^(?=.{3,120}$)([a-z0-9-]+\.)+[a-z]{2,}(/[a-z0-9._~/-]*)?$")

_workflow = contextvars.ContextVar("glyph_workflow", default="")
_lock = threading.Lock()
_cache = {"path": None, "mtime": None, "data": None}


def _store_path() -> str:
    base = os.environ.get("GLYPH_WORKFLOWS_FILE")
    if base:
        return base
    return os.path.join(os.path.expanduser("~/.glyph"), "workflows.json")


def is_custom_id(value) -> bool:
    return bool(_ID_RE.match(str(value or "")))


def _new_id(prefix: str, label: str, taken) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(label or "").strip().lower()).strip("-")[:40] or prefix
    for _ in range(20):
        cand = f"{prefix}-{slug}-{secrets.token_hex(2)}"
        if cand not in taken:
            return cand
    raise ValueError("Keine freie Kennung")


def _clean_label(raw, fallback="") -> str:
    text = re.sub(r"\s+", " ", str(raw or "")).strip()[:MAX_LABEL]
    return text or fallback


def _clean_domains(raw) -> list:
    if isinstance(raw, str):
        raw = re.split(r"[\s,;]+", raw)
    out = []
    for d in raw if isinstance(raw, list) else []:
        d = str(d or "").strip().lower()
        d = re.sub(r"^[a-z]+://", "", d).rstrip("/")
        if d.startswith("www."):
            d = d[4:]
        if d and _DOMAIN_RE.match(d) and d not in out:
            out.append(d)
    return out[:MAX_DOMAINS]


def _clean_engine(raw) -> str:
    e = str(raw or "both").strip().lower()
    return e if e in ("exa", "tinyfish", "both") else "both"


# ── Speicher ────────────────────────────────────────────────────────────────

def _normalize(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    svc_raw = raw.get("services") if isinstance(raw.get("services"), dict) else {}
    services = {k: dict(v) for k, v in BUILTIN_SERVICES.items()}
    for sid, s in svc_raw.items():
        if not is_custom_id(sid) or not sid.startswith("svc-") or not isinstance(s, dict):
            continue
        domains = _clean_domains(s.get("domains"))
        label = _clean_label(s.get("label"))
        if not domains or not label:
            continue
        services[sid] = {"label": label, "engine": _clean_engine(s.get("engine")), "domains": domains}

    wf_raw = raw.get("workflows") if isinstance(raw.get("workflows"), dict) else {}
    workflows = {}
    seeded = int(raw.get("version") or 1) >= 2
    if not seeded:
        # Ohne gespeicherten Baukasten: Startbelegung (ältere Datei: deren Werte).
        for wid in BUILTIN:
            workflows[wid] = _entry(wid, {**(wf_raw.get(wid) or {}), "base": wid}, services)
    for wid, w in wf_raw.items():
        if not isinstance(w, dict) or (wid in workflows):
            continue
        if wid not in BUILTIN and not (is_custom_id(wid) and wid.startswith("wf-")):
            continue
        if str(w.get("base") or (wid if wid in BUILTIN else "")).strip().lower() not in BASES:
            continue
        if w.get("enabled") is False:
            continue  # früher „ausgeblendet“ — im Baukasten gelöscht
        workflows[wid] = _entry(wid, w, services)

    order = raw.get("order") if isinstance(raw.get("order"), list) else []
    order = [x for x in order if x in workflows]
    for wid in workflows:
        if wid not in order:
            order.append(wid)
    return {"version": 2, "workflows": workflows, "order": order, "services": services}


def _entry(wid, raw, services) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    seed = wid in BUILTIN
    base = str(raw.get("base") or (wid if seed else "")).strip().lower()
    defaults = DEFAULTS[wid] if seed else {"services": [], "model": ""}
    svc = raw.get("services", defaults["services"])
    svc = svc if isinstance(svc, list) else defaults["services"]
    wanted = {str(x).strip().lower() for x in svc}
    # Baustein Vault sucht nur in Ordnern, nie im Web.
    clean = [] if base == "vault" else [s for s in services if s in wanted]
    desc = raw.get("description")
    if desc is None:
        desc = SEED_DESCRIPTIONS.get(wid, "") if seed else ""
    return {
        "label": _clean_label(raw.get("label"), BUILTIN_LABELS.get(wid, "Workflow")),
        "base": base,
        "description": str(desc or "").strip()[:MAX_DESCRIPTION],
        "services": clean,
        "model": str(raw.get("model") or "").strip()[:200],
        "instructions": str(raw.get("instructions") or "").strip()[:MAX_INSTRUCTIONS],
        # Nur der „vault“ der Startbelegung trägt die Rechte von °_Agent.
        "agent_rights": wid == "vault",
    }


def _read() -> dict:
    path = _store_path()
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = None
    if _cache["path"] == path and _cache["mtime"] == mtime and _cache["data"] is not None:
        return _cache["data"]
    raw = {}
    if mtime is not None:
        try:
            with open(path, encoding="utf-8") as fh:
                raw = json.load(fh) or {}
        except Exception:
            raw = {}
    data = _normalize(raw)
    _cache.update(path=path, mtime=mtime, data=data)
    return data


def _copy() -> dict:
    return json.loads(json.dumps(_read()))


def _write(data: dict) -> dict:
    data = _normalize(data)
    path = _store_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    disk = {
        "version": 2,
        "order": data["order"],
        "workflows": {
            k: {kk: vv for kk, vv in v.items() if kk != "agent_rights"}
            for k, v in data["workflows"].items()
        },
        "services": {k: v for k, v in data["services"].items() if k not in BUILTIN_SERVICES},
    }
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(disk, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    _cache.update(path=None, mtime=None, data=None)
    return _read()


def registry() -> dict:
    """Alles für die Oberfläche: Workflows (mit Reihenfolge), Dienste, Grundarten."""
    data = _read()
    return {
        "workflows": data["workflows"],
        "order": data["order"],
        "services": data["services"],
        "bases": list(BASES),
        "modules": [{"id": b, "label": BUILTIN_LABELS[b], "description": MODULES[b]} for b in BASES],
    }


def load() -> dict:
    """Alle Workflows (id → Eintrag)."""
    return _read()["workflows"]


def _patch_entry(entry: dict, patch: dict, services: dict) -> dict:
    entry = dict(entry)
    if "label" in patch:
        label = _clean_label(patch["label"])
        if not label:
            raise ValueError("Name fehlt")
        entry["label"] = label
    if "services" in patch:
        if entry["base"] == "vault":
            raise ValueError("Vault sucht nur in Ordnern, nicht im Web")
        if not isinstance(patch["services"], list):
            raise ValueError("Dienste als Liste angeben")
        if any(s not in services for s in patch["services"]):
            raise ValueError("Unbekannter Dienst")
        entry["services"] = list(dict.fromkeys(patch["services"]))
    if "model" in patch:
        entry["model"] = str(patch["model"] or "").strip()[:200]
    if "instructions" in patch:
        entry["instructions"] = str(patch["instructions"] or "").strip()[:MAX_INSTRUCTIONS]
    if "description" in patch:
        entry["description"] = str(patch["description"] or "").strip()[:MAX_DESCRIPTION]
    return entry


def update(wf, patch) -> dict:
    """Workflow ändern (Name, Beschreibung, Dienste, Modell, Anweisung, Position)."""
    wf = str(wf or "").strip().lower()
    if not isinstance(patch, dict):
        raise ValueError("Änderung fehlt")
    with _lock:
        data = _copy()
        if wf not in data["workflows"]:
            raise ValueError("Unbekannter Workflow")
        entry = _patch_entry(data["workflows"][wf], patch, data["services"])
        if "label" in patch and any(
            k != wf and w["label"].lower() == entry["label"].lower()
            for k, w in data["workflows"].items()
        ):
            raise ValueError("Diesen Namen gibt es schon")
        data["workflows"][wf] = entry
        if "position" in patch:
            order = [x for x in data["order"] if x != wf]
            try:
                pos = max(0, min(len(order), int(patch["position"])))
            except (TypeError, ValueError):
                raise ValueError("Position ungültig")
            order.insert(pos, wf)
            data["order"] = order
        return _write(data)["workflows"]


def create(spec) -> dict:
    """Workflow aus einem Baustein anlegen. spec: label, base, optional description/services/model/instructions."""
    spec = spec if isinstance(spec, dict) else {}
    base = str(spec.get("base") or "").strip().lower()
    if base not in BASES:
        raise ValueError("Baustein fehlt (Search, Write, Vault oder Swarm)")
    label = _clean_label(spec.get("label"))
    if not label:
        raise ValueError("Name fehlt")
    with _lock:
        data = _copy()
        if len(data["workflows"]) >= MAX_CUSTOM:
            raise ValueError("Zu viele Workflows")
        if any(w["label"].lower() == label.lower() for w in data["workflows"].values()):
            raise ValueError("Diesen Namen gibt es schon")
        wid = _new_id("wf", label, data["workflows"])
        entry = {"label": label, "base": base, "description": "",
                 "services": [], "model": "", "instructions": ""}
        patch = {k: v for k, v in spec.items() if k in ("services", "model", "instructions", "description")}
        if "services" not in patch and base in ("search", "swarm"):
            patch["services"] = list(ENGINES)
        data["workflows"][wid] = _patch_entry(entry, patch, data["services"])
        data["order"].append(wid)
        out = _write(data)
    return {"id": wid, "workflows": out["workflows"], "order": out["order"]}


def delete(wf) -> dict:
    """Workflow löschen. Seine Ordnerverbindungen gehen mit (die Ordner bleiben).

    Der „vault“ der Startbelegung trägt die Rechte von °_Agent — die bleiben.
    """
    wf = str(wf or "").strip().lower()
    with _lock:
        data = _copy()
        if wf not in data["workflows"]:
            raise ValueError("Unbekannter Workflow")
        del data["workflows"][wf]
        data["order"] = [x for x in data["order"] if x != wf]
        out = _write(data)
    if wf != "vault":
        _drop_folder_head(wf)
    return {"workflows": out["workflows"], "order": out["order"]}


def _drop_folder_head(head_id: str) -> None:
    try:
        from . import vaults_registry as _vr

        for v in _vr.list_vaults():
            if (v.get("heads") or {}).get(head_id) not in (None, "unbound"):
                _vr.update_vault(v["id"], {"heads": {head_id: "unbound"}})
    except Exception:
        pass


# ── Eigene Web-Dienste (Website-Listen) ─────────────────────────────────────

def create_service(spec) -> dict:
    spec = spec if isinstance(spec, dict) else {}
    label = _clean_label(spec.get("label"))
    domains = _clean_domains(spec.get("domains"))
    if not label:
        raise ValueError("Name fehlt")
    if not domains:
        raise ValueError("Mindestens eine Website angeben, z. B. dguv.de")
    with _lock:
        data = _copy()
        if any(s["label"].lower() == label.lower() for s in data["services"].values()):
            raise ValueError("Diesen Namen gibt es schon")
        sid = _new_id("svc", label, data["services"])
        data["services"][sid] = {"label": label, "engine": _clean_engine(spec.get("engine")), "domains": domains}
        for wid in spec.get("workflows") or []:
            w = data["workflows"].get(wid)
            if w and w["base"] != "vault" and sid not in w["services"]:
                w["services"].append(sid)
        _write(data)
    return {"id": sid, **registry()}


def update_service(sid, patch) -> dict:
    sid = str(sid or "").strip().lower()
    patch = patch if isinstance(patch, dict) else {}
    if sid in BUILTIN_SERVICES:
        raise ValueError("Exa und TinyFish sind fest eingebaut")
    with _lock:
        data = _copy()
        s = data["services"].get(sid)
        if not s:
            raise ValueError("Unbekannter Dienst")
        if "label" in patch:
            label = _clean_label(patch["label"])
            if not label:
                raise ValueError("Name fehlt")
            if any(k != sid and x["label"].lower() == label.lower() for k, x in data["services"].items()):
                raise ValueError("Diesen Namen gibt es schon")
            s["label"] = label
        if "domains" in patch:
            domains = _clean_domains(patch["domains"])
            if not domains:
                raise ValueError("Mindestens eine Website angeben")
            s["domains"] = domains
        if "engine" in patch:
            s["engine"] = _clean_engine(patch["engine"])
        _write(data)
    return registry()


def delete_service(sid) -> dict:
    sid = str(sid or "").strip().lower()
    if sid in BUILTIN_SERVICES:
        raise ValueError("Exa und TinyFish sind fest eingebaut — je Workflow trennen")
    with _lock:
        data = _copy()
        if sid not in data["services"]:
            raise ValueError("Unbekannter Dienst")
        del data["services"][sid]
        for w in data["workflows"].values():
            w["services"] = [x for x in w["services"] if x != sid]
        _write(data)
    return registry()


# ── Laufende Anfrage ────────────────────────────────────────────────────────

def normalize_workflow(value) -> str:
    wf = str(value or "").strip().lower()
    return wf if wf and wf in _read()["workflows"] else ""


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


def settings(wf=None) -> dict:
    wf = normalize_workflow(wf if wf is not None else current())
    if not wf:
        return {"services": list(ENGINES), "model": "", "base": "", "instructions": "", "label": ""}
    return load()[wf]


def base(wf=None) -> str:
    """Grundart (search|write|vault|swarm) des Workflows, "" ohne Workflow."""
    return settings(wf).get("base") or ""


def head() -> str:
    """Ordner-Kopf des laufenden Workflows („vault“ der Startbelegung: °_Agent)."""
    wf = current()
    if not wf or wf == "vault":
        return "agent"
    return wf


def services() -> list:
    """Angebundene Dienste des laufenden Workflows (ohne Workflow: Exa und TinyFish)."""
    return list(settings().get("services") or [])


def _engines_of(svc: dict) -> set:
    e = svc.get("engine") or "both"
    return set(ENGINES) if e == "both" else {e}


def _join(engines) -> str:
    engines = set(engines)
    return "both" if engines >= set(ENGINES) else next(iter(engines))


def _domain_hits(wanted, allowed):
    return [d for d in wanted if any(d == a or d.endswith("." + a) or d.startswith(a + "/") for a in allowed)]


def web_plan(requested="both", include_domains=None):
    """Suchdurchgänge für web.web_search: [(quelle, domains|None), …] oder None (kein Web).

    Eigene Quellen (Website-Listen) kommen zuerst, dann die offene Suche.
    """
    src = str(requested or "both").strip().lower()
    wanted = {src} if src in ENGINES else set(ENGINES)
    caller = [str(d).lower() for d in include_domains] if include_domains else None
    if not current():
        return [(_join(wanted), caller)]
    reg = _read()["services"]
    mine = services()
    passes = []
    for sid in mine:
        s = reg.get(sid)
        if not s or sid in BUILTIN_SERVICES:
            continue
        eng = _engines_of(s) & wanted
        if not eng:
            continue
        doms = list(s["domains"])
        if caller:
            doms = _domain_hits(caller, doms)
            if not doms:
                continue
        passes.append((_join(eng), doms))
    general = [e for e in ENGINES if e in mine and e in wanted]
    if general:
        passes.append((_join(general), caller))
    return passes or None


def web_source(requested="both"):
    """Kompatibilität: offene Suchquelle des Workflows, None = keine offene Suche."""
    plan = web_plan(requested)
    if not plan:
        return None
    open_passes = [p for p in plan if not p[1]]
    return open_passes[0][0] if open_passes else plan[0][0]


def web_off() -> bool:
    return current() != "" and web_plan() is None


def model() -> str:
    """Eigenes Modell des laufenden Workflows ("" = Modell von °_Agent)."""
    if not current():
        return ""
    return str(settings().get("model") or "")


def instructions() -> str:
    if not current():
        return ""
    return str(settings().get("instructions") or "")


def prompt_suffix() -> str:
    """Anweisung des laufenden Workflows für den System-Prompt."""
    text = instructions()
    if not text:
        return ""
    label = settings().get("label") or current()
    return (
        f"\n\nWORKFLOW „{label}“ (vom Nutzer eingerichtet — befolge diese Anweisung "
        f"für jede Antwort in diesem Workflow):\n{text}\n"
    )


def folder_paths() -> list:
    """Ordner des laufenden Workflows (Vault/°_Agent: die bisherigen)."""
    from . import vaults_registry as _vr

    return list(_vr.paths_for_agent() or [])


def has_folders() -> bool:
    return bool(folder_paths())


def denied(path) -> bool:
    """True, wenn der laufende Workflow diesen Pfad nicht sehen darf.

    Eingebauter Vault und °_Agent allgemein: immer False (bisherige Rechte).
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
