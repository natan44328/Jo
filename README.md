# Jo

Kurze, deutsche Skills für Natans lokales Qwen in LM Studio. Sie sind so
geschrieben, dass sie zu den vorhandenen Werkzeugen im `pc`-MCP-Server
(`lm-werkzeuge/server.py` und `pc.ps1`) auf seinem PC passen, und kurz genug,
dass sie in den kleinen Kontext eines 4B-Modells ohne Internet passen.

## Skills

- `skills/brief-scannen` - gescannten Brief/Zettel/Rechnung lesen und ändern
- `skills/dokument-erstellen` - Dokument/Tabelle/PDF erstellen oder umwandeln
- `skills/pdf-formular-ausfuellen` - PDF-Formularfelder ausfüllen
- `skills/programme-und-fenster-steuern` - Programme/Fenster/Lautstärke/WLAN usw. steuern

## Installation auf dem PC

Jede `SKILL.md`-Datei liegt in ihrem eigenen Ordner unter `skills/`. Damit
Qwens `skill_find`/`skill_read` (aus `lm-werkzeuge/skills.py`) sie findet, den
jeweiligen Ordner nach `~/.agents/skills/<name>/SKILL.md` kopieren.
