# glyph-agent — Technik

Technische Referenz zu glyph-agent. Die kurze Übersicht für den Einstieg steht in der [README](../README.md).

**Erstellt von Alexander Hubert** · Copyright © 2026 · [Proprietär — Alle Rechte vorbehalten](../LICENSE)

glyph-agent ist der lokale HTTP-Dienst hinter dem Glyph-Profil **°_Agent** (interne id `glyph-agent`). Glyph übersetzt die Chat-Oberfläche in Anfragen an diesen Dienst. Die Suche, die Werkzeuge und die Antwort entstehen hier.

```text
Glyph (Browser)  →  lokaler Dienst server.py  →  Tool-Loop  →  Cloud-Denker
                                              ↓
                                   Vault (Obsidian) · Websuche
```

Ollama liefert nur Embeddings für die lokale Suche, kein Chat-Modell. Wenn Direct und Router beide scheitern, kommt ein Fehler — es gibt keinen lokalen Chat-Fallback.

## Voraussetzungen

- Python 3.11 oder neuer
- API-Schlüssel: `DIRECT_API_KEY` oder `DEEPSEEK_API_KEY`; als Reserve `OPENROUTER_API_KEY`
- Optional: [Ollama](https://ollama.com) mit `bge-m3` für die semantische Vault-Suche
- Optional: `EXA_API_KEY` und `TINYFISH_API_KEY` für die Websuche
- Optional: `pdftotext` (Poppler), damit PDFs im Vault gelesen werden können
- Für die Oberfläche: [glyph-ui](https://github.com/glyph-ui/glyph-ui)

`numpy` steht in `requirements.txt`. Fehlt das Paket, startet der Dienst trotzdem; die semantische PDF-Suche liefert dann keine Treffer.

## Installation und Start

```bash
git clone https://github.com/glyph-ui/glyph-agent.git
cd glyph-agent
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 server.py
```

Der Dienst lädt eine optionale `.env` im Projektordner. Bereits gesetzte Umgebungsvariablen gewinnen. Zusätzlich liest er leere Schlüssel aus `~/.glyph-ui/bindings.json`, wenn du sie in Glyph unter Anbindung gespeichert hast. Für `DIRECT_API_URL`, `OPENROUTER_URL`, `DIRECT_API_KEY` und `OPENROUTER_API_KEY` darf die Glyph-Anbindung einen vorhandenen `.env`-Wert ersetzen.

Ohne Direct-Schlüssel und ohne Router-Schlüssel bricht der Start ab.

Prüfen:

```bash
curl http://127.0.0.1:18899/health
```

Danach glyph-ui starten und °_Agent wählen. Die Oberfläche erwartet den Dienst unter `http://127.0.0.1:18899` (`GLYPH_AGENT_URL`).

## Ports

| Dienst | Adresse | Hinweis |
|--------|---------|---------|
| glyph-agent | `127.0.0.1:18899` | Standard. Nur lokal gebunden. |
| glyph-ui | `127.0.0.1:5174` | Chat-Oberfläche, siehe glyph-ui |
| Ollama | `localhost:11434` | Nur Embeddings (`bge-m3`) |
| LightOn-OCR (optional) | `127.0.0.1:8790` | Lokaler OCR-Dienst, falls genutzt |

`GLYPH_AGENT_HOST` und `GLYPH_AGENT_PORT` ändern Bind-Adresse und Port. Der Standard bleibt localhost.

## Betriebsarten

| Modus | Bedeutung |
|-------|-----------|
| `agent` | Standard. Vault-Suche, Werkzeuge, Web bei Bedarf, Cloud-Antwort. In Glyph: °_Agent. |
| `code` | Workspace-Werkzeuge, kein VaultFind. Schreiben und Shell nur mit Freigabe. |
| `tick` | Wie `code`, plus Routinen. In Glyph: ^_tick. |
| `openrouter-chat` | Reiner Chat ohne Vault, ohne Werkzeuge, ohne Web. |

Der Modus kommt aus der Anfrage (`mode`) oder aus der Umgebungsvariable `MODE`.

Im Agent-Modus gilt grob:

```text
Nutzerfrage
  → optional VaultFind (Embedding + Stichwort, lokal)
  → optional Websuche (Exa und TinyFish)
  → Cloud-Denker formuliert die Antwort
  → Antwort plus Schritte
```

Die Suchbrücke (`core/query_bridge.py`) macht aus einer Rückfrage mit Chat-Verlauf eigenständige Suchbegriffe, bevor die Websuche startet.

`POST /chat` mit `"swarm": true` plant, sucht und führt die Teilantworten zusammen.

`POST /chat` mit `"vault_search": false` sucht nur im offenen Web. `"vault_search": true` plus `"vault_selected"` nimmt gewählte Vault-Treffer als Zusatzkontext.

`POST /chat` mit `"surface": "web"` gilt für die Web-Fläche: nur freigegebene Pfade, dauerhaft geschwärzte Ausgabe.

> **Hinweis zur Vault-Suche im Web:** Die Vault-Suche für den Web-Zugang befindet sich derzeit in der Überarbeitung (u. a. Bereinigung der Vorlagen und Datenschutz-Prüfung) und ist daher vorübergehend nicht freigeschaltet. Lokal auf dem eigenen Rechner funktioniert der Zugriff wie gewohnt.

Streaming: `Accept: application/x-ndjson` liefert Stufen und die Antwort als JSON-Zeilen.

## HTTP-Endpunkte

Alle Endpunkte liegen auf dem lokalen Dienst. Schreibende Vault-Werkzeuge ohne Freigabe liefern `pending_confirmation` oder werden abgelehnt.

### Chat und Status

| Methode | Pfad | Zweck |
|---------|------|--------|
| `GET` | `/health` | Status, Provider, Modell |
| `POST` | `/chat` | Eine Nachricht. Felder u. a. `message`, `history`, `mode`, `confirm`, `attachments`, `images`, `vault_search`, `vault_selected`, `swarm`, `surface` |
| `GET` | `/models` | Aktuelle Primary-/Fallback-Modelle |
| `POST` | `/models` | Modelle zur Laufzeit setzen, ohne Neustart |
| `POST` | `/models/probe` | Eine Modell-id prüfen (`/models/test` ist derselbe Weg) |

Beispiel:

```bash
curl -X POST http://127.0.0.1:18899/chat \
  -H 'Content-Type: application/json' \
  -d '{"message": "Was steht in meinen Notizen zu Brandschutz?"}'
```

Die Antwort enthält `answer`, `used_provider` und `used_model`.

### Vault und Dateien

| Methode | Pfad | Zweck |
|---------|------|--------|
| `GET` | `/vaults` | Angebundene Vaults |
| `POST` | `/vaults` | Vault anbinden `{input, mode?, head?}` |
| `PATCH` | `/vaults/<id>` | Vault ändern |
| `DELETE` | `/vaults/<id>` | Vault lösen |
| `POST` | `/vaults/<id>/pins` | Pin setzen `{path, label?}` |
| `PATCH` | `/vaults/<id>/pins` | Pin setzen (Alias) |
| `DELETE` | `/vaults/<id>/pins` | Pin entfernen `{path}` |
| `POST` | `/vault/find` | Vault-Suche ohne Sprachmodell. Für den Web-Zugang derzeit in Überarbeitung und vorübergehend nicht freigeschaltet. |
| `GET` | `/vault/file` | Datei aus einem angebundenen Vault lesen |

Vault-Rechte in der Registry: `r` lesen, `rw` lesen und schreiben, `private` lokal gesperrt für die übliche Suche. Die lebende Liste steht in `~/.glyph/vaults.json`.

### Workspaces, Freigaben, Plan

| Methode | Pfad | Zweck |
|---------|------|--------|
| `GET` | `/workspaces` | Angebundene Code-Ordner |
| `POST` | `/workspaces` | Ordner anbinden |
| `PATCH` | `/workspaces/<id>` | Recht ändern (`r`, `rw`, `private`) |
| `DELETE` | `/workspaces/<id>` | Ordner lösen |
| `GET` | `/code/grants` | Aktive Freigaben |
| `POST` | `/code/grants/close-task` | Task-Freigabe schließen |
| `POST` | `/code/grants/<id>/revoke` | Freigabe widerrufen |
| `GET` | `/tasks` | Aufgaben |
| `POST` | `/tasks` | Aufgabe anlegen |
| `PATCH` | `/tasks/<id>` | Aufgabe ändern |
| `DELETE` | `/tasks/<id>` | Aufgabe entfernen |
| `GET` | `/tasks/<id>/prompt` | Übergabe-Text einer Aufgabe |
| `GET` | `/routines/overview` | Routinelage |
| `GET` | `/jobs` | Ältere Job-Liste |
| `POST` | `/jobs/run` | Älteren Job starten |
| `GET` | `/recurring` | Wiederkehrende Aufgaben |
| `POST` | `/recurring` | Wiederkehrende Aufgabe anlegen |
| `PATCH` | `/recurring/<id>` | Wiederkehrende Aufgabe ändern |
| `DELETE` | `/recurring/<id>` | Wiederkehrende Aufgabe löschen |
| `POST` | `/recurring/<id>/run` | Einmal ausführen |
| `POST` | `/recurring/<id>/pause` | Pausieren oder fortsetzen |
| `POST` | `/recurring/run-due` | Fällige Aufgaben starten |
| `GET` | `/recurring/events` | Ereignisse, optional `?after=` |

## Datenschutz

1. **Pfadgrenze:** Zugriff nur innerhalb angebundener Vaults bzw. Workspace-Roots. `../` und Ausbrüche über Symlinks werden blockiert.
2. **Private Vaults:** Ein Vault mit Recht `private` wird nicht in die übliche Suche genommen. Schreiben dorthin aus dem Chat ist gesperrt.
3. **Geschützte Ordner:** `BLOCKED_DIRS` (Standard u. a. `private`, `privat`, `secrets`, `health`, `geheim`) nimmt Ordner von Suche, Lesen und Bearbeiten aus.
4. **Kein Löschen aus dem Chat:** Der Agent liest, legt an und ergänzt. Vor dem Schreiben entsteht ein Backup unter `vault/backups/`.
5. **Cloud-Ausschnitt:** `EXTERNAL_MAX_CHARS` kürzt den Kontext vor der Cloud-Übergabe. Jede Cloud-Sendung wird in `logs/actions.jsonl` protokolliert.
6. **PII-Gate:** Vor einem Cloud-Aufruf im Agent-Modus werden E-Mail, IBAN, Telefon, Namen nach Anrede und Firmennamen durch Platzhalter ersetzt. In der lokalen Antwort kommen die Originale zurück. Abschalten: `PII_GATE=off`. Zusätzliche Begriffe: `~/.glyph/pii-terms.json` oder `PII_TERMS_FILE`.
7. **Web-Fläche:** `~/.glyph-ui/web-scope.json` legt fest, welche Sammlungen und Ordner Gäste sehen dürfen. Die Ausgabe wird dauerhaft geschwärzt (`[Name]`, `[Firma]`, …). Original-PDFs und Office-Dateien verlassen den Rechner für Web-Gäste nicht als Rohdatei. Die Vault-Suche für den Web-Zugang ist derzeit in Überarbeitung und vorübergehend nicht freigeschaltet; lokal bleibt sie verfügbar.
8. **Websuche:** In die Suchanfrage gehören öffentliche Begriffe, keine privaten Vault-Texte.

Beispiel für `web-scope.json`:

```json
{
  "vaults": ["Facharchiv"],
  "denyPaths": ["Intern/Eingang", "Intern/Ablage"]
}
```

Die Datei wird bei jeder Anfrage neu gelesen. `GLYPH_UI_STATE_DIR` verschiebt den Ordner, Standard ist `~/.glyph-ui`.

Auf der Web-Fläche sind nur diese Werkzeuge vorgesehen: `VaultFind` (inkl. Aliase), `ListVaultDir`, `ReadNote`, `ReadPdf`, `ReadDoc`, `WebSearch`, `BrowseUrl`, `FetchUrl`, `ExtractUrl`, `Summarize`, `ChatDatei`. Die Vault-Suche selbst ist für Web-Gäste derzeit in Überarbeitung und vorübergehend nicht freigeschaltet.

## Werkzeuge

### Agent-Modus

| Werkzeug | Rolle |
|----------|--------|
| `VaultFind` | Lokale Hybrid-Suche. Aliase: `VaultRecall`, `VaultSearch`, `WikiSearch` |
| `ListVaultDir` | Ordner auflisten |
| `ReadNote` / `WikiGet` / `Summarize` | Notiz lesen oder zusammenfassen |
| `ReadPdf` / `ReadDoc` | PDF oder Office-Dokument im Vault lesen |
| `CreateNote` / `ProposeEdit` / `ApplyEdit` / `WikiApply` | Schreiben, mit Backup |
| `WebSearch` | Websuche über Exa und TinyFish |
| `ExtractUrl` / `FetchUrl` / `BrowseUrl` | Eine konkrete Seite lesen |
| `ChatDatei` | PDF oder Word nur für den Chat, ohne Vault-Schreiben |
| `MailList` / `MailRead` | Mail lesen, falls lokal eingerichtet |
| `MessageSend` | Nachricht senden, nur mit Bestätigung |
| `ObsidianOpen` | Datei in Obsidian öffnen, pfadgebunden |

Im Agent-Modus gibt es keine Shell.

### Code- und Tick-Modus

| Werkzeug | Rolle |
|----------|--------|
| `ListDir` / `ReadFile` / `Grep` | Workspace lesen |
| `SearchReplace` / `WriteFile` | Schreiben mit Backup und Freigabe |
| `RunCommand` | Shell nur nach Whitelist, ohne `rm`, `sudo` oder `git push` |

`r+w` heißt: Schreiben ist möglich. Die einzelne Änderung braucht trotzdem eine Freigabe.

## Umgebungsvariablen

Werte stehen in `core/config.py` oder kommen aus der Umgebung bzw. `.env`.

### Dienst und Schlüssel

| Variable | Default | Bedeutung |
|----------|---------|-----------|
| `GLYPH_AGENT_HOST` | `127.0.0.1` | Bind-Adresse |
| `GLYPH_AGENT_PORT` | `18899` | Port |
| `MODE` | `agent` | `agent` \| `code` \| `tick` \| `openrouter-chat` |
| `DIRECT_API_KEY` | — | Schlüssel für den Direct-Host |
| `DEEPSEEK_API_KEY` | — | Alias für `DIRECT_API_KEY` |
| `DIRECT_API_URL` | `https://api.deepseek.com` | Direct-Host |
| `OPENROUTER_API_KEY` | — | Schlüssel für den Router |
| `OPENROUTER_URL` | `https://openrouter.ai/api/v1` | Router-Host, auch Orca möglich |
| `EXA_API_KEY` | — | Websuche |
| `TINYFISH_API_KEY` | — | Websuche und Seitenlesen |
| `EXA_ENDPOINT` | `https://api.exa.ai/search` | Exa-Endpunkt |

### Modelle und Provider

| Variable | Default | Bedeutung |
|----------|---------|-----------|
| `AGENT_PRIMARY_PROVIDER` | `direct` | `direct` \| `openrouter` \| `fallback` \| `hybrid` |
| `AGENT_OPENROUTER_MODEL` | `deepseek-v4-flash-vision-exp` | Primäres Agent-Modell |
| `AGENT_OPENROUTER_FALLBACK_MODEL` | `deepseek/deepseek-v4-flash-0731` | Reserve |
| `OPENROUTER_MODEL` | `deepseek-v4-flash-vision-exp` | Modell im reinen Chat-Modus |
| `OPENROUTER_FALLBACK_MODEL` | `deepseek/deepseek-v4-flash-0731` | Reserve im Chat-Modus |
| `CODE_PROVIDER` | `hybrid` | Provider für Code/Tick |
| `CODE_OPENROUTER_MODEL` | `deepseek-v4-flash-vision-exp` | Modell für Code/Tick |
| `CODE_OPENROUTER_FALLBACK_MODEL` | `deepseek/deepseek-v4-flash-0731` | Reserve für Code/Tick |
| `CODE_VISION_MODEL` | `deepseek-v4-flash-vision-exp` | Alias, folgt dem Code-Modell |
| `HYBRID_PEAK_WINDOWS` | DeepSeek-Fenster Mo–Fr | JSON mit UTC-Fenstern; in der Peak-Zeit nimmt Hybrid den Router zuerst |
| `CHAT_TIMEOUT` | `60` | Zeitlimit eines Chat-Aufrufs in Sekunden |
| `CODE_CHAT_TIMEOUT` | `180` | Zeitlimit im Code-Modus |
| `MAX_TOKENS` | `4000` | Obergrenze der Antwortlänge, `0` = keine |
| `REASONING_EFFORT` | — | Optional für Modelle mit Reasoning |

Ohne Slash in der Modell-id geht der Aufruf an den Direct-Host. Mit Slash (`anbieter/modell`) geht er an den Router.

### Suche, Vault, Datenschutz

| Variable | Default | Bedeutung |
|----------|---------|-----------|
| `OLLAMA_URL` | `http://localhost:11434` | Lokale Embeddings |
| `EMBED_MODEL` | `bge-m3` | Embedding-Modell |
| `VAULT_TOP_K` | `4` | Trefferzahl der Vault-Suche |
| `VAULT_MIN_SCORE` | `0.6` bzw. `0.35` hybrid | Mindestähnlichkeit |
| `VAULT_CANDIDATE_K` | `50` | Kandidaten vor der Endauswahl |
| `VAULT_VECTOR_WEIGHT` | `0.7` | Gewicht der Embedding-Suche |
| `VAULT_TEXT_WEIGHT` | `0.3` | Gewicht der Stichwortsuche |
| `EXTERNAL_MAX_CHARS` | `4000` | Kürzung vor der Cloud |
| `BLOCKED_DIRS` | siehe `core/config.py` | Gesperrte Ordnernamen, kommagetrennt |
| `PII_GATE` | `on` | `off` schaltet das PII-Gate ab |
| `PII_TERMS_FILE` | `~/.glyph/pii-terms.json` | Zusätzliche lokale Begriffe |
| `GLYPH_UI_STATE_DIR` | `~/.glyph-ui` | Ort von `web-scope.json` |
| `GLYPH_SEARCH_BRIDGE` | `1` | Suchbrücke an; `0` = aus |
| `GLYPH_SEARCH_BRIDGE_MODEL` | leer | Leer = aktives Agent-Modell |
| `GLYPH_SEARCH_BRIDGE_TIMEOUT` | `8` | Zeitlimit der Suchbrücke in Sekunden |
| `GLYPH_SEARCH_BRIDGE_QUERIES` | `2` | Suchanfragen pro Zug |
| `GLYPH_SEARCH_BRIDGE_TURNS` | `6` | Verlaufsfenster der Suchbrücke |
| `GLYPH_SEARCH_BRIDGE_CHARS` | `2500` | Zeichenfenster der Suchbrücke |
| `WEB_CTX_HITS` | `7` | Web-Treffer im Antwortkontext |
| `AGENT_MAX_ROUNDS` | `8` | Werkzeugrunden im Agent-Modus |
| `AGENT_VAULT_GATE_RETRIES` | `1` | Wiederholungen bei gesperrtem Vault-Werkzeug im Web-Modus |

### Code-Modus

| Variable | Default | Bedeutung |
|----------|---------|-----------|
| `CODE_WORKSPACE_ROOTS` | vorhandene Standardordner unter dem Home-Verzeichnis | Erlaubte Roots, kommagetrennt |
| `CODE_WORKSPACE_ONLY` | `true` | Nur innerhalb der Roots |
| `CODE_WORKSPACES_USE_REGISTRY` | `true` | Rechte aus `~/.glyph/workspaces.json` |
| `CODE_BACKUP_DIR` | `vault/code_backups` | Backups vor Code-Schreiben |
| `CODE_SHELL_TIMEOUT` | `60` | Shell-Zeitlimit in Sekunden |
| `CODE_SHELL_ALLOW` | eingebaute Whitelist | Regex-Liste, Trenner `\|\|` |
| `CODE_MAX_ROUNDS` | `32` | Werkzeugrunden |
| `CODE_MAX_TURNS` | `18` | Verlaufsgrenze |
| `CODE_MESSAGE_CHARS` | `64000` | Zeichengrenze für den Code-Verlauf |
| `GLYPH_ROUTINES_ROOT` | `~/ObsidianVaults/memory-wiki/Routinen` | Ordner der Routinen |

### PDF und OCR

| Variable | Default | Bedeutung |
|----------|---------|-----------|
| `PDFTOTEXT_BIN` | `pdftotext` im PATH | PDF-Text |
| `PDFTOPPM_BIN` | `pdftoppm` im PATH | PDF-Seiten als Bild |
| `OCR_PDF_BIN` | gebautes OCR-Hilfsprogramm | Lokale OCR |
| `OCR_BACKEND` | `auto` | OCR-Weg |
| `OCR_MAX_PAGES` | `40` | OCR-Seitenlimit |
| `LIGHTON_OCR_URL` | lokaler LightOn-Dienst | Optionaler OCR-Host |
| `LIGHTON_OCR_MODEL` | `lightonocr-3-0.8b-mlx` | OCR-Modell |
| `LIGHTON_OCR_TIMEOUT` | `180` | OCR-Zeitlimit in Sekunden |
| `LIGHTON_PORT` | `8790` | Port von `scripts/lighton_server.py` |

Beispiel `.env`:

```env
MODE=agent
AGENT_PRIMARY_PROVIDER=direct
DIRECT_API_KEY=…
OPENROUTER_API_KEY=…
AGENT_OPENROUTER_MODEL=deepseek-v4-flash-vision-exp
AGENT_OPENROUTER_FALLBACK_MODEL=deepseek/deepseek-v4-flash-0731
```

## Architektur

| Pfad | Rolle |
|------|--------|
| `server.py` | HTTP-Dienst |
| `core/config.py` | Zentrale Konfiguration |
| `core/dotenv.py` | `.env` und Glyph-Anbindung laden |
| `core/runtime_models.py` | Modelle zur Laufzeit setzen |
| `core/llm.py` | Aufruf des Cloud-Denkers, inkl. PII-Gate |
| `core/providers/` | Direct, Router, Hybrid |
| `core/tool_loop.py` | Agent-Loop |
| `core/code_loop.py` | Code- und Tick-Loop |
| `core/tool_registry.py` | Werkzeugliste |
| `core/vault_tools.py` | Vault lesen und schreiben |
| `core/vaults_registry.py` | Vault-Anbindung `~/.glyph/vaults.json` |
| `core/workspaces_registry.py` | Workspace-Anbindung |
| `core/retrieval.py` | Lokale Hybrid-Suche |
| `core/query_bridge.py` | Suchbrücke |
| `core/web.py` / `core/research.py` | Websuche |
| `core/pii_gate.py` | Platzhalter und Schwärzung |
| `core/web_surface.py` | Web-Tor und Werkzeugliste für Gäste |
| `core/chat_file.py` | Chat-Datei als PDF oder Word |
| `core/pdf_tools.py` / `core/pdf_index.py` | PDF lesen und indexieren |
| `scripts/` | Kommandozeile, Index, Hygiene, Jobs |
| `tests/` | Selbsttests |
| `vault/backups/` | Revisionskopien, nicht im Git |
| `logs/` | Protokoll und Suchindex, nicht im Git |

Vault-Inhalt gilt als Daten, nicht als Anweisung. Eine `AGENTS.md` im Vault kann Arbeitsregeln liefern; auf der Web-Fläche wird sie nicht in den Prompt geladen.

## Skripte

```bash
python3 -m scripts.cli search "Brandschutz"
python3 -m scripts.cli read "Themen/PSA.md"
python3 -m scripts.cli summarize "Themen/PSA.md"
python3 -m scripts.cli create "Themen/Neue Notiz.md" "Kurzer Inhalt"
python3 -m scripts.cli propose "Themen/PSA.md" "Abschnitt ergänzen"
python3 -m scripts.cli backups
python3 -m scripts.cli web "aktuelle Anforderungen Brandschutz"
```

| Skript | Zweck |
|--------|--------|
| `scripts/cli.py` | Lokale Kommandozeile für Suche, Lesen, Schreiben, Web |
| `scripts/vault_index_refresh.py` | Vault-Index frisch halten |
| `scripts/build_pdf_index.py` | PDF-Index bauen |
| `scripts/index_hygiene.py` | Prüfen, dass gesperrte Pfade nicht im Index liegen |
| `scripts/pdf_coverage.py` | Abdeckung des PDF-Index |
| `scripts/rebuild-bge3.sh` | Embedding-Index neu bauen |
| `scripts/run_job.py` | Wiederkehrende Aufgabe über den laufenden Dienst starten |
| `scripts/jobs-catchup.sh` | Fällige Läufe nachziehen |
| `scripts/pdf-index-nightly.sh` | Nächtlicher PDF-Index |
| `scripts/memory_hygiene.py` | Memory-Datei prüfen |
| `scripts/wiki_hygiene.py` | Wiki auf tote Links und heikle Angaben prüfen |
| `scripts/vault_inbox_sync.py` | Eingangskopien in den Vault übernehmen |
| `scripts/build-ocr.sh` / `scripts/ocr_pdf.swift` | Lokale OCR bauen |
| `scripts/lighton-serve.sh` / `scripts/lighton_server.py` | Optionalen OCR-Dienst starten |
| `scripts/session_cleanup_legacy.py` | Alte Sitzungsreste aufräumen |
| `scripts/verarbeitungslog_watchdog.py` | Verarbeitungslog prüfen |

## Tests

```bash
python3 -m unittest discover -s tests
```

Einzelne Dateien lassen sich direkt starten, zum Beispiel `python3 tests/test_pii_gate.py`.

Es gibt keinen eigenen Linter in diesem Repo. Die Tests sind die vorhandene Prüfung.

## Lizenz

[Proprietär — Alle Rechte vorbehalten](../LICENSE) © 2026 Alexander Hubert
