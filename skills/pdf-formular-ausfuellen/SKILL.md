---
name: pdf-formular-ausfuellen
display-name: PDF-Formular ausfüllen
description: Die Felder in einem PDF-Formular (Antrag, Anmeldung, Vertrag) ausfüllen, ohne das Aussehen zu verändern.
disable-model-invocation: false
---

# PDF-Formular ausfüllen

Nutze diesen Weg, wenn der Nutzer ein PDF mit Formularfeldern hat und du es
ausfüllen sollst.

## Schritte

1. **Felder herausfinden.** Rufe `pdf_info` mit dem PDF auf, zum Beispiel
   `pdf_info(path="Downloads/antrag.pdf")`. Die Ausgabe nennt die Namen der
   Formularfelder. Ohne diese Namen geht es nicht.

2. **Werte sammeln.** Ordne jedem Feldnamen den Wert zu, den der Nutzer nennt.
   Fehlt ein Wert, frag kurz nach, statt zu raten. Für ein Ankreuzfeld nimm
   `ja` oder `nein`. Für eine Auswahlliste nimm genau das Wort, das dort steht.

3. **Ausfüllen.** Rufe `pdf_fill_form` mit Quelle, neuem Ziel und den Werten
   auf, zum Beispiel
   `pdf_fill_form(source="Downloads/antrag.pdf", target="Downloads/antrag-ausgefuellt.pdf", values={"Name": "Max Muster", "Datum": "26.12.2026", "Einverstanden": "ja"})`.

## Regeln

- Das Ziel ist immer eine neue Datei, damit das leere Original erhalten bleibt.
- Die Feldnamen müssen genau so geschrieben sein, wie `pdf_info` sie nennt.
- Nenne dem Nutzer am Ende, welche Felder du mit welchen Werten gefüllt hast,
  und wo die fertige Datei liegt.
- Sage erst dann, dass es fertig ist, wenn das Werkzeug den Pfad bestätigt hat.
