# -*- coding: utf-8 -*-
"""
Modell-Scout: °_Agent wählt seine Modelle selbst.

Schalter (Einstellungen, ~/.glyph/model_scout.json):
  mode     "manual" (Standard) = wie bisher Hauptmodell → Ersatzmodell
           "auto"              = der Scout wählt je Workflow und Anfrage
  cap      Kostenrahmen je 1 Mio. Token: sparsam | normal | grosszuegig
  monthly  optionale Monatsgrenze in USD (Verbrauch laut OpenRouter /key)
  decider  Entscheidungsmodell (Decisions-API) schätzt je Frage den
           Schwierigkeitsgrad; standardmäßig aus (jede Frage gilt als normal).
           Die Gewichte je Workflow bestimmt es unabhängig davon.
cap, monthly und decider stehen nicht in der Oberfläche, nur hier und über PATCH /scout.

Ablauf im Automatik-Modus — nur wenn eine Anfrage kommt, nie im Hintergrund:
  1. Einmal je Anfrage liest der Scout das echte Guthaben bei OpenRouter
     (/credits). Unter `reserve_low` $ nur kostenlose Modelle, ab
     `reserve_high` $ wieder bezahlte. Monatsgrenze: Verbrauch laut /key.
  2. Die Modellliste (Preise je Token, Kontext, Bilder, Ablaufdatum,
     Benchmarks von Artificial Analysis, Entscheidungsmodelle) holt er bei
     der ersten Anfrage und danach nur, wenn bei einer Anfrage die Liste
     älter als eine Stunde ist — dann ohne die Anfrage warten zu lassen.
  3. Aus der Aufgabe des Workflows liest das Entscheidungsmodell, wie wichtig
     fünf Fähigkeiten sind (SKILLS); jede steht für einen Test. Gewählt wird das Knie der Pareto-Kante, nie das teuerste und
     nie über dem Kostenrahmen. Das Entscheidungsmodell stuft die
     Schwierigkeit nur ein, wenn das eingeschaltet ist (und nur bei bezahlter
     Wahl); es sieht die Frage geschwärzt, wie der Chat.
  4. Antwortet ein Modell nicht, kommt sofort das nächste der Liste. Ist ein
     Modell verschwunden (z. B. die :free-Variante nach Umstellung auf
     bezahlt), fliegt es raus und die Liste wird neu geholt. HTTP 402:
     für den Rest der Anfrage kostenlose Modelle; die nächste Anfrage liest
     das Guthaben wieder echt.
  5. Ordner mit dem Recht „Privat“ liest °_Agent nie, auch nicht für
     kostenlose Modelle.

Ein im Workflow eingetragenes Modell („festgepinnt“) gilt immer vor dem Scout.
"""
import contextvars
import hashlib
import json
import math
import os
import threading
import time
import urllib.error
import urllib.request

from . import log as _log

def _default_store():
    if os.environ.get("GLYPH_SCOUT_FILE"):
        return os.environ["GLYPH_SCOUT_FILE"]
    try:
        from . import config

        if config._running_tests():
            # Tests schreiben nie in die echte Einstellung (sonst stünde sie plötzlich auf Automatisch).
            import tempfile

            return os.path.join(tempfile.gettempdir(), f"glyph-scout-test-{os.getpid()}.json")
    except Exception:
        pass
    return os.path.expanduser("~/.glyph/model_scout.json")


STORE = _default_store()
REFRESH_S = 3600  # Modellliste: nur bei einer Anfrage, und nur wenn älter als 1 Stunde
FREE_RETRY_S = 3600
KICK_GAP_S = 120  # sofortiger Abgleich höchstens alle 2 Minuten
GONE_MARKERS = ("http 404", "http 410", "no endpoints", "not a valid model", "model not found",
                "is not available", "does not exist")
# Modell antwortet grundsätzlich nicht als Chat (z. B. nur Werkzeugwahl).
UNFIT_MARKERS = ("non-empty 'tools'", "only respond with a tool", "does not support chat")
UNFIT_SECS = 30 * 86400
# Gratis-Modelle fallen oft aus (429) — mehr Kandidaten je Anfrage als bezahlt.
FREE_TRIES = 6
DECIDER_TIMEOUT = 2.5

# Kostenrahmen: höchster Mischpreis je 1 Mio. Token in USD (Ein- und Ausgabe im
# Verhältnis des Workflows, s. mix_price), nicht jeder Listenpreis für sich.
CAPS = {"sparsam": 0.5, "normal": 2.0, "grosszuegig": 10.0}
CAP_LABELS = {"sparsam": "Sparsam", "normal": "Normal", "grosszuegig": "Großzügig"}
# Reserve: unter `low` $ Guthaben nur kostenlose Modelle, ab `high` $ wieder bezahlte.
# Der Abstand verhindert ständiges Hin und Her; der Rest bleibt als Polster.
DEFAULT_SETTINGS = {"mode": "manual", "cap": "sparsam", "monthly": None, "decider": False,
                    "reserve_low": 3.0, "reserve_high": 5.0}

# Rangpunkte (Perzentil 0–100), die eine Preisverdopplung mindestens bringen muss.
STEP = 8.0
# Untergrenze je Schwierigkeit: schwächer als dieser Rang wird nicht gewählt.
FLOORS = {0: 25.0, 1: 40.0, 2: 50.0, 3: 50.0}
DIFFICULTY_LABEL = {0: "leicht", 1: "normal", 2: "anspruchsvoll", 3: "sehr schwer"}

# Workflow-Arten: Startschätzung Token je Anfrage (Eingabe, Ausgabe, alle
# Modellaufrufe der Anfrage zusammen), Mindestkontext, Antwortzeit-Grenze und
# Startfaktoren der Fähigkeiten (SKILLS), bis die Aufgabe gelesen ist. Sobald echte Anfragen gelaufen sind, zählen
# die gemessenen Token (usage von OpenRouter), nicht mehr diese Schätzung.
# Swarm: Plan-Aufruf (kurz) + Synthese über höchstens 12 Quellen-Ausschnitte.
PROFILES = {
    "search": {"tokens": (8000, 1200), "ctx": 64000, "max_s": 45,
               "f": {"honest": 1.5, "steps": 1.5, "thinking": 1.3, "knowledge": 0.8, "documents": 0.7},
               "why": "genaue Ausführung"},
    "write": {"tokens": (3000, 1500), "ctx": 32000, "max_s": 60,
              "f": {"honest": 1.4, "thinking": 0.7},
              "why": "gutes Deutsch, nichts erfunden"},
    "vault": {"tokens": (6000, 1000), "ctx": 128000, "max_s": 45,
              "f": {"honest": 1.5, "steps": 1.5, "documents": 1.5, "thinking": 0.5},
              "why": "genaue Fundstellen"},
    "swarm": {"tokens": (4500, 1700), "ctx": 32000, "max_s": 120,
              "f": {"honest": 1.5, "steps": 1.5, "thinking": 1.5, "documents": 1.3, "knowledge": 0.9},
              "why": "mehrstufiges Arbeiten"},
}
BASES = tuple(PROFILES)

# Benchmark-Indizes (Artificial Analysis über OpenRouter); alle Werte werden gelesen.
INDEX_KEYS = ("intelligence_index", "agentic_index", "coding_agent_index",
              "decision_index", "multilingual_index")

# ── Fähigkeiten ───────────────────────────────────────────────────────────
# Fünf verständliche Fähigkeiten statt vieler Testnamen. Der Entscheider liest die
# Aufgabe eines Workflows und gibt jeder einen Faktor (1,0 wichtig, 1,5 entscheidend).
# Tests: der erste, der bei den aktuellen Modellen gemessen ist, zählt; läuft er aus,
# rückt der nächste nach. Fehlt er nur einem Modell, zählt dort ebenso der nächste.
SKILLS = {
    "thinking": {"label": "Denken",
                 "text": "Zusammenhänge verstehen, schlussfolgern, verständlich erklären",
                 "tests": ("intelligence_index",)},
    "honest": {"label": "Nichts erfinden",
               "text": "bei Unsicherheit nichts dazuerfinden, sondern Lücken offen benennen",
               "tests": ("non_hallucination", "aa_omniscience_index")},
    "knowledge": {"label": "Wissen",
                  "text": "Fachfragen aus eigenem Wissen richtig beantworten, falsche Angaben erkennen",
                  "tests": ("aa_omniscience_accuracy", "hle_diamond", "hle")},
    "steps": {"label": "Mehrstufig arbeiten",
              "text": "mehrere Schritte planen und mit Werkzeugen zuverlässig ausführen",
              "tests": ("automation", "aa_briefcase_elo", "agentic_index", "coding_agent_index", "decision_index")},
    "documents": {"label": "Lange Dokumente",
                  "text": "lange Unterlagen und PDFs genau auswerten, richtige Stelle finden",
                  "tests": ("gdp_pdf", "aa_lcr")},
}
FACTOR_LEVELS = [
    "unwichtig für diese Aufgabe",
    "am Rand wichtig",
    "wichtig",
    "entscheidend",
]
FACTOR_MIN = 0.5         # darunter zählt eine Fähigkeit nicht
THINKING_MIN = 0.5       # etwas Denken braucht jede Aufgabe — sonst gewinnt ein winziges, nur vorsichtiges Modell
FACTOR_TIMEOUT = 10
COVER_MIN = 5            # Test muss bei mindestens so vielen Modellen gemessen sein …
COVER_SHARE = 0.6        # … und bei diesem Anteil der aktuell vermessenen (s. _skill_tests)

# Einzel-Benchmarks von Artificial Analysis, wie OpenRouter sie auf den
# Modellseiten zeigt (öffentlich, ohne Schlüssel, kostet kein Guthaben).
# Fehlt die Datei, wählt der Scout weiter nur mit den Indizes aus /models.
AA_EVALS_URL = "https://openrouter.ai/api/frontend/v1/public/benchmarks/artificial-analysis/all"
EVAL_KEYS = {  # Kurznamen (SKILLS); alle anderen Tests unter eigenem Namen
    "aa_omniscience_non_hallucination_rate": "non_hallucination",
    "automationbench_aa": "automation",
}
# Keine Fähigkeit (Offenheit der Gewichte) oder „weniger ist besser“ (Ablehnungsquoten).
SKIP_KEYS = ("openness_index",)
SKIP_SUFFIXES = ("_refusal_rate",)


def _nk(key):
    """Einheitlicher Testname: ohne Präfix „artificial_analysis_“, Kurznamen wie in SKILLS."""
    k = str(key or "").strip()
    if k.startswith("artificial_analysis_"):
        k = k[len("artificial_analysis_"):]
    return EVAL_KEYS.get(k, k)


def _skip_key(key):
    return key in SKIP_KEYS or key.endswith(SKIP_SUFFIXES)


# Mehrere Varianten je Modell (Max, High, …): die stärkste Einstellung zuerst.
_VARIANT_ORDER = ("(max)", "(xhigh)", "(high)", "(medium)", "(low)")
SUBSTITUTE_PENALTY = 2   # Ersatz aus derselben Aufgabe: leicht abgewertet
FALLBACK_PENALTY = 5     # nur Intelligenz als Ersatz: stärker abgewertet

# Bevorzugte Entscheider-Familien (neueste Version gewinnt), dann der günstigste.
DECIDER_FAMILIES = ("typesafe/jev-", "perplexity/pplx-decider-", "google/gemini-decision-")

_request = contextvars.ContextVar("glyph_scout_request", default=None)
_lock = threading.RLock()
_state = None
_decision_cache = {}
_task_cache = {}
_last_kick = 0.0


# ── Speicher ──────────────────────────────────────────────────────────────
def _empty():
    return {
        "settings": dict(DEFAULT_SETTINGS),
        "snapshot": None,
        "stats": {},
        "budget": {"state": "ok", "since": None, "usage_monthly": None,
                   "balance": None, "balance_at": None},
        "events": [],
        "usage": {},
        "weights": {},   # Faktoren je Workflow, aus der Aufgabenbeschreibung
        "last_run": None,
        "last_error": "",
    }


def _load():
    global _state
    with _lock:
        if _state is not None:
            return _state
        data = _empty()
        try:
            with open(STORE, encoding="utf-8") as fh:
                raw = json.load(fh)
            if isinstance(raw, dict):
                for k in data:
                    if k in raw:
                        data[k] = raw[k]
                data["settings"] = {**DEFAULT_SETTINGS, **(raw.get("settings") or {})}
        except FileNotFoundError:
            pass
        except Exception as e:
            _log.log("scout_load_error", error=str(e)[:200])
        _state = data
        return _state


def _save():
    with _lock:
        data = _load()
        os.makedirs(os.path.dirname(STORE), exist_ok=True)
        tmp = STORE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, STORE)


def reset_for_tests(path=None):
    """Tests: anderen Speicherort, Zustand leeren."""
    global STORE, _state
    with _lock:
        if path:
            STORE = path
        _state = None
        _decision_cache.clear()


def _event(text):
    data = _load()
    data["events"] = ([{"at": int(time.time()), "text": str(text)[:200]}] + list(data.get("events") or []))[:20]
    _log.log("scout_event", text=str(text)[:200])


# ── Einstellungen ─────────────────────────────────────────────────────────
def settings():
    return dict(_load()["settings"])


def active():
    """Automatik an?"""
    return settings().get("mode") == "auto"


def update_settings(patch):
    patch = patch if isinstance(patch, dict) else {}
    with _lock:
        s = _load()["settings"]
        if "mode" in patch:
            mode = str(patch["mode"] or "").strip().lower()
            if mode not in ("auto", "manual"):
                raise ValueError("Modus muss auto oder manual sein")
            if mode != s.get("mode"):
                _event("Modellwahl: automatisch" if mode == "auto" else "Modellwahl: manuell")
            s["mode"] = mode
        if "cap" in patch:
            cap = str(patch["cap"] or "").strip().lower()
            if cap not in CAPS:
                raise ValueError("Unbekannter Kostenrahmen")
            s["cap"] = cap
            (_load().get("snapshot") or {}).pop("skill_tests", None)
        if "monthly" in patch:
            raw = patch["monthly"]
            if raw in (None, "", 0, "0"):
                s["monthly"] = None
            else:
                try:
                    val = round(float(str(raw).replace(",", ".")), 2)
                except ValueError:
                    raise ValueError("Monatsgrenze ist keine Zahl")
                if val <= 0 or val > 10000:
                    raise ValueError("Monatsgrenze außerhalb 0–10000 USD")
                s["monthly"] = val
        if "decider" in patch:
            s["decider"] = bool(patch["decider"])
        for key in ("reserve_low", "reserve_high"):
            if key in patch:
                raw = patch[key]
                try:
                    val = 0.0 if raw in (None, "") else round(float(str(raw).replace(",", ".")), 2)
                except ValueError:
                    raise ValueError("Guthaben-Grenze ist keine Zahl")
                if val < 0 or val > 10000:
                    raise ValueError("Guthaben-Grenze außerhalb 0–10000 USD")
                s[key] = val
        if float(s.get("reserve_high") or 0) < float(s.get("reserve_low") or 0):
            raise ValueError("„Bezahlt wieder ab“ muss mindestens so hoch sein wie „Kostenlos unter“")
        _budget_update(time.time())
        _save()
    return status()


# ── OpenRouter ────────────────────────────────────────────────────────────
def _api():
    from . import config

    return (getattr(config, "OPENROUTER_URL", None) or "https://openrouter.ai/api/v1").rstrip("/")


def _key():
    """OpenRouter-Schlüssel: Umgebung, sonst der des laufenden °_Agent-Providers
    (Bindings werden zur Laufzeit übernommen, ohne die Umgebung zu ändern)."""
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if key:
        return key
    try:
        from . import llm

        p = llm.get_provider("agent")
        return str(getattr(p, "_or_key", "") or getattr(p, "api_key", "") or "").strip()
    except Exception:
        return ""


def _get(path, timeout=20):
    req = urllib.request.Request(
        f"{_api()}{path}",
        headers={"Authorization": f"Bearer {_key()}"} if _key() else {},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _variant_rank(name):
    n = str(name or "").lower()
    for i, tag in enumerate(_VARIANT_ORDER):
        if tag in n:
            return i
    return len(_VARIANT_ORDER) + (1 if "non-reasoning" in n else 0)


def fetch_evals(timeout=20):
    """{OpenRouter-Modell-ID: {non_hallucination, automation}} in Prozent (0–100)."""
    req = urllib.request.Request(AA_EVALS_URL, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        rows = json.loads(resp.read().decode("utf-8")).get("data") or []
    out = {}
    for r in sorted(rows, key=lambda x: _variant_rank(x.get("aa_name"))):
        slug = str(r.get("openrouter_slug") or "").strip()
        ev = ((r.get("benchmark_data") or {}).get("evaluations")) or {}
        if not slug:
            continue
        cur = out.setdefault(slug, {})
        for src, v in ev.items():
            key = _nk(src)
            if key in cur or _skip_key(key) or not isinstance(v, (int, float)):
                continue
            # Anteile (0–1) als Prozent; Indizes und Elo bleiben, wie sie sind.
            cur[key] = round(float(v) * 100, 1) if 0 <= v <= 1 and not key.endswith(("_index", "_elo")) else float(v)
    return {k: v for k, v in out.items() if v}


def _masked(value):
    """Alle Texte in dict/list schwärzen wie im Chat (pii_gate)."""
    from . import pii_gate

    if isinstance(value, dict):
        return {k: _masked(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_masked(v) for v in value]
    return pii_gate.mask(value)


def _clip(text, limit=4000):
    """Kürzen an einer Wortgrenze: eine halbe E-Mail-Adresse erkennt die Schwärzung nicht."""
    text = str(text or "")
    if len(text) <= limit:
        return text
    cut = text[:limit]
    return cut if text[limit].isspace() else (cut.rsplit(None, 1)[0] if len(cut.split(None, 1)) > 1 else "")


def _post(path, body, timeout=10):
    """Anfrage an den Entscheider. `state` (Frage, Aufgabe) geht nur geschwärzt raus —
    hier am Ausgang, damit kein Aufrufer daran vorbeikommt."""
    from . import pii_gate

    if "state" in body and pii_gate.enabled("agent"):
        body = {**body, "state": _masked(body["state"])}
    req = urllib.request.Request(
        f"{_api()}{path}",
        data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": f"Bearer {_key()}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _price(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _is_free(m):
    return str(m.get("id", "")).endswith(":free") or (m.get("prompt") == 0 and m.get("completion") == 0)


def _expires_soon(raw):
    exp = raw.get("expiration_date")
    if not exp:
        return False
    try:
        t = time.mktime(time.strptime(str(exp)[:10], "%Y-%m-%d"))
    except ValueError:
        return False
    return t - time.time() < 14 * 86400


def compact_model(raw):
    """Schlanker Eintrag aus /models (nur was die Wahl braucht)."""
    if not isinstance(raw, dict):
        return None
    mid = str(raw.get("id") or "")
    if not mid or mid.startswith("~") or mid.startswith("openrouter/"):
        return None
    arch = raw.get("architecture") or {}
    if list(arch.get("output_modalities") or ["text"]) != ["text"]:
        return None  # Bild-, Musik- oder Sprachmodelle sind keine Chat-Denker
    eps = raw.get("endpoints")
    if isinstance(eps, list) and eps and "/api/v1/chat/completions" not in eps:
        return None
    pr = raw.get("pricing") or {}
    p, c = _price(pr.get("prompt")), _price(pr.get("completion"))
    if p is None or c is None or p < 0 or c < 0:
        return None  # dynamische Preise (Router) nicht schätzbar
    if _expires_soon(raw):
        return None
    aa = ((raw.get("benchmarks") or {}).get("artificial_analysis")) or {}
    idx = {_nk(k): v for k, v in aa.items()
           if isinstance(v, (int, float)) and not _skip_key(_nk(k))}
    reasoning = raw.get("reasoning") or {}
    return {
        "id": mid,
        "name": str(raw.get("name") or mid)[:80],
        "prompt": p,
        "completion": c,
        "ctx": int(raw.get("context_length") or 0),
        "vision": "image" in (arch.get("input_modalities") or []),
        "reasoning": bool(reasoning.get("mandatory")),
        "idx": idx,
    }


def compact_decider(raw):
    mid = str((raw or {}).get("id") or "")
    if not mid or mid.startswith("~"):
        return None
    pr = raw.get("pricing") or {}
    p = _price(pr.get("prompt"))
    if p is None or p < 0 or _expires_soon(raw):
        return None
    return {"id": mid, "prompt": p, "ctx": int(raw.get("context_length") or 0),
            "created": int(raw.get("created") or 0),
            "free": mid.endswith(":free") or p == 0}


def balance():
    """Guthaben in USD, wie OpenRouter es zuletzt gemeldet hat (None = unbekannt)."""
    b = _load().get("budget") or {}
    return b["balance"] if isinstance(b.get("balance"), (int, float)) else None


def read_balance():
    """Echtes Guthaben jetzt bei OpenRouter lesen (/credits; kostet kein Guthaben).

    Nur bei einer Anfrage oder auf Knopfdruck, nie im Hintergrund.
    Mit Monatsgrenze zusätzlich den Monatsverbrauch (/key).
    """
    bal = usage = None
    try:
        cr = _get("/credits", timeout=5).get("data") or {}
        bal = round(float(cr["total_credits"]) - float(cr["total_usage"]), 4)
    except Exception as e:
        _log.log("scout_balance_error", error=str(e)[:160])
    if settings().get("monthly"):
        try:
            usage = (_get("/key", timeout=5).get("data") or {}).get("usage_monthly")
        except Exception:
            pass
    now = time.time()
    with _lock:
        b = _load()["budget"]
        if bal is not None:
            b.update(balance=bal, balance_at=int(now))
        if usage is not None:
            b["usage_monthly"] = usage
        before = b.get("state")
        _budget_update(now)
        if b.get("state") != before or bal is not None:
            try:
                _save()
            except Exception:
                pass
    return bal


def _budget_update(now):
    """Zustand aus Monatsgrenze und Guthaben (mit Abstand zwischen den Grenzen).

    ok      bezahlte Modelle
    reserve Guthaben unter „Kostenlos unter“ → kostenlose, Polster bleibt
    empty   OpenRouter meldet 402 → kostenlose
    cap     Monatsgrenze erreicht → kostenlose
    """
    data = _load()
    b = data["budget"]
    s = data["settings"]
    state = b.get("state") or "ok"
    usage = b.get("usage_monthly")
    monthly = s.get("monthly")
    over = bool(monthly and isinstance(usage, (int, float)) and usage >= monthly)
    bal = balance()
    low = float(s.get("reserve_low") or 0)
    high = max(float(s.get("reserve_high") or 0), low)
    new = state
    if over:
        new = "cap"
    elif state == "cap":
        new = "ok"
    if new != "cap" and bal is not None:
        if new == "ok" and low > 0 and bal < low:
            new = "reserve"
        elif new in ("reserve", "empty") and bal >= max(high, 0.01):
            new = "ok"
        elif new == "reserve" and low <= 0:
            new = "ok"
    elif new == "empty" and b.get("since") and now - b["since"] >= FREE_RETRY_S:
        new = "ok"  # Guthaben nicht lesbar: nach einer Stunde wieder versuchen
    if new != state:
        b.update(state=new, since=int(now) if new != "ok" else None)
        bal_txt = f"{bal:.2f}".replace(".", ",") + " $" if bal is not None else ""
        _event({
            "cap": f"Monatsgrenze {monthly} $ erreicht → kostenlose Modelle",
            "reserve": f"Guthaben {bal_txt} unter {low:g} $ → kostenlose Modelle, Polster bleibt",
            "ok": f"Guthaben {bal_txt} → bezahlte Modelle" if bal_txt else "Wieder bezahlte Modelle",
        }.get(new, new))


def refresh(force=False):
    """Modellliste und Entscheider holen, Guthaben lesen; Wahl neu berechnen."""
    data = _load()
    now = time.time()
    if not force and data.get("last_run") and now - data["last_run"] < REFRESH_S - 5:
        return status()
    old = choices_overview() if data.get("snapshot") else {}
    try:
        models = [m for m in (compact_model(x) for x in _get("/models?output_modalities=text").get("data", [])) if m]
        deciders = [d for d in (compact_decider(x) for x in _get("/models?output_modalities=decisions").get("data", [])) if d]
    except Exception as e:
        with _lock:
            data["last_error"] = f"Modellliste nicht erreichbar: {str(e)[:160]}"
            data["last_run"] = now
            _save()
        return status()
    try:
        evals = fetch_evals()
    except Exception:
        evals = {}  # nicht erreichbar: die letzten Werte gelten weiter
        for m in (data.get("snapshot") or {}).get("models") or []:
            evals.setdefault(m["id"].split(":")[0], m.get("idx") or {})
    for m in models:
        extra = evals.get(m["id"].split(":")[0])
        if extra:
            m["idx"] = {**(m.get("idx") or {}), **extra}
    with _lock:
        was_tests = (data.get("snapshot") or {}).get("skill_tests") or {}
        data["snapshot"] = {"at": int(now), "models": models, "deciders": deciders}
        for skill, test in _skill_tests().items():
            if was_tests.get(skill, test) != test:
                _event(f"{SKILLS[skill]['label']}: neuer Test {test} statt {was_tests[skill]}")
        data["last_run"] = now
        data["last_error"] = ""
    read_balance()
    try:
        derive_weights()
    except Exception as e:
        _log.log("scout_weights_error", error=str(e)[:200])
    with _lock:
        new = choices_overview()
        for base, row in new.items():
            was = (old.get(base) or {}).get("model")
            if was and row.get("model") and was != row["model"]:
                _event(f"{base.capitalize()}: {was} → {row['model']}")
        _save()
    return status()


def _in_tests():
    try:
        from . import config

        return bool(config._running_tests())
    except Exception:
        return False


def kick():
    """Modellliste neu holen, ohne die laufende Anfrage warten zu lassen.

    Nur ausgelöst durch eine Anfrage (Liste älter als 1 Stunde, Modell verschwunden)."""
    global _last_kick
    if _in_tests():
        return False
    with _lock:
        if time.time() - _last_kick < KICK_GAP_S:
            return False
        _last_kick = time.time()

    def run():
        try:
            refresh(force=True)
        except Exception as e:
            _log.log("scout_error", error=str(e)[:200])

    threading.Thread(target=run, name="model-scout-kick", daemon=True).start()
    return True


_last_wkick = 0.0


def kick_weights():
    """Gewichte neu bestimmen (Aufgabenbeschreibung geändert), ohne zu warten."""
    global _last_wkick
    if _in_tests():
        return False
    with _lock:
        if time.time() - _last_wkick < KICK_GAP_S:
            return False
        _last_wkick = time.time()

    def run():
        try:
            derive_weights()
        except Exception as e:
            _log.log("scout_weights_error", error=str(e)[:200])

    threading.Thread(target=run, name="model-scout-weights", daemon=True).start()
    return True


def drop(mid):
    """Modell sofort aus der Auswahl nehmen (bis der Abgleich es wieder findet)."""
    with _lock:
        snap = _load().get("snapshot") or {}
        before = len(snap.get("models") or [])
        snap["models"] = [m for m in snap.get("models") or [] if m.get("id") != mid]
        if len(snap["models"]) != before:
            _event(f"{mid} nicht mehr verfügbar → aus der Auswahl")


def on_failure(mid, err):
    """Fehler eines Modells: verschwunden → raus und sofort abgleichen."""
    text = str(err or "").lower()
    if any(m in text for m in GONE_MARKERS):
        drop(mid)
        kick()
        return "gone"
    if any(m in text for m in UNFIT_MARKERS):
        # Bleibt über den nächsten Abgleich hinaus gesperrt (drop() nicht).
        with _lock:
            _load().setdefault("stats", {}).setdefault(mid, {})["unfit"] = int(time.time())
            _event(f"{mid} antwortet nicht im Chat → aus der Auswahl")
            _save()
        return "unfit"
    return "error"


# ── Bewertung ─────────────────────────────────────────────────────────────
_pct_cache = {"at": None, "lists": {}}


def _percentile(name, val):
    """Rang des Werts unter allen Modellen der Liste (0–100), je Index getrennt.

    Die Indizes haben verschiedene Skalen (Mehrsprachigkeit ~80, Intelligenz
    ~30); erst der Rang macht sie vergleichbar.
    """
    snap = _load().get("snapshot") or {}
    if _pct_cache["at"] != snap.get("at"):
        lists = {}
        for m in snap.get("models") or []:
            for k, v in (m.get("idx") or {}).items():
                lists.setdefault(k, []).append(float(v))
        _pct_cache["lists"] = {k: sorted(v) for k, v in lists.items()}
        _pct_cache["at"] = snap.get("at")
    arr = _pct_cache["lists"].get(name) or []
    if not arr:
        return None
    import bisect

    return 100.0 * bisect.bisect_right(arr, float(val)) / len(arr)


def quality(model, base):
    """Rangwert 0–100 für diese Workflow-Art; None = ohne Benchmark."""
    idx = model.get("idx") or {}
    weights = weights_for(base)
    total, wsum, found = 0.0, 0.0, 0.0
    for name, w in weights.items():
        val = idx.get(name)
        pct = _percentile(name, val) if val is not None else None
        if pct is None:
            for sub in _same_skill(name):
                sv = idx.get(sub)
                sp = _percentile(sub, sv) if sv is not None else None
                if sp is not None:
                    pct = sp - SUBSTITUTE_PENALTY
                    break
        if pct is None:
            iv = idx.get("intelligence_index")
            if iv is not None:
                pct = (_percentile("intelligence_index", iv) or 0) - FALLBACK_PENALTY
        wsum += w
        if pct is None:
            continue  # fehlt ganz: zählt als 0 — ein einzelner guter Wert reicht nicht
        total += w * pct
        found += w
    return round(total / wsum, 1) if found else None


MEASURED_MIN = 3  # ab so vielen echten Anfragen zählen die gemessenen Token


def tokens(base):
    """(Eingabe, Ausgabe, gemessen?) je Anfrage: gemessen, sonst Startschätzung."""
    u = (_load().get("usage") or {}).get(base) or {}
    if u.get("n", 0) >= MEASURED_MIN:
        return int(u["in"]), int(u["out"]), True
    t_in, t_out = PROFILES.get(base, PROFILES["search"])["tokens"]
    return t_in, t_out, False


def record_usage(base, t_in, t_out):
    """Echte Token einer Anfrage (alle Modellaufrufe zusammen) je Workflow-Art."""
    if base not in PROFILES or (t_in or 0) + (t_out or 0) <= 0:
        return
    with _lock:
        u = _load().setdefault("usage", {}).setdefault(base, {"n": 0, "in": 0.0, "out": 0.0})
        a = 0.2
        if u["n"] == 0:
            u["in"], u["out"] = float(t_in), float(t_out)
        else:
            u["in"] = round((1 - a) * u["in"] + a * t_in, 1)
            u["out"] = round((1 - a) * u["out"] + a * t_out, 1)
        u["n"] += 1
        if u["n"] <= MEASURED_MIN or u["n"] % 5 == 0:
            try:
                _save()
            except Exception:
                pass


def cost(model, base):
    """Kosten einer Anfrage in USD (gemessene Token, sonst Startschätzung)."""
    t_in, t_out, _ = tokens(base)
    if model.get("reasoning"):
        t_out *= 2
    return t_in * model["prompt"] + t_out * model["completion"]


def mix_price(model, base):
    """Mischpreis je Token: Ein- und Ausgabe im Verhältnis dieses Workflows."""
    t_in, t_out, _ = tokens(base)
    return (t_in * model["prompt"] + t_out * model["completion"]) / max(t_in + t_out, 1)


def _stats_ok(mid, base):
    st = (_load().get("stats") or {}).get(mid) or {}
    if time.time() - st.get("unfit", 0) < UNFIT_SECS:
        return False
    if st.get("fail", 0) > 0.5 and st.get("n", 0) >= 2 and time.time() - st.get("at", 0) < 3600:
        return False
    max_s = PROFILES.get(base, PROFILES["search"])["max_s"]
    if st.get("n", 0) >= 3 and st.get("secs", 0) > max_s:
        return False
    return True


def candidates(base, *, free=False, vision=False):
    data = _load()
    snap = data.get("snapshot") or {}
    cap = CAPS.get(data["settings"].get("cap"), CAPS["sparsam"]) / 1e6
    prof = PROFILES.get(base, PROFILES["search"])
    out = []
    for m in snap.get("models") or []:
        if bool(_is_free(m)) != bool(free):
            continue
        if m["ctx"] and m["ctx"] < prof["ctx"]:
            continue
        if vision and not m.get("vision"):
            continue
        if not free and mix_price(m, base) > cap:
            continue
        if not _stats_ok(m["id"], base):
            continue
        q = quality(m, base)
        if q is None and not free:
            continue  # ohne Benchmark keine bezahlte Wahl
        out.append({**m, "q": q if q is not None else 0.0, "cost": cost(m, base)})
    return out


def frontier(cands):
    """Pareto-Kante: günstig → teuer, jedes Modell besser als alle billigeren."""
    best = -1.0
    front = []
    for m in sorted(cands, key=lambda x: (x["cost"], -x["q"])):
        if m["q"] > best:
            front.append(m)
            best = m["q"]
    return front


def knee(front, floor=40.0):
    """Knie der Pareto-Kante: so weit hinauf, wie es sich lohnt.

    Vom ersten brauchbaren Modell (Rang ≥ `floor`) aus geht es zum nächst-
    teureren, solange jede Kostenverdopplung mindestens STEP Rangpunkte bringt
    (gemessen ab dem zuletzt gewählten Modell). Ein großer Sprung weiter oben
    zählt also mit; kleine Zugewinne für viel Geld nicht.
    """
    if not front:
        return None
    cur = next((n for n, m in enumerate(front) if m["q"] >= floor), len(front) - 1)
    for j in range(cur + 1, len(front)):
        a, b = front[cur], front[j]
        doublings = max(math.log2(max(b["cost"], 1e-9) / max(a["cost"], 1e-9)), 0.25)
        if (b["q"] - a["q"]) / doublings >= STEP:
            cur = j
    return cur


def _workflow_entry(base):
    """Laufender Workflow, wenn er zu dieser Grundart gehört; sonst der eingebaute."""
    try:
        from . import workflow_scope as ws

        wfs = ws.load()
        wid = ws.current()
        if wid and wid in wfs and wfs[wid].get("base") == base:
            return wid, wfs[wid]
        return base, wfs.get(base) or {}
    except Exception:
        return base, {}


def _same_skill(test):
    """Ersatztests derselben Fähigkeit, in Reihenfolge."""
    for sk in SKILLS.values():
        if test in sk["tests"]:
            return [t for t in sk["tests"] if t != test]
    return []


def _skill_tests():
    """Je Fähigkeit der Test, der für die aktuelle Modellgeneration gemessen ist.

    Maßstab sind die bezahlbaren Modelle mit Intelligenz-Index: den bekommen neue
    Modelle immer. Hat ein Test zu wenige davon, zählt der nächste der Fähigkeit;
    hat keiner genug, zählt die Fähigkeit nicht, statt still einen Ersatzwert zu nehmen.
    """
    data = _load()
    snap = data.get("snapshot") or {}
    if snap.get("skill_tests"):
        return snap["skill_tests"]
    cap = CAPS.get((data.get("settings") or {}).get("cap"), CAPS["sparsam"]) / 1e6
    pool = [
        m.get("idx") or {}
        for m in snap.get("models") or []
        if not _is_free(m) and any(mix_price(m, b) <= cap for b in BASES)
    ]
    current = [idx for idx in pool if "intelligence_index" in idx]
    need = COVER_MIN
    if len(current) >= COVER_MIN:
        pool = current
        need = max(COVER_MIN, math.ceil(len(pool) * COVER_SHARE))
    out = {}
    for skill, sk in SKILLS.items():
        test = next((t for t in sk["tests"] if sum(t in idx for idx in pool) >= need), None)
        if test:
            out[skill] = test
    out = out or {skill: sk["tests"][0] for skill, sk in SKILLS.items()}  # kaum Daten: Haupttests
    if snap:
        snap["skill_tests"] = out
    return out


def _factors(base):
    """Faktoren des laufenden Workflows (aus der Aufgabe gelesen), sonst Startwerte."""
    wid, entry = _workflow_entry(base)
    fresh = _task_cache.get(_task_hash(entry.get("description")))
    if fresh:  # eben bearbeitet und schon gelesen: gilt ab der ersten Anfrage
        return fresh
    stored = _load().get("weights") or {}
    f = (stored.get(wid) or stored.get(base) or {}).get("f")
    return f or PROFILES.get(base, PROFILES["search"])["f"]


def _counting(factors):
    """Fähigkeiten, die zählen: Faktor hoch genug und bei aktuellen Modellen gemessen."""
    tests = _skill_tests()
    f = {k: float(factors.get(k) or 0) for k in SKILLS}
    f["thinking"] = max(f["thinking"], THINKING_MIN)
    return {k: v for k, v in sorted(f.items(), key=lambda kv: -kv[1]) if v >= FACTOR_MIN and k in tests}


def weights_for(base):
    """Gewicht je Test (Summe 1) für den laufenden Workflow."""
    f = _counting(_factors(base))
    tests = _skill_tests()
    total = sum(f.values()) or 1.0
    return {tests[k]: v / total for k, v in f.items()}


def _task_hash(desc):
    raw = "v4|" + "|".join(SKILLS) + "|" + str(desc or "").strip()
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def weights_stale(base):
    """Passen die gespeicherten Faktoren noch zur Aufgabe des laufenden Workflows?"""
    wid, entry = _workflow_entry(base)
    desc = str(entry.get("description") or "").strip()
    if not desc or not _load().get("snapshot"):
        return False
    w = (_load().get("weights") or {}).get(wid) or {}
    return w.get("hash") != _task_hash(desc)


def read_task(desc):
    """Faktoren aus einer Aufgabenbeschreibung; {} ohne Entscheider oder Guthaben.

    Der Entscheider liest den Sinn, keine Schlüsselwörter. Gleicher Text wird nur
    einmal gefragt (gespeicherte Workflows, danach Zwischenspeicher)."""
    desc = str(desc or "").strip()
    if not desc:
        return {}
    h = _task_hash(desc)
    for w in (_load().get("weights") or {}).values():
        if w.get("hash") == h and w.get("f"):
            return dict(w["f"])
    if h in _task_cache:
        return dict(_task_cache[h])
    did = decider()
    if not did or free_mode():
        return {}
    res = _post("/decisions", {
        "model": did,
        "state": {"aufgabe": desc},
        "questions": {
            k: {
                "type": "score",
                "instructions": "Wie wichtig ist diese Fähigkeit für die Aufgabe? "
                                f"Fähigkeit: {sk['label']} – {sk['text']}",
                "criteria": FACTOR_LEVELS,
            }
            for k, sk in SKILLS.items()
        },
    }, timeout=FACTOR_TIMEOUT)
    ans = res.get("answers") if isinstance(res.get("answers"), dict) else res
    out = {}
    for k in SKILLS:
        try:
            out[k] = round(min(3.0, max(0.0, float((ans.get(k) or {}).get("score")))) / 2, 2)
        except (AttributeError, TypeError, ValueError):
            return {}  # unvollständig: lieber die bisherigen Faktoren behalten
    if len(_task_cache) >= 200:
        _task_cache.clear()
    _task_cache[h] = out
    return dict(out)


def preview(desc):
    """Für die Oberfläche: was Glyph aus einer Aufgabe liest."""
    f = read_task(desc)
    if not f:
        return []
    counts = _counting(f)
    rows = [{"id": k, "label": SKILLS[k]["label"], "value": counts.get(k, f[k]), "counts": k in counts} for k in SKILLS]
    return sorted(rows, key=lambda r: (not r["counts"], -r["value"]))


def derive_weights(force=False):
    """Je Workflow die Faktoren aus der Aufgabe lesen, nur wenn sie sich geändert hat."""
    try:
        from . import workflow_scope as ws

        wfs = ws.load()
    except Exception:
        return {}
    data = _load()
    done = {}
    for wid, entry in wfs.items():
        desc = str(entry.get("description") or "").strip()
        if not desc or entry.get("base") not in PROFILES:
            continue
        h = _task_hash(desc)
        old = (data.get("weights") or {}).get(wid) or {}
        if not force and old.get("hash") == h:
            continue
        f = read_task(desc)
        if not f:
            continue
        with _lock:
            data.setdefault("weights", {})[wid] = {"hash": h, "f": f, "by": decider(), "at": int(time.time())}
            _event(f"{entry.get('label') or wid}: zählt " + ", ".join(SKILLS[k]["label"] for k in _counting(f)))
            _save()
        done[wid] = f
    return done


# Schwierigkeit: wie weit über das Knie hinaus (Kostenfaktor), leicht = darunter.
DIFFICULTY_SPAN = {0: 0.0, 1: 1.0, 2: 3.0, 3: 8.0}


def pick_index(front, difficulty=1):
    """Knie, je nach Schwierigkeit günstiger (leicht) oder begrenzt höher (schwer)."""
    level = min(3, max(0, int(difficulty)))
    k = knee(front, FLOORS[1] if level == 0 else FLOORS[level])
    if k is None:
        return None
    kn = front[k]
    if level <= 0:
        # Leicht: das günstigste Modell, das höchstens 10 Rangpunkte unter dem Knie liegt.
        for n in range(k + 1):
            if front[n]["q"] >= max(FLOORS[0], kn["q"] - 10):
                return n
        return k
    span = DIFFICULTY_SPAN.get(level, 1.0)
    if span <= 1.0:
        return k
    limit = kn["cost"] * span
    best = k
    for n in range(k, len(front)):
        if front[n]["cost"] <= limit:
            best = n
    return best


def _rank(base, difficulty, *, free, vision):
    cands = candidates(base, free=free, vision=vision)
    if not cands:
        return []
    if free:
        # Kostenlos: Qualität, dann Kontext.
        return sorted(cands, key=lambda m: (-m["q"], -m["ctx"]))
    front = frontier(cands)
    pick = front[pick_index(front, difficulty)]
    rest = sorted(
        (m for m in cands if m["id"] != pick["id"] and m["cost"] <= pick["cost"] * 2.5),
        key=lambda m: (abs(m["q"] - pick["q"]), m["cost"]),
    )
    return [pick] + rest


def budget_state():
    return (_load().get("budget") or {}).get("state") or "ok"


def free_mode():
    return budget_state() in ("empty", "cap", "reserve")


def mark_empty():
    """HTTP 402: Guthaben leer → kostenlose Modelle bis zum nächsten Versuch."""
    with _lock:
        b = _load()["budget"]
        if b.get("state") != "empty":
            b.update(state="empty", since=int(time.time()))
            _event("Guthaben leer → kostenlose Modelle")
            _save()


def record(mid, secs, ok):
    """Eigene Messung: Antwortzeit (gleitend) und Fehlerquote je Modell."""
    with _lock:
        st = _load().setdefault("stats", {}).setdefault(mid, {"n": 0, "secs": 0.0, "fail": 0.0})
        st["n"] = int(st.get("n", 0)) + 1
        a = 0.3
        if ok:
            st["secs"] = round(secs if st["n"] == 1 else (1 - a) * st.get("secs", secs) + a * secs, 2)
        st["fail"] = round((1 - a) * st.get("fail", 0.0) + a * (0.0 if ok else 1.0), 3)
        st["at"] = int(time.time())
        if st["n"] % 5 == 0 or not ok:
            try:
                _save()
            except Exception:
                pass


# ── Entscheider ───────────────────────────────────────────────────────────
def decider():
    """Entscheidungsmodell: bezahlt, bevorzugte Familie, neueste Version."""
    snap = _load().get("snapshot") or {}
    pool = [d for d in snap.get("deciders") or [] if not d["free"] and d["ctx"] >= 8000]
    for fam in DECIDER_FAMILIES:
        fam_pool = [d for d in pool if d["id"].startswith(fam)]
        if fam_pool:
            return max(fam_pool, key=lambda d: (d["created"], -d["prompt"]))["id"]
    return min(pool, key=lambda d: d["prompt"])["id"] if pool else ""


def difficulty(text, base, attachments=0):
    """Schwierigkeit 0..3 über die Decisions-API; ohne Entscheider 1 (normal)."""
    text = str(text or "").strip()
    if not text or not settings().get("decider"):
        return 1, ""
    did = decider()
    if not did:
        return 1, ""
    key = hashlib.sha256(f"{did}|{base}|{text[:2000]}".encode("utf-8")).hexdigest()
    hit = _decision_cache.get(key)
    if hit and time.time() - hit[2] < 600:
        return hit[0], hit[1]
    body = {
        "model": did,
        "state": {"workflow": base or "search", "anhaenge": int(attachments or 0), "aufgabe": _clip(text)},
        "questions": {
            "schwierigkeit": {
                "type": "score",
                "instructions": "Wie anspruchsvoll ist diese Aufgabe für ein Sprachmodell?",
                "criteria": [
                    "Leicht: kurze Frage, einfache Antwort",
                    "Normal: übliche Aufgabe, ein bis zwei Schritte",
                    "Anspruchsvoll: mehrere Schritte, Abwägung oder Fachwissen",
                    "Sehr schwer: tiefe Fachanalyse oder lange, genaue Ausarbeitung",
                ],
            }
        },
    }
    try:
        res = _post("/decisions", body, timeout=DECIDER_TIMEOUT)
        ans = (res.get("answers") if isinstance(res.get("answers"), dict) else res).get("schwierigkeit") or {}
        level = int(round(float(ans.get("score"))))
        level = min(3, max(0, level))
    except Exception as e:
        _log.log("scout_decider_error", decider=did, error=str(e)[:160])
        return 1, ""
    if len(_decision_cache) > 256:
        _decision_cache.clear()
    _decision_cache[key] = (level, did, time.time())
    return level, did


# ── Wahl je Anfrage ───────────────────────────────────────────────────────
class request:
    """Für die Dauer einer Anfrage: die Frage des Nutzers (ohne Ordnerinhalte)
    und die Zahl der Bilder — nur das sieht der Entscheider."""

    def __init__(self, text="", images=0):
        self._val = (_clip(text), int(images or 0), {})
        self._token = None

    def __enter__(self):
        self._token = _request.set(self._val)
        return self

    def __exit__(self, *exc):
        _request.reset(self._token)
        return False


def request_info():
    val = _request.get()
    return (val[0], val[1]) if val else ("", 0)


def prepare():
    """Vor der Wahl, einmal je Anfrage: Guthaben echt lesen, Modellliste bei Bedarf.

    Keine Arbeit ohne Anfrage: kein Hintergrundlauf, kein Mitrechnen.
    """
    val = _request.get()
    seen = val[2] if val else None
    if seen is not None and seen.get("prepared"):
        return
    if seen is not None:
        seen["prepared"] = True
    data = _load()
    if not data.get("snapshot"):
        refresh(force=True)  # allererste Anfrage: Liste und Guthaben holen
        return
    if time.time() - (data.get("last_run") or 0) >= REFRESH_S:
        kick()  # Liste veraltet: im Hintergrund neu, diese Anfrage wartet nicht
    else:
        try:
            from . import workflow_scope as ws

            if weights_stale(ws.base() or "search"):
                kick_weights()  # Aufgabe geändert: Gewichte im Hintergrund neu bestimmen
        except Exception:
            pass
    b = data.get("budget") or {}
    if seen is None and time.time() - (b.get("balance_at") or 0) < 30:
        return  # ohne Anfrage-Rahmen (z. B. Jobs): höchstens alle 30 s lesen
    read_balance()


def plan(base, text="", *, vision=False, attachments=0):
    """Geordnete Modellliste für diese Anfrage oder None (Scout ohne Daten).

    Rückgabe: {"models": [ids], "reason": str, "free": bool, "difficulty": int}
    """
    base = base if base in PROFILES else "search"
    data = _load()
    if not data.get("snapshot"):
        return None
    free = free_mode()
    level, did = (1, "")
    if not free:  # der Entscheider kostet Geld; ohne Guthaben normal einstufen
        level, did = difficulty(text, base, attachments)
    ranked = _rank(base, level, free=free, vision=vision)
    if not ranked:
        return None
    pick = ranked[0]
    why = PROFILES[base]["why"]
    if free:
        why_free = {"cap": "Monatsgrenze", "reserve": "Guthaben unter der Grenze"}.get(budget_state(), "Guthaben leer")
        reason = f"kostenlos ({why_free}) · {why}"
    else:
        rank = f"{pick['q']:g}".replace(".", ",")
        rated = f"{DIFFICULTY_LABEL.get(level, 'normal')} · " if did else ""
        reason = (
            f"{why} · {rated}Rang {rank}/100 · "
            f"{_usd(pick['prompt'] * 1e6)} / {_usd(pick['completion'] * 1e6)} $ je Mio. Token"
        )
        if did:
            reason += f" · eingeschätzt von {did.split('/')[-1]}"
        counted = list(_counting(_factors(base)))[:3]
        reason += " · zählt: " + ", ".join(SKILLS[k]["label"] for k in counted)
    tries = FREE_TRIES if free else 3
    return {"models": [m["id"] for m in ranked[:tries]], "reason": reason, "free": free, "difficulty": level}


def _usd(n):
    return (f"{n:.2f}" if n >= 0.1 else f"{n:.3f}").replace(".", ",")


def choices_overview():
    """Aktuelle Wahl je Workflow-Art bei normaler Schwierigkeit (für die Karte)."""
    out = {}
    free = free_mode()
    for base in BASES:
        try:
            ranked = _rank(base, 1, free=free, vision=False)
        except Exception:
            ranked = []
        if ranked:
            m = ranked[0]
            t_in, t_out, measured = tokens(base)
            out[base] = {
                "model": m["id"], "name": m["name"], "q": m["q"], "free": free,
                # wie OpenRouter: USD je 1 Mio. Token, Eingabe / Ausgabe
                "in_per_m": round(m["prompt"] * 1e6, 4),
                "out_per_m": round(m["completion"] * 1e6, 4),
                # eine Anfrage dieses Workflows (alle Modellaufrufe zusammen)
                "per_request": round(m["cost"], 6),
                "tokens_in": t_in, "tokens_out": t_out, "measured": measured,
            }
    return out


def status():
    data = _load()
    snap = data.get("snapshot") or {}
    return {
        "settings": settings(),
        "caps": [{"id": k, "label": CAP_LABELS[k], "usd_per_million": v} for k, v in CAPS.items()],
        "budget": {**dict(data.get("budget") or {}), "balance_now": balance()},
        "last_run": data.get("last_run"),
        "last_error": data.get("last_error") or "",
        "model_count": len(snap.get("models") or []),
        "decider": decider() if snap else "",
        "choices": choices_overview() if snap else {},
        "events": list(data.get("events") or [])[:10],
    }
