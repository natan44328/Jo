---
name: programme-und-fenster-steuern
display-name: Programme und Fenster steuern
description: Ein Programm oder eine Webseite öffnen oder schließen, etwas anklicken oder tippen, scrollen, oder Lautstärke, Helligkeit, WLAN, Bluetooth und den dunklen Modus einstellen.
disable-model-invocation: false
---

# Programme und Fenster steuern

Für alles hier reicht ein einziges Werkzeug: `run_command`. Du übergibst ihm
einen Befehl aus der Liste unten als Text, zum Beispiel
`run_command(command="Set-Volume 50")`. Diese Befehle gibt es wirklich und sie
funktionieren auf diesem PC. **Behaupte nie, dass etwas davon nicht geht** -
wenn ein Aufruf scheitert, lies die Fehlermeldung und versuche es mit den
Angaben darin noch einmal, statt aufzugeben.

## Programm oder Webseite öffnen und schließen

- Öffnen: `Open-App 'Name'`, zum Beispiel `Open-App 'Firefox'` oder
  `Open-App 'youtube'` (bekannte Seiten wie YouTube, Google, Gmail gehen auch
  über den Namen).
- Schließen: `Close-App 'Name'`, zum Beispiel `Close-App 'Firefox'`. Das
  schließt das Fenster, dessen Programm oder Titel zum Namen passt.
- Programm installieren/deinstallieren: `Install-App 'Name'` bzw.
  `Uninstall-App 'Name'`. Der Nutzer wird dabei noch einmal gefragt.

## In einem Fenster klicken, tippen, scrollen

Diese Befehle wirken immer auf das zuletzt geöffnete oder genannte Fenster.
Mit `-In 'Name'` sagst du, in welchem Fenster, sonst nimmt der PC das zuletzt
aktive.

- Klicken: `Click-On 'Beschriftung'`, zum Beispiel `Click-On 'Suchfeld'` oder
  `Click-On 'Speichern' -In 'Word'`. Für einen Doppelklick oder Rechtsklick:
  `-Double` bzw. `-Right`.
- Text schreiben: `Type-Text 'Hallo'` oder `Type-Text 'Hallo' -In 'Notepad'`.
  Vorher muss ein Textfeld angeklickt sein.
- Taste drücken: `Press-Key 'enter'`. Mehrere Tasten zusammen:
  `Press-Key 'strg+s'`.
- Scrollen: `Scroll-To 'runter'` (auch `hoch`, `ganz runter`, `ganz hoch`).
- Welche Knöpfe es im Fenster gibt, wenn du unsicher bist, was anklickbar ist:
  `Show-Buttons`.

Bei Käufen, Löschen, Bestellen, Installieren, Abmelden und ähnlichem fragt der
PC den Nutzer automatisch noch einmal nach, bevor wirklich geklickt wird. Das
ist so gewollt - erkläre es dem Nutzer, statt es zu umgehen.

## Lautstärke, Helligkeit, WLAN, Bluetooth, dunkler Modus

- Lautstärke: `Set-Volume 50` (Zahl von 0 bis 100), oder `Set-Volume an`,
  `Set-Volume aus`, `Set-Volume lauter`, `Set-Volume leiser`.
- Helligkeit: `Set-Brightness 70` (Zahl von 0 bis 100).
- Dunkler Modus: `Set-DarkMode an` oder `Set-DarkMode aus`.
- WLAN: `Set-Wlan an` oder `Set-Wlan aus`.
- Bluetooth: `Set-Bluetooth an` oder `Set-Bluetooth aus`.
- PC sperren: `Lock-PC`.

## Aufräumen

- Lose Dateien in einem Ordner nach Art einsortieren (Bilder, Dokumente, ...):
  `Sort-Folder -Path Desktop` (oder ein anderer Ordner).
- Die letzte Sortierung rückgängig machen: `Undo-Sort`.

## Regeln

- Gib jeden Befehl genau so ein wie oben, mit den geraden Anführungszeichen.
- Ändert ein Befehl etwas sichtbar (klicken, schreiben, schließen, Lautstärke,
  WLAN, Bluetooth, Aufräumen), nimm `run_command` ganz normal - die Bestätigung
  bei riskanten Schritten übernimmt der PC selbst.
- Sage erst dann, dass etwas erledigt ist, wenn die Antwort des Werkzeugs es
  bestätigt. Erfinde kein Ergebnis.
- Scheitert ein Versuch zweimal auf die gleiche Art, wiederhole ihn nicht
  weiter, sondern frage den Nutzer.
