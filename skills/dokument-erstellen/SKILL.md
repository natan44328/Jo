---
name: dokument-erstellen
display-name: Dokument erstellen und umwandeln
description: Ein Word-, LibreOffice-, Tabellen- oder PDF-Dokument neu schreiben oder eine vorhandene Datei in ein anderes Format (zum Beispiel PDF) umwandeln.
disable-model-invocation: false
---

# Dokument erstellen und umwandeln

Nutze diesen Weg, wenn der Nutzer einen Brief, eine Tabelle, eine Einladung
oder ein PDF erstellen will, oder eine Datei in ein anderes Format bringen will.

## Neues Dokument schreiben

Rufe `create_document` mit einem Zielnamen und dem Inhalt auf.

- **Text-Dokumente** (`.odt`, `.docx`, `.pdf`): `content` ist einfacher Text
  oder HTML. Für Überschriften und Fettes kannst du HTML nehmen, zum Beispiel
  `<h1>Titel</h1><p>Erster Absatz.</p>`.
- **Tabellen** (`.ods`, `.xlsx`): `content` ist CSV, also Zeilen mit Werten
  durch Komma oder Semikolon getrennt. Die erste Zeile sind die Spaltennamen.

Beispiel:
`create_document(path="Desktop/einladung.docx", content="<h1>Einladung</h1><p>Komm zur Feier am Samstag.</p>")`

## Vorhandene Datei umwandeln

Rufe `convert_file` mit Quelle und Ziel auf. Das Ziel ist ein Dateiname mit
Endung, zum Beispiel `x.pdf`.

- Dokument oder Tabelle in PDF: `convert_file(source="Dokumente/brief.docx", target="Dokumente/brief.pdf")`
- PDF in Word oder LibreOffice: Ziel `.docx` oder `.odt`.
- Foto in PDF oder Dokument: Ziel `.pdf`, `.odt`, `.docx` oder ein anderes
  Bildformat.

## Pfade und Regeln

- Schreibe `Desktop/datei.odt` oder `Documents/datei.odt`, nie den ganzen Pfad
  `C:/Users/...`. Ohne Ordner landet die Datei im Ordner `LM-Dateien`.
- Vorhandene Dateien werden nicht überschrieben. Setze `overwrite=true` erst,
  wenn der Nutzer es erlaubt; die alte Fassung bleibt dann als `(alt 1)`
  erhalten.
- Sage erst dann, dass die Datei fertig ist, wenn das Werkzeug den Pfad
  bestätigt hat. Erfinde nie einen Pfad.
