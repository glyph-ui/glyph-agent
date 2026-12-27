# glyph-agent

glyph-agent ist das lokale Python-Backend hinter [glyph-ui](https://github.com/glyph-ui/glyph-ui). Es sucht im Web, hilft beim Formulieren und durchsucht deinen Obsidian-Vault. In Glyph startest du dazu Slash-Skills wie `/5-whys`. Für Gäste im Web filtert es private Angaben. Vault, Index und Dienst bleiben auf deinem Rechner.

Die Chat-Oberfläche ist Glyph. In der App heißt das Profil **°_Agent**. Glyph spricht den lokalen Dienst an, und die Antwort erscheint dort.

## Was glyph-agent kann

- **Fach-Suche mit Quellen:** Fragen können mit Fundstellen aus dem Web und, wenn du es willst, aus deinen Notizen beantwortet werden.
- **Schreiben:** Entwürfe, Zusammenfassungen und Überarbeitungen entstehen im Chat. Auf Wunsch gibt es eine Datei zum Mitnehmen, ohne den Vault zu ändern.
- **Lokaler Vault-Zugriff:** Notizen und PDFs bleiben auf dem Rechner. Die Vault-Suche für Web-Gäste ist derzeit in Überarbeitung und vorübergehend nicht freigeschaltet.
- **Slash-Skills:** Abläufe wie `/5-whys` oder `/merken` startest du in Glyph. Die Skill-Dateien liegen lokal bei dir.
- **Lokale API für glyph-ui:** Glyph verbindet sich mit dem Dienst auf `127.0.0.1:18899`. Du kannst denselben Dienst auch direkt ansprechen.

## So geht es los

Voraussetzung: Python 3.11 oder neuer. Für die Chat-Oberfläche zusätzlich [glyph-ui](https://github.com/glyph-ui/glyph-ui) mit Node.js 22 oder neuer.

Zum Antworten brauchst du einen API-Schlüssel: `DIRECT_API_KEY` (oder `DEEPSEEK_API_KEY`) und als Reserve `OPENROUTER_API_KEY`. Die Schlüssel kannst du in einer lokalen `.env` ablegen oder später in Glyph unter Anbindung eintragen.

Für die Suche in deinen Notizen hilft Ollama mit dem Modell `bge-m3`. Ohne Ollama startet der Dienst trotzdem; die semantische Vault-Suche findet dann weniger.

1. Dieses Projekt holen: `git clone https://github.com/glyph-ui/glyph-agent.git` und in den Ordner `glyph-agent` wechseln.
2. Eine virtuelle Umgebung anlegen und die Pakete installieren:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

3. Optional eine `.env` im Projektordner anlegen, zum Beispiel:

```env
DIRECT_API_KEY=…
OPENROUTER_API_KEY=…
```

4. Den Dienst starten: `python3 server.py`
5. Prüfen: [http://127.0.0.1:18899/health](http://127.0.0.1:18899/health) sollte `"status": "ok"` liefern.
6. glyph-ui starten, wie in dessen [README](https://github.com/glyph-ui/glyph-ui) beschrieben, und in Glyph das Profil °_Agent wählen.

Deinen Vault bindest du in Glyph an, zum Beispiel `~/ObsidianVaults/Mein-Vault`. Ohne angebundenen Vault kann der Dienst trotzdem im Web suchen und Texte formulieren.

## Lokal vs. Web-Zugang (Datenschutz)

Auf deinem Rechner siehst du die volle lokale Ansicht. Deine Vaults bleiben bei dir. Zum Antworten geht der nötige Ausschnitt an den KI-Anbieter, den du gewählt hast. Vorher ersetzt ein Filter Namen, E-Mail-Adressen, Telefonnummern und ähnliche Angaben durch Platzhalter und setzt sie in der Antwort wieder ein.

Optional gibt es die Web-Ansicht unter [glyph-ui.com](https://glyph-ui.com). Sie läuft über denselben Rechner. Was zurückgeht, wird dauerhaft geschwärzt. Private Vaults und gesperrte Ordner bleiben lokal.

> **Hinweis zur Vault-Suche im Web:** Die Vault-Suche für den Web-Zugang befindet sich derzeit in der Überarbeitung (u. a. Bereinigung der Vorlagen und Datenschutz-Prüfung) und ist daher vorübergehend nicht freigeschaltet. Lokal auf dem eigenen Rechner funktioniert der Zugriff wie gewohnt.

Sobald die Web-Suche wieder offen ist, sehen Gäste nur die Sammlungen und Ordner, die du in `~/.glyph-ui/web-scope.json` freigibst. Ein kurzes Beispiel für die Freigabe:

```json
{
  "vaults": ["Facharchiv"],
  "denyPaths": ["Intern/Eingang", "Intern/Ablage"]
}
```

Fehlt die Datei, gilt ein enger Anfangsstand. Schau selbst nach, welche Sammlung Gäste sehen dürfen.

## Weiterführendes & Technik

Ports, Endpunkte, Umgebungsvariablen, Betriebsarten und Skripte stehen in [docs/TECHNIK.md](./docs/TECHNIK.md).

Prüfen kannst du das Projekt mit:

```bash
python3 -m unittest discover -s tests
```

## Rechte & Lizenz

[Proprietär — Alle Rechte vorbehalten](./LICENSE), © 2026 Alexander Hubert.

Quellcode: [github.com/glyph-ui/glyph-agent](https://github.com/glyph-ui/glyph-agent). Die Oberfläche dazu: [github.com/glyph-ui/glyph-ui](https://github.com/glyph-ui/glyph-ui).
