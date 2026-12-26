---
name: brief-scannen
display-name: Brief scannen und bearbeiten
description: Ein Foto oder einen gescannten Brief (Zettel, Rechnung, Formular) in ein bearbeitbares Dokument umwandeln und darin Text ändern.
disable-model-invocation: false
---

# Brief scannen und bearbeiten

Nutze diesen Weg, wenn der Nutzer einen gescannten Brief, ein Foto von einem
Zettel oder eine Rechnung hat und du den Text lesen oder ändern sollst.

## Schritte

1. **Scannen.** Rufe `scan_document` mit dem Bild als `source` und einem
   Zielnamen auf, der auf `.odt` endet, zum Beispiel
   `scan_document(source="Bilder/brief.jpg", target="Desktop/brief.odt")`.
   Das Werkzeug liest den Brief zweimal und schreibt ein LibreOffice-Dokument.
   Setze `picture=true` nur, wenn der Nutzer ausdrücklich nur ein Bild will.

2. **Unsichere Wörter zeigen.** Das Ergebnis markiert Wörter, bei denen die
   Erkennung unsicher war (gelb). Nenne diese Wörter dem Nutzer wörtlich und
   rate sie nie selbst. Frage nach, wenn etwas wichtig ist, etwa ein Betrag,
   eine IBAN oder ein Name.

3. **Text lesen oder ändern.** Lies den Brief mit `read_file`. Zum Ändern nimm
   `pdf_replace_text` (geht auch mit `.odt`): gib die alte und die neue
   Textstelle an und ein neues Ziel, zum Beispiel
   `pdf_replace_text(source="Desktop/brief.odt", target="Desktop/brief-neu.odt", old="altes Wort", new="neues Wort")`.
   Das Aussehen bleibt erhalten. Ein geändertes gelbes Wort ist danach nicht
   mehr gelb.

## Regeln

- Nur ganze Wörter und Zahlen werden ersetzt. 12 bleibt in 120 stehen.
- Nach jeder Änderung vergleicht das Werkzeug die Seite mit dem Original und
  meldet `Geprüft:` oder `WARNUNG:`. Gib eine Warnung an den Nutzer weiter.
- Mehrzeiliger Text wird Zeile für Zeile ersetzt. Neue Zeilen oder Bilder gehen
  nicht.
- Sage erst dann, dass etwas fertig ist, wenn das Werkzeug es bestätigt hat.
- Lösche oder überschreibe nur, wenn der Nutzer es verlangt.
