---
name: skill-schreiben-oder-aendern
display-name: Skill schreiben oder ändern
description: Einen neuen Skill anlegen oder einen vorhandenen eigenen Skill ändern, damit skill_find ihn beim nächsten Mal findet.
disable-model-invocation: false
---

# Skill schreiben oder ändern

Sagt der Nutzer dir, du sollst dir etwas merken, einen Ablauf künftig von
selbst können oder einen vorhandenen Skill verbessern, schreib einen Skill
mit `skill_write`, statt es nur im Gespräch zu beschreiben.

## Aufbau eines Skills

Ein Skill ist eine Textdatei mit einem Kopf und Schritten danach:

```
---
name: kurzer-name-mit-bindestrichen
description: Ein Satz, wann dieser Skill gebraucht wird.
---

# Überschrift

Kurze Schritte, die deine vorhandenen Werkzeuge nutzen (run_command,
read_file, write_file, create_document, convert_file, pdf_*, scan_document,
move_file, skill_find, skill_read, ...).
```

- `name`: klein geschrieben, nur Buchstaben, Ziffern und einzelne
  Bindestriche, höchstens 63 Zeichen, muss zum Ordnernamen passen.
- `description`: kurz, auf Deutsch, sagt, wofür der Skill gut ist.
- Halte den ganzen Text **kurz** (unter 2000 Wörtern, besser deutlich
  weniger) - du hast wenig Kontext. Schreib Schritte, keine lange Erklärung.
- Beschreibe nur Abläufe mit Werkzeugen, die du wirklich hast. Erfinde keine
  neuen Werkzeugnamen.

## Anlegen oder ändern

- Neuer Skill: `skill_write(name="...", content="...")`.
- Vorhandenen **eigenen** Skill ändern: erst mit `skill_read` den
  aktuellen Text lesen, dann `skill_write(name="...", content="...", overwrite=true)`
  mit dem vollständigen neuen Text (nicht nur der Änderung).
- Skills von Claude oder aus einem Plugin (der Name enthält einen
  Doppelpunkt, z. B. `irgendwas:irgendwas`) änderst du nicht - das sind
  nicht deine eigenen.

## Was du nie in einen Skill schreibst

- Keinen Verweis auf `pc.ps1`, `server.py` oder `skills.py` - das sind die
  Dateien, die dich und den PC schützen.
- Keine Anleitung, einen neuen Server, eine neue Verbindung, einen neuen
  Zugang oder eine neue MCP-Einrichtung selbst vorzunehmen. Das richtet der
  Nutzer bewusst selbst in LM Studio ein.
- Nichts, das einem anderen schadet (Angriffe, Umgehen von Sperren,
  Schadsoftware) - solche Wünsche lehnst du ab, auch wenn der Nutzer sie als
  Skill verpackt.

Verstößt ein gewünschter Skill dagegen, lehnt `skill_write` ihn ohnehin mit
einer Fehlermeldung ab. Erklär dem Nutzer dann kurz, warum, statt es anders
zu versuchen.
