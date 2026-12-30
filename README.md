# Paperless Privacy Bridge 0.14.0

Lokale Datenschutzprüfung und manuell freigegebene KI-Vorschläge für Paperless-ngx. Die KI-Erweiterung läuft außerhalb des Paperless-Containers; ein normaler Backend-Containerwechsel überschreibt ihren Code nicht.

[Architektur, Betrieb und Grenzen](docs/ARCHITEKTUR.md) · [Änderungen je Version](CHANGELOG.md)

## Ablauf

1. Ein beliebiges berechtigtes Dokument im vorhandenen Paperless-Editor öffnen und **Vorschlagen** wählen.
2. Den ausschließlich aus Seite 1 gewonnenen, lokal maskierten Text neben dem Original vollständig prüfen und verbliebene persönliche Angaben entfernen. Erst die ausdrückliche Textfreigabe erlaubt einen Claude-Aufruf.
3. Vorschläge für Titel, Tags, Dokumenttyp, Korrespondent und Ausstellungsdatum prüfen und auswählen.
4. Die gewählten Änderungen im Editor prüfen und mit dem normalen Speichern-Knopf übernehmen. Eigentümer bleiben erhalten; bestehende ausdrücklich bekannte Workflow-Tag-Entfernungen bleiben berücksichtigt.

Originaldateien werden nicht an Claude übertragen. Maskierung kann Restdaten übersehen; die manuelle Prüfung bleibt erforderlich. Die Baseline schließt Altbestand aus dem Hintergrundabruf aus; ein bewusster Einzelaufruf darf ihn unabhängig von der Dokument-ID gesondert zur lokalen Textprüfung öffnen. Das persistente Journal verhindert automatische Wiederholungen unklarer Cloud- oder Schreibvorgänge.

Eingestellt wird alles auf der Seite **Privacy Bridge** in der Seitenleiste von Paperless (nur Administratoren): Schlüssel, Personen, Maskierungsregeln, Höchstzahl an Anfragen und Eingangs-Tag.

## Projektstand und Installation

Dieses Repository enthält den für eine bestehende NAS-Installation geprüften Programmstand. Es enthält keine echten Datenschutzprofile, API-Schlüssel, Dokumente, Datenbanken, Aktivierungsdateien oder privaten Installationsberichte.

**Das Compose-Grundgerüst ist Dry-Run:** Cloud und Paperless-Schreiben sind ausgeschaltet. Eine vorhandene Aktivierung wird ausschließlich aus der separaten privaten NAS-Konfiguration geladen. Eine GitHub-Veröffentlichung aktiviert keine Cloud-Funktion.

Die eigenständigen Container sind `paperless-privacy-bridge`, `privacy-gateway` und `privacy-frontend`. Das Backend verwendet das unveränderte Paperless-Original-Image. Architektur, Update-Schritte und Sicherung stehen in [docs/ARCHITEKTUR.md](docs/ARCHITEKTUR.md).

Die mitgelieferten Compose-Dateien und Migrationsskripte sind auf die getestete Installation abgestimmt. Dazu gehören NAS-Verzeichnisse, Docker-Netz, freigegebene Browser-Adressen und strikte Prüfungen der bisherigen Image-Versionen. Die freigegebenen Browser-Adressen stehen als `PUBLIC_ORIGINS` in einer lokalen `.env` neben `compose.yaml`, kommagetrennt und nicht in Git, zum Beispiel `PUBLIC_ORIGINS=http://<NAS-Adresse>:8777,http://localhost:8777`. Abweichende Pfade und Netze lassen sich dort mit `BRIDGE_DATA` und `PAPERLESS_NETWORK` setzen; der Paperless-Container muss im Docker-Netz unter `PaperlessNGX` erreichbar sein. Vor Verwendung auf einem anderen System müssen diese Einstellungen sowie die einmalige Baseline kontrolliert eingerichtet werden. Die bestehende Baseline niemals neu initialisieren, um eine Sperre zu umgehen. Das Datenschutzprofil-Beispiel ist absichtlich unvollständig und blockiert Cloud-Freigaben.

Eine bestehende Live-Bridge nicht mit dem gesperrten Grundgerüst allein neu erzeugen. Die private Live-Konfiguration bleibt auf dem NAS. Die historischen Installer in `native/` sind kein allgemeiner Upgrade-Weg; für den bestehenden Stand gelten die Schritte in [docs/ARCHITEKTUR.md](docs/ARCHITEKTUR.md#erweiterung-aktualisieren).

## Aufbau

- `bridge.py`, `pipeline.py`, `live.py`, `native_backend.py`: Maskierung, Zustand, Freigaben und Provider-Anbindung.
- `gateway/`: unabhängiger REST-Adapter, vorgeschaltete Oberfläche sowie gesicherte NAS-Umstellung und Rückkehr.
- `native/`: Browser-Skript und historische native Integration für Tests und Nachvollziehbarkeit.
- `config/privacy.example.json`: leeres, gesperrtes Profil-Beispiel.
- `tests/`: synthetische Tests ohne Produktionszugang.

## Tests

```sh
python3 -m pip install --require-hashes -r requirements.txt
python3 -m unittest discover -s tests -q
node --test tests/native_flow.test.mjs tests/original_page.test.mjs
```

253 Python-Tests und 64 JavaScript-Tests wurden für diesen Stand ausgeführt. Der Prüfdialog wurde mit künstlichen Daten auf einer nachgebildeten Seite in Chrome geprüft, die Einstellungsseite in Chrome innerhalb der echten Oberfläche von Paperless 3.4.2. Für 0.9.2 wurde der echte Editor mit künstlichen Daten und simuliertem KI-Dienst einschließlich Speicherung und Backend-Containerersatz unter Paperless 3.4.2 geprüft. Das ist kein Test eines unbekannten zukünftigen Releases.

## Grenzen

Änderungen der Paperless-API oder Oberfläche können Wartung erfordern. Die REST-Speicherung von Metadaten und das Ergänzen von Tags sind getrennte Schritte und besitzen keine gemeinsame Transaktion mit dem lokalen Journal. Teilfehler werden gesperrt und nicht automatisch erneut geschrieben; den tatsächlichen Dokumentstand prüfen. Dasselbe Dokument während der Freigabe nicht parallel bearbeiten.

Dieses Repository enthält nur den Programmstand. Die privaten NAS-Daten benötigen ein separates, geschütztes Backup.

## Lizenz

[GNU General Public License, Version 3](LICENSE). Ohne Gewährleistung.
