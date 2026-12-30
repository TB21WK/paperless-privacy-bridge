# Changelog

Technik, Betrieb und Grenzen beschreibt [docs/ARCHITEKTUR.md](docs/ARCHITEKTUR.md).

## Unveröffentlicht
- Eigene Seite **Privacy Bridge** in Paperless für Schlüssel, Personen, Maskierungsregeln und Sicherheitswerte: eine Zeile je Thema, die sich zum Bearbeiten öffnet. Eine Bestätigung je Person genügt.
- Modell wählbar: Claude Haiku 5.5 (Standard), Sonnet 5.6 oder Opus 5.6. Der Prüfdialog nennt das gewählte Modell.
- Prompt änderbar. Ein fester Schutzteil bleibt; private Angaben im Prompt werden abgelehnt, die Meldung nennt die betroffene Stelle.
- Eine offene Freigabe verfällt, wenn Modell oder Prompt geändert werden. Für bereits vorgeschlagene Dokumente wird dann ein neuer Vorschlag angeboten.
- Prüfdialog vereinfacht: Eine Leiste über dem Text zeigt nur die gerade passenden Knöpfe. Gelbe Stellen lassen sich einzeln durchgehen oder mit **Alle maskieren** auf einmal erledigen.
- Der Prüfdialog zeigt Seite 1 des Originals neben dem Text. Wörter lassen sich dort durch Klicken oder Ziehen markieren und maskieren; maskierte und gelbe Stellen sind im Bild sichtbar. Das Bild bleibt im Browser, an Claude geht weiterhin nur der Text.
- Offene gelbe Stellen müssen vor dem Senden bewusst bestätigt werden.
- Einstellbare Höchstzahl an Claude-Anfragen in 24 Stunden (Standard 50).
- Eingangs-Tag frei wählbar statt fest vorgegeben; die Erstaufnahme verlangt kein bestimmtes Dokument mehr.
- Fehlt dem technischen Nutzer das Recht am Dokument, nennt die Meldung ihn statt der eigenen Anmeldung.
- Datenverzeichnis und Docker-Netz in den Compose-Dateien über `BRIDGE_DATA` und `PAPERLESS_NETWORK` einstellbar.

## 0.13.1
- Personen stehen im Datenschutzprofil statt fest im Programm (eine bis sechs). Bestehende Profile gelten weiter.

## 0.13.0
- Vorschläge mit Claude hängen nicht mehr am KI-Schalter von Paperless; dessen eigene KI lässt sich ausschalten.
- Das Schlüsselfeld zeigt, dass ein Schlüssel hinterlegt ist, samt den letzten vier Zeichen.

## 0.12.1
- Legende für die Farben im Prüfdialog.

## 0.12.0
- **Vorschlagen** für alle Dokumente statt erst ab ID 660, auch erneut nach einer Übernahme.
- Bessere Maskierung von Adressen, Telefon- und Kundennummern sowie kurzen Namen; neuer Knopf **Alle Hinweise maskieren**.
- Speichern wartet nicht mehr auf Hintergrundabruf oder laufende Anfragen.
- Maskierte Texte werden nach bestätigter Übernahme gelöscht, beim ersten Start auch rückwirkend und endgültig.
- Funktioniert mit gesetztem `PAPERLESS_ALLOWED_HOSTS`.

## 0.11.1
- Unbestätigte oder unklare Vorgänge lassen sich mit **Neu beginnen** bewusst zurücksetzen.

## 0.11.0
- Anthropic-Schlüssel in Paperless unter **Konfiguration** eintragen, ersetzen und entfernen.

## 0.10.0
- Überarbeiteter Prüfdialog mit einmaligem Maskieren, Hinweisen auf auffällige Stellen, Zurücksetzen und Erneuern der Prüfung.
- Ergänzte oder veränderte Wörter werden schon vor dem Senden gemeldet.

## 0.9.2
- KI-Vorschläge und manuelle Änderungen lassen sich gemeinsam speichern (vorher HTTP 400).

## 0.9.1
- Lange ältere Entwürfe werden vor der Größenprüfung auf Seite 1 umgestellt (vorher HTTP 503).

## 0.9.0
- Textfreigabe ohne zusätzliche Checkbox.
- Ältere Dokumente ab ID 660 einzeln prüfbar.

## 0.8.0
- Nur noch Seite 1 der PDF-Datei wird verwendet, nie der Gesamttext.
- Speichern über den normalen Paperless-Knopf, ohne Zusatzfenster.
- Titelvorschläge ohne Namen des Absenders.

## 0.7.0
- Markierte Textstellen dauerhaft lokal maskieren und Regeln verwalten.
- Neue Korrespondentennamen erscheinen als Hinweis am Feld.

## 0.6.0
- Erweiterung läuft in drei eigenen Containern; Paperless verwendet wieder das unveränderte Original-Image.
