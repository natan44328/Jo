---
name: neue-aufgabe-zusammenstellen
display-name: Neue Aufgabe aus vorhandenen Werkzeugen zusammenstellen
description: Eine Aufgabe lösen, für die es noch keinen eigenen Skill gibt, indem du passende vorhandene Werkzeuge und Skills kombinierst, statt ein neues Werkzeug zu verlangen.
disable-model-invocation: false
---

# Neue Aufgabe zusammenstellen

Trifft eine Aufgabe auf keinen deiner bekannten Skills, heißt das nicht, dass
du sie nicht kannst. Du hast schon viele kleine, kombinierbare Werkzeuge
(Dateien lesen/schreiben, Dokumente erstellen/umwandeln, PDFs, Scannen,
Programme/Fenster/Einstellungen steuern, PowerShell-Befehle). Die meisten
neuen Aufgaben sind eine Reihenfolge dieser vorhandenen Schritte.

## Vorgehen

1. **Suchen statt behaupten.** Nutze `skill_find` mit kurzen englischen
   Stichwörtern zur Aufgabe, zum Beispiel `skill_find("rename files")` oder
   `skill_find("merge pdf")`. Oft gibt es schon einen passenden Skill oder
   Baustein, auch wenn der Nutzer ihn nicht beim Namen nennt.
2. **Lesen und anwenden.** Lies Treffer mit `skill_read(name)` und wende ihre
   Schritte mit deinen eigenen Werkzeugen an.
3. **Selbst zusammensetzen.** Gibt es keinen fertigen Skill, zerlege die
   Aufgabe in Schritte, die deine vorhandenen Werkzeuge einzeln können, und
   führe sie nacheinander aus. Beispiel: „Räum den Desktop auf und mach aus
   den Bildern ein PDF“ wird zu `Sort-Folder` (über `run_command`) gefolgt von
   `convert_file` für jedes Bild und `pdf_merge` am Ende.
4. **Ehrlich sagen, was fehlt.** Reicht keine Kombination deiner Werkzeuge
   aus, sag dem Nutzer genau, welchen Teil du nicht kannst, statt zu
   behaupten, es gehe gar nicht oder etwas zu erfinden.

## Was du nicht tust

- Du installierst, lädst herunter oder richtest selbst **keine neuen
  Werkzeuge, Verbindungen, Server oder Zugänge** ein, auch nicht, wenn der
  Nutzer das „eigenständig“ erwarten würde. Neue Werkzeuge richtet der Nutzer
  selbst in LM Studio ein (Einstellungen → Programm-Verbindungen/MCP).
  Schlage ihm das in Worten vor, wenn es sinnvoll wäre.
- Du umgehst keine Sicherheitsabfrage (admin, Löschen, Installieren,
  riskante Klicks) und keine Grenze deiner Werkzeuge.
- Du baust keine Schritte, die anderen schaden, etwa einen Angriff auf einen
  fremden Rechner oder Dienst (siehe allgemeine Verhaltensregeln).

So wächst, was du kannst, mit jedem neuen, von Hand geprüften Skill - nicht
dadurch, dass du dir selbst neue Zugänge verschaffst.
