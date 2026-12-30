# Architektur, Betrieb und Grenzen

Stand: 0.14.0. Änderungen je Version stehen im [CHANGELOG](../CHANGELOG.md).

## Aufbau

```text
Browser :8777 → privacy-frontend
               ├─ normale Oberfläche, Downloads, Uploads, WebSockets → PaperlessNGX :8000
               └─ KI-Prüfung und Dokumentänderungen → privacy-gateway
                                                     ├─ Paperless REST API v10
                                                     └─ paperless-privacy-bridge → nur nach Textfreigabe → Claude
```

Die drei Erweiterungscontainer bilden ein eigenes Compose-Projekt (`project`). Paperless läuft mit dem unveränderten Original-Image im eigenen Stack. Ein Containerwechsel von Paperless überschreibt weder Erweiterungscode noch Datenschutzprofil oder Journal.

- Das Backend hat keine Host-Portfreigabe; Port 8777 gehört `privacy-frontend`. Frontend und Gateway lösen das Backend dynamisch über den Docker-Namen auf.
- Interne Abfragen verwenden den Hostnamen `localhost`, damit `PAPERLESS_ALLOWED_HOSTS` sie nicht abweist.
- KI-Endpunkte fallen bei Fehlern nicht auf den ungeprüften Klassifikator von Paperless zurück.
- Fällt Bridge oder Gateway aus, können auch gewöhnliche Dokumentänderungen hängen bleiben.

## Verhältnis zur KI in Paperless

Claude hängt nicht am KI-Schalter von Paperless (**Konfiguration**, `/config`).

| KI in Paperless | Vorschläge mit Claude | Chat und KI-Suchindex |
|---|---|---|
| aus | verfügbar | aus, Chat-Symbol ausgeblendet |
| an | verfügbar | nach Paperless-Einstellung, **ohne** Maskierung durch die Bridge |

Das Gateway meldet nur der Browser-Oberfläche „KI an“, weil der Editor sonst keine Vorschläge anbietet. Der gespeicherte Schalter bleibt unverändert. Der Workflow-Editor bietet die Aktion für KI-Vorschläge deshalb weiterhin an; bei ausgeschalteter KI führt Paperless sie nicht aus.

## Einstellungen

Paperless-Administratoren öffnen die Seite **Privacy Bridge** über die Seitenleiste (`/config#privacy-bridge`). Sie zeigt den Stand je Thema; private Angaben werden erst beim Bearbeiten geladen. Neben Anthropic-Schlüssel, Personen und Maskierungsregeln gibt es diese Werte:

| Einstellung | Standard | Wirkung |
|---|---|---|
| Höchstzahl an Anfragen in 24 Stunden | 50 | Weitere Anfragen werden vor dem Senden abgelehnt. Gezählt wird jeder begonnene Aufruf. |
| Rückfrage bei offenen Hinweisen | an | **Senden** braucht einen zweiten Klick, solange gelbe Hinweise offen sind. |
| Modell | Claude Haiku 5.5 | Sonnet 5.6 und Opus 5.6 denken vor der Antwort nach, brauchen länger und kosten deutlich mehr. Opus 5.6 verlangt 30 Tage Datenspeicherung bei Anthropic. |
| Prompt | mitgelieferte Vorgabe | Bestimmt Titel, Tags, Dokumenttyp, Korrespondent und Datum. Höchstens 4.000 Zeichen. |
| Eingangs-Tag | Tag der Baseline, sonst keines | Neue Dokumente mit diesem Tag werden lokal vorbereitet. |

Vor dem Prompt steht immer ein fester Teil gegen Anweisungen im Dokument und für das Antwortformat. Ein eigener Prompt wird abgelehnt, wenn er Angaben aus „Personen“, eigene Maskierungsregeln, Adressen, Kontaktdaten oder Nummern enthält; reine Feldnamen wie „Kundennummer“ sind erlaubt; geprüft wird beim Speichern und vor jedem Senden. Eine Freigabe gilt nur für das angezeigte Modell und den damaligen Prompt. Ein neu gewähltes Modell fragt die Bridge vorab ohne Dokumentdaten bei Anthropic ab.

Die Werte liegen in der Zustandsdatenbank. Personen und Regeln sind dort für jeden Paperless-Administrator lesbar und gehen ohne HTTPS unverschlüsselt durch das Netz. Die Freigaben für Cloud und Schreiben lassen sich dort nur ansehen; geändert werden sie allein in der Serverkonfiguration.

## Datenschutz

**Nur Seite 1.** Die Bridge lädt die PDF-Fassung lokal aus Paperless und liest ausschließlich die erste Seite, ohne spätere Seiten oder PDF-Metadaten. Es gibt keinen Rückfall auf den Gesamttext. Ohne lesbaren Text auf Seite 1, bei anderen Formaten, Verschlüsselung oder Überschreitung der Grenzen (32 MB, 50.000 Zeichen, 15 Sekunden) bleibt der Versand gesperrt. Die PDF-Datei selbst wird nie übertragen. Der Gesamttext wird nur lokal gehasht, um Änderungen am Dokument zu erkennen.

**Maskierung.** Profilangaben, dauerhafte Regeln und allgemeine Muster (Anschriften, Telefonnummern, Kundennummern und Ähnliches) werden durch `[PRIVATE]` ersetzt. Die Muster sind unvollständig; die manuelle Prüfung bleibt erforderlich.

**Original im Prüfdialog.** Der Browser lädt dieselbe PDF-Fassung wie die Bridge mit den Rechten des angemeldeten Nutzers direkt aus Paperless und zeichnet Seite 1 mit dem mitgelieferten PDF.js (`native/original.mjs`, `native/pdfjs/`). Es gibt keinen Abruf aus dem Internet, und das Bild wird nie gesendet. Das Markieren im Bild wählt nur die passende Stelle im Text aus; maßgeblich bleibt der Text. Als maskiert gilt ein Wort im Bild nur, wenn es sicher nicht mehr im Text steht, sonst ist es grau umrandet. Lässt sich das Original nicht anzeigen, bleibt die Prüfung im Text möglich.

**Profil.** Es enthält eine bis sechs Personen mit eindeutiger Kennung aus Kleinbuchstaben, Ziffern und Bindestrich. Eine Freigabe setzt voraus, dass für jede Person Werte eingetragen und alle Kategorien geprüft sind. Personen werden auf dieser Seite verwaltet. Nach einer Änderung müssen offene Vorschläge neu begonnen werden.

**Dauerhafte Regeln.** Paperless-Administratoren speichern sie im Prüfdialog (2–500 Zeichen, höchstens 200 Regeln). Sie gelten wörtlich, ohne Beachtung von Groß-/Kleinschreibung und mit flexiblen Leerzeichen, für alle künftigen Prüfungen. Verwaltet werden sie auf der Seite **Privacy Bridge**.

**Freigabe.** Erst **Geprüften Text senden** löst einen kostenpflichtigen Aufruf aus. Der Server lässt nur Kürzungen und `[PRIVATE]` zu, keine ergänzten oder umgestellten Wörter. Freigaben sind einmalig, an den Benutzer gebunden und zehn Minuten gültig. Unklare Vorgänge werden nie automatisch wiederholt; **Neu beginnen** ist eine bewusste Entscheidung.

**Gespeicherter Text.** Nach bestätigter Übernahme löscht die Bridge den maskierten Text. Journal, Status, Prüfsummen und übernommene Vorschläge bleiben. Offene und unklare Vorgänge behalten ihren Text, ebenso ältere Sicherungen.

## Rechte und Speichern

- Der angemeldete Benutzer und der technische Nutzer `paperless-ai` müssen das Dokument anzeigen und bearbeiten dürfen. Änderungen verlangen gültige Sitzung und CSRF-Schutz; fremde Ursprünge werden abgewiesen.
- **Vorschlagen** funktioniert für jedes Dokument, unabhängig von ID, Alter und Tags. Der Hintergrundabruf bereitet nur neue Dokumente mit dem gewählten Eingangs-Tag lokal vor und lässt den Altbestand der Baseline aus.
- Die KI darf nur Titel, Tags, Korrespondent, Dokumenttyp und Ausstellungsdatum vorschlagen. Neue Korrespondenten werden nie automatisch angelegt.
- Metadaten und Tags werden in zwei getrennten API-Schritten gespeichert, weitere manuelle Änderungen danach in einem eigenen Schritt. Es gibt keine gemeinsame Transaktion. Bei Teilfehlern den tatsächlichen Dokumentstand prüfen und dasselbe Dokument nicht parallel bearbeiten.
- Tags werden nur ergänzt. Entfernungen durch bekannte bestehende Workflows sind erlaubt, Das Eingangs-Tag darf dabei nicht verschwinden. Andere unerwartete Änderungen sperren den Vorgang.

## Anthropic-Schlüssel

Paperless-Administratoren verwalten ihn auf der Seite **Privacy Bridge**; er gilt ohne Neustart. Benötigt wird ein API-Schlüssel für genau einen Arbeitsbereich. Vor dem Speichern fragt die Bridge bei Anthropic nur Angaben zum Modell ab, ohne Dokumentdaten und ohne Kosten.

Der Schlüssel liegt unverschlüsselt in `state/anthropic_api_key` (Rechte 0600) und damit auch in Sicherungen. Er hat Vorrang vor `secrets/anthropic_api_key`, das nach dem Entfernen wieder gilt. Das Eingabefeld bleibt absichtlich leer und zeigt nur die letzten vier Zeichen. Über `http://` geht der Schlüssel beim Speichern lesbar durch das eigene Netz: nur im vertrauenswürdigen Heimnetz verwenden oder HTTPS einrichten.

## Container

Nur die Bridge erhält den Anthropic-Schlüssel, kein laufender Erweiterungscontainer den Docker-Socket. Schreibgeschützte Dateisysteme, entfernte Linux-Capabilities und Ressourcenlimits begrenzen die Container. Das gemeinsame Docker-Netz ist keine ausgehende Firewall.

## Paperless aktualisieren

1. Datenbank, Paperless-Verzeichnisse und `paperless-ai/{state,config,secrets}` sichern.
2. Den Paperless-Stack wie gewohnt aktualisieren. Seine Ports müssen `ports: []` bleiben; `8777:8000` nicht wieder eintragen.
3. Anmelden, ein Dokument öffnen und prüfen, dass **Vorschlagen** die Textprüfung zeigt. Dafür muss nichts gesendet werden.

Größere Paperless-Versionen können Oberfläche oder API ändern und eine Anpassung von Gateway oder Browser-Skript erfordern.

## Erweiterung aktualisieren

`gateway/upgrade_nas.py` ersetzt nur die drei Erweiterungscontainer. Es läuft ausschließlich aus dem vorbereiteten Verzeichnis `extension-v<Version>-candidate` und erwartet Version 0.13.1.

```sh
cd /volume1/docker/paperless-ai/extension-v0.14.0-candidate
sudo docker build --pull=false -t paperless-privacy-bridge:0.14.0 .
sudo docker build --pull=false -t paperless-privacy-gateway:0.14.0 -f gateway/Dockerfile .
sudo docker build --pull=false -t paperless-privacy-frontend:0.14.0 -f gateway/Frontend.Dockerfile .
sudo python3 gateway/upgrade_nas.py --check
sudo python3 gateway/upgrade_nas.py
```

`--check` prüft nur. `--from-0.14.0` erlaubt eine Neuinstallation desselben Stands. Das Skript sichert Zustand und Code nach `extension-deploy-backups/`, übernimmt die Live-Einstellungen und Secret-Mounts und vergleicht den Datenstand. Danach Paperless im Browser einmal neu laden.

- Die laufende Bridge nie allein mit dem Compose-Grundgerüst neu anlegen: Es ist Dry-Run und enthält die private Live-Konfiguration nicht.
- Die Baseline niemals neu erzeugen, um eine Sperre zu umgehen.
- Kein Downgrade auf Versionen vor 0.8.0: Sie würden wieder den Gesamttext zulassen.
- `upgrade-nas.sh` und die Installer in `native/` sind historisch und kein Wartungsweg.

## Sicherung und Rückkehr

Die Sicherungen von Umstellung (`gateway-deploy-backups/`) und Updates (`extension-deploy-backups/`) enthalten private Daten und liegen auf demselben Speicher. Sie schützen nicht vor einem Ausfall des NAS und gehören nicht in Git.

`gateway/rollback_nas.py` gilt nur für die erste Umstellung auf die getrennten Container, `--check` prüft ohne Änderung. Nach einem späteren Backendwechsel verweigert es die Rückkehr. Einen alten Paperless-Container nie an eine bereits migrierte Datenbank hängen.
