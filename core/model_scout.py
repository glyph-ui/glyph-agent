# -*- coding: utf-8 -*-
"""
Modell-Scout: °_Agent wählt seine Modelle selbst.

Schalter (Einstellungen, ~/.glyph/model_scout.json):
  mode     "manual" (Standard) = wie bisher Hauptmodell → Ersatzmodell
           "auto"              = der Scout wählt je Workflow und Anfrage
  cap      Kostenrahmen je 1 Mio. Token: sparsam | normal | grosszuegig
  monthly  optionale Monatsgrenze in USD (Verbrauch laut OpenRouter /key)
  decider  Entscheidungsmodell (Decisions-API) schätzt den Schwierigkeitsgrad

Ablauf im Automatik-Modus:
  1. Alle 15 Minuten (und sofort, wenn ein Modell verschwindet) holt der Scout die Modellliste von
     OpenRouter (Preise, Kontextfenster, Bilder, Ablaufdatum, Benchmarks von
     Artificial Analysis), die Entscheidungsmodelle und den Verbrauch des
     Schlüssels.
  2. Je Workflow-Art (Search, Write, Vault, Swarm) bewertet er die Qualität
     aus den passenden Indizes und die Kosten einer typischen Anfrage.
  3. Gewählt wird NICHT das beste Modell, sondern der Anfang der
     Pareto-Kante: vom günstigsten brauchbaren Modell aus geht es nur dann
     ein Modell weiter nach oben, wenn jede Preisverdopplung mindestens
     STEP Indexpunkte mehr bringt. Schwere Aufgaben (Entscheider) senken
     die Schwelle, leichte heben sie. Über dem Kostenrahmen nie.
  4. Eigene Messung: Antwortzeit und Fehlerquote je Modell. Zu langsame oder
     wackelige Modelle fallen aus der Auswahl.
  5. Guthaben leer (HTTP 402) oder Monatsgrenze erreicht → nur kostenlose
     Modelle, bis ein späterer Lauf wieder bezahlen kann. Ordner mit dem
     Recht „Privat“ liest °_Agent ohnehin nie, auch nicht für kostenlose.
  6. Nicht auf den nächsten Lauf warten: Antwortet ein Modell nicht, kommt
     sofort das nächste der Liste. Ist ein Modell verschwunden (z. B. von
     kostenlos auf bezahlt umgestellt: die :free-Variante gibt es dann nicht
     mehr) oder das Guthaben leer, fliegt es aus der Liste und der Abgleich
     läuft sofort.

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
REFRESH_S = 900
FREE_RETRY_S = 3600
KICK_GAP_S = 120  # sofortiger Abgleich höchstens alle 2 Minuten
GONE_MARKERS = ("http 404", "http 410", "no endpoints", "not a valid model", "model not found",
                "is not available", "does not exist")
DECIDER_TIMEOUT = 2.5

# Kostenrahmen: höchster Preis je 1 Mio. Token (Eingabe und Ausgabe), USD.
CAPS = {"sparsam": 0.5, "normal": 2.0, "grosszuegig": 10.0}
CAP_LABELS = {"sparsam": "Sparsam", "normal": "Normal", "grosszuegig": "Großzügig"}
# Reserve: unter `low` $ Guthaben nur kostenlose Modelle, ab `high` $ wieder bezahlte.
# Der Abstand verhindert ständiges Hin und Her; der Rest bleibt als Polster.
DEFAULT_SETTINGS = {"mode": "manual", "cap": "sparsam", "monthly": None, "decider": True,
                    "reserve_low": 3.0, "reserve_high": 5.0}
REFRESH_FREE_S = 300  # ohne bezahlte Modelle: Guthaben alle 5 Minuten prüfen

# Rangpunkte (Perzentil 0–100), die eine Preisverdopplung mindestens bringen muss.
STEP = 8.0
# Untergrenze je Schwierigkeit: schwächer als dieser Rang wird nicht gewählt.
FLOORS = {0: 25.0, 1: 40.0, 2: 50.0, 3: 50.0}
DIFFICULTY_LABEL = {0: "leicht", 1: "normal", 2: "anspruchsvoll", 3: "sehr schwer"}

# Workflow-Arten: Startschätzung Token je Anfrage (Eingabe, Ausgabe, alle
# Modellaufrufe der Anfrage zusammen), Mindestkontext, Antwortzeit-Grenze und
# Gewichtung der Benchmark-Indizes. Sobald echte Anfragen gelaufen sind, zählen
# die gemessenen Token (usage von OpenRouter), nicht mehr diese Schätzung.
# Swarm: Plan-Aufruf (kurz) + Synthese über höchstens 12 Quellen-Ausschnitte.
PROFILES = {
    "search": {"tokens": (8000, 1200), "ctx": 64000, "max_s": 45,
               "q": {"intelligence_index": 0.7, "agentic_index": 0.3},
               "why": "genaue Ausführung"},
    "write": {"tokens": (3000, 1500), "ctx": 32000, "max_s": 60,
              "q": {"multilingual_index": 0.6, "intelligence_index": 0.4},
              "why": "gutes Deutsch"},
    "vault": {"tokens": (6000, 1000), "ctx": 128000, "max_s": 45,
              "q": {"intelligence_index": 1.0},
              "why": "genaue Fundstellen"},
    "swarm": {"tokens": (4500, 1700), "ctx": 32000, "max_s": 120,
              "q": {"agentic_index": 0.6, "intelligence_index": 0.4},
              "why": "mehrstufiges Arbeiten"},
}
BASES = tuple(PROFILES)

# Bevorzugte Entscheider-Familien (neueste Version gewinnt), dann der günstigste.
DECIDER_FAMILIES = ("typesafe/jev-", "perplexity/pplx-decider-", "google/gemini-decision-")

_request = contextvars.ContextVar("glyph_scout_request", default=None)
_lock = threading.RLock()
_state = None
_thread = None
_decision_cache = {}
_last_kick = 0.0


# ── Speicher ──────────────────────────────────────────────────────────────
def _empty():
    return {
        "settings": dict(DEFAULT_SETTINGS),
        "snapshot": None,
        "stats": {},
        "budget": {"state": "ok", "since": None, "usage_monthly": None,
                   "balance": None, "balance_at": None, "spent_since": 0.0},
        "events": [],
        "usage": {},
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
    if active():
        ensure_started()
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


def _post(path, body, timeout=10):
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
    idx = {k: aa.get(k) for k in ("intelligence_index", "agentic_index", "multilingual_index")
           if isinstance(aa.get(k), (int, float))}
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
    """Guthaben in USD: letzter Stand von OpenRouter minus seither abgerechnete Antworten."""
    b = _load().get("budget") or {}
    if not isinstance(b.get("balance"), (int, float)):
        return None
    return round(b["balance"] - float(b.get("spent_since") or 0.0), 4)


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
        new = "ok"  # Guthaben unbekannt: nach einer Stunde wieder versuchen
    if new != state:
        b.update(state=new, since=int(now) if new != "ok" else None)
        bal_txt = f"{bal:.2f}".replace(".", ",") + " $" if bal is not None else ""
        _event({
            "cap": f"Monatsgrenze {monthly} $ erreicht → kostenlose Modelle",
            "reserve": f"Guthaben {bal_txt} unter {low:g} $ → kostenlose Modelle, Polster bleibt",
            "ok": f"Guthaben {bal_txt} → bezahlte Modelle" if bal_txt else "Wieder bezahlte Modelle",
        }.get(new, new))


def spend(usd):
    """Abgerechnete Kosten einer Antwort: Guthaben sofort fortschreiben, Grenze prüfen."""
    try:
        usd = float(usd or 0)
    except (TypeError, ValueError):
        return
    if usd <= 0:
        return
    with _lock:
        b = _load()["budget"]
        b["spent_since"] = round(float(b.get("spent_since") or 0.0) + usd, 6)
        before = b.get("state")
        _budget_update(time.time())
        if b.get("state") != before:
            _save()


def refresh(force=False):
    """Modelle, Entscheider, Verbrauch und Guthaben holen; Wahl neu berechnen."""
    data = _load()
    now = time.time()
    every = REFRESH_FREE_S if free_mode() else REFRESH_S
    if not force and data.get("last_run") and now - data["last_run"] < every - 5:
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
    usage = None
    try:
        usage = (_get("/key").get("data") or {}).get("usage_monthly")
    except Exception:
        pass
    bal = None
    try:
        cr = _get("/credits").get("data") or {}
        bal = round(float(cr["total_credits"]) - float(cr["total_usage"]), 4)
    except Exception:
        pass
    with _lock:
        data["snapshot"] = {"at": int(now), "models": models, "deciders": deciders}
        data["last_run"] = now
        data["last_error"] = ""
        b = data["budget"]
        b["usage_monthly"] = usage
        if bal is not None:
            b.update(balance=bal, balance_at=int(now), spent_since=0.0)
        _budget_update(now)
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
    """Sofortiger Abgleich im Hintergrund (nicht auf den Viertelstunden-Lauf warten)."""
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
    return "error"


def ensure_started():
    """Hintergrund-Lauf (alle 15 Minuten), nur solange Automatik an ist."""
    global _thread
    if _in_tests():
        return
    with _lock:
        if _thread is not None and _thread.is_alive():
            return

        def loop():
            while True:
                try:
                    if active():
                        refresh()
                except Exception as e:
                    _log.log("scout_error", error=str(e)[:200])
                time.sleep(60)

        _thread = threading.Thread(target=loop, name="model-scout", daemon=True)
        _thread.start()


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
    weights = PROFILES.get(base, PROFILES["search"])["q"]
    total, wsum = 0.0, 0.0
    for name, w in weights.items():
        val = idx.get(name)
        pct = _percentile(name, val) if val is not None else None
        if pct is None:
            iv = idx.get("intelligence_index")
            if iv is None:
                continue
            pct = (_percentile("intelligence_index", iv) or 0) - 5  # Ersatz, leicht abgewertet
        total += w * pct
        wsum += w
    return round(total / wsum, 1) if wsum else None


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


def _stats_ok(mid, base):
    st = (_load().get("stats") or {}).get(mid) or {}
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
        if not free and (m["prompt"] > cap or m["completion"] > cap):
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
    """Knie der Pareto-Kante („Kneedle“): der Punkt, ab dem mehr Geld kaum
    noch mehr Qualität bringt.

    Kosten auf log-Skala (Verdopplungen), beides auf 0–1 normiert; gewählt
    wird das Modell mit dem größten Abstand über der Geraden vom günstigsten
    zum teuersten brauchbaren Modell. Unter `floor` beginnt die Kante nie.
    """
    if not front:
        return None
    start = next((n for n, m in enumerate(front) if m["q"] >= floor), len(front) - 1)
    pts = front[start:]
    if len(pts) == 1:
        return start
    if len(pts) == 2:
        a, b = pts
        doublings = max(math.log2(max(b["cost"], 1e-9) / max(a["cost"], 1e-9)), 0.25)
        return start + (1 if (b["q"] - a["q"]) / doublings >= STEP else 0)
    xs = [math.log2(max(m["cost"], 1e-9)) for m in pts]
    ys = [m["q"] for m in pts]
    x0, x1, y0, y1 = xs[0], xs[-1], ys[0], ys[-1]
    if x1 - x0 < 1e-9 or y1 - y0 < 1e-9:
        return start
    best, best_d = 0, -1.0
    for n, (x, y) in enumerate(zip(xs, ys)):
        d = (y - y0) / (y1 - y0) - (x - x0) / (x1 - x0)
        if d > best_d:
            best, best_d = n, d
    return start + best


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
        # 402 heißt: wirklich nichts mehr da — der gemerkte Stand ist veraltet.
        if isinstance(b.get("balance"), (int, float)):
            b.update(balance=0.0, spent_since=0.0)
        if b.get("state") != "empty":
            b.update(state="empty", since=int(time.time()))
            _event("Guthaben leer → kostenlose Modelle")
            _save()
    kick()  # Verbrauch und Modellliste sofort neu holen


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
        "state": {"workflow": base or "search", "anhaenge": int(attachments or 0), "aufgabe": text[:4000]},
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
        self._val = (str(text or "")[:4000], int(images or 0))
        self._token = None

    def __enter__(self):
        self._token = _request.set(self._val)
        return self

    def __exit__(self, *exc):
        _request.reset(self._token)
        return False


def request_info():
    return _request.get() or ("", 0)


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
        reason = (
            f"{why} · {DIFFICULTY_LABEL.get(level, 'normal')} · Rang {rank}/100 · "
            f"{_usd(pick['prompt'] * 1e6)} / {_usd(pick['completion'] * 1e6)} $ je Mio. Token"
        )
        if did:
            reason += f" · eingeschätzt von {did.split('/')[-1]}"
    return {"models": [m["id"] for m in ranked[:3]], "reason": reason, "free": free, "difficulty": level}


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
