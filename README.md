# dispo-assistent

Dispositionsassistent für einen kleinen Transportbetrieb. Er liest Frachtangebote aus einer Frachtbörse (nur lesend), prüft sie gegen die geplanten Touren der Fahrzeuge und legt passende Zuladungen, Rückfahrten und Anschlusstouren dem Disponenten zur Entscheidung vor, in einer Web-App, auch am Handy. Das System bucht nichts, nimmt nichts an und kontaktiert niemanden: **Die Software findet und bewertet, der Mensch entscheidet.**

> Öffentliche Fassung eines laufenden Projekts. Firmen- und Anbieternamen sind entfernt, Kennzeichen, Touren und Angebote sind erfunden, die Bilder zeigen Testdaten. Die Frachtbörse ist als Mock angebunden, bis ihr Betreiber die echte Schnittstelle freigibt.
>
> Die Bilder und Diagramme zeigen den Entwicklungsstand vom Dezember 2026. Der Code in diesem Repository ist die öffentliche Fassung vom 05.12.2026 (Ende der Stufe 2); was seither dazugekommen ist, steht unter [Stand](#stand).

## So sieht es aus

<table>
  <tr>
    <td width="50%" valign="top"><img src="docs/images/planung-woche.webp" alt="Planung als Zeitleiste: drei Fahrzeuge über eine Woche mit Touren, Lücken und Vorschlägen aus der Frachtbörse, darunter ein Vorschlag auf der Karte mit dem Vergleich vorher und nachher"></td>
    <td width="50%" valign="top"><img src="docs/images/planung-fahrzeug.webp" alt="Planung je Fahrzeug: Suchschalter und Plan mit Stopps und Überschuss der Tour, Karte mit Route und Suchgebieten, Liste der passenden Angebote"></td>
  </tr>
  <tr>
    <td valign="top"><b>Planung, Woche.</b> Eine Zeitleiste für alle Fahrzeuge: Touren, angefragte Aufträge, Puffer, freie Tage und gestrichelt die Vorschläge, die in den Plan passen. Oben zählt die Seite die Lücken der nächsten drei Tage. Ein gewählter Vorschlag erscheint auf der Karte mit seiner Route und dem Vergleich vorher und nachher: Kilometer, davon leer, Fahrzeit, Ankunft und Spielraum je Stopp, geschätzter Überschuss.</td>
    <td valign="top"><b>Planung je Fahrzeug.</b> Oben die Tage des Fahrzeugs, links die Schalter der Suche und der Plan mit Stopps, Ladezeiten, Puffern und dem geschätzten Überschuss der Tour (Frachtpreis minus Sprit und Fahrerkosten). In der Mitte die Karte mit Route und Suchgebieten, rechts die passenden Angebote, sortiert nach geschätztem Überschuss, mit Umweg, Anfahrt und Prüffällen.</td>
  </tr>
</table>

<table>
  <tr>
    <td width="34%" valign="top"><img src="docs/images/fahrer-app.png" alt="Fahrer-App am Handy: Tour des Tages mit erledigtem Beladestopp in Hamburg und dem nächsten Stopp in Köln, Knopf Angekommen"></td>
    <td valign="top"><b>Fahrer-App.</b> Der Fahrer meldet sich am Handy an, tippt zu Schichtbeginn das Kennzeichen ein und sieht nur die Tour des Tages: Stopps mit PLZ und Ort, Zeitfenster, Ladung und Puffer bis zum nächsten Fenster. Er bestätigt „Losgefahren“, „Angekommen“ und „Abgefahren“; ab dann rechnet der Puffer mit den echten Zeiten, und die Disposition sieht den Fortschritt in der Zeitleiste. Keine Preise, keine anderen Fahrzeuge, keine Ortung.</td>
  </tr>
</table>

## So arbeitet er

<p align="center"><img src="docs/diagrams/ablauf.svg" alt="Ablauf in sieben Schritten: Tour anlegen, Lücken erkennen, Angebote abrufen, prüfen, Rangfolge, entscheiden, Fahrer-App; ein fester Auftrag erzeugt neue Lücken" width="860"></p>

Ein Transportbetrieb plant seine Touren täglich über eine Frachtbörse. Nach jedem angenommenen Auftrag wird von Hand nach Rück- und Zuladungen gesucht, damit die Fahrzeuge möglichst wenig leer fahren. Der Dispo-Assistent übernimmt diese Suche:

1. Der Disponent legt eine **Tour** an (per Angebotsnummer oder von Hand).
2. Daraus entstehen **Lücken**: Abschnitte, in denen das Fahrzeug Platz oder Zeit hat, zum Beispiel die Rückfahrt, eine Zuladung unterwegs, die leere Anfahrt oder der Anschluss nach der Tour. Für Fahrzeuge ohne Tour sucht das System an jedem freien Einsatztag im Umkreis des Standorts.
3. Für jede Lücke sucht ein Worker im Takt in der Frachtbörse und prüft jedes Angebot in zwei Stufen: **Korridorfilter** in PostGIS (Abstand zur Routenlinie, Fahrtrichtung), dann **Umweg und Zeitplan** mit echten Routen und Fahrzeiten, dazu **harte Regeln** wie Nutzlast, Lademeter, Aufbau, Ausstattung und Gefahrgut.
4. Fehlt eine entscheidende Angabe, wird das Angebot nicht verworfen, sondern als **Prüffall** gekennzeichnet.
5. Die Treffer stehen nach **geschätztem Überschuss** in einer Rangfolge: Preis minus Kosten je km mal Mehrkilometer.
6. Der Disponent **entscheidet**: „Übernehme ich“ heißt angefragt, „Ablehnen“ mit Grund, „In Tour übernehmen“ mit dem vereinbarten Preis. Ein fester Auftrag verändert die Tour, daraus entstehen neue Lücken und die Anschluss-Suche.
7. Der **Fahrer** sieht seine Tour am Handy und bestätigt die Stopps.

## Stand

Stufe 1 (Fundament und Durchstich), Stufe 2 (Bedienung über die Web-App) und Stufe 3 (Abdeckung, Suche ohne Tour, Planung und Auswertungen) sind abgenommen.

**Seit der öffentlichen Fassung dazugekommen** (noch nicht in diesem Repository)

- **Planung** als Liste und Zeitleiste für alle Fahrzeuge, mit Planungsziel: Jedes Fahrzeug soll drei Tage im Voraus fest verplant sein.
- **Suche ohne Tour** im Umkreis des Standorts und Anschluss-Suche nach jeder festen Tour, sodass sich Touren zu einer Kette planen lassen.
- **Rangfolge nach geschätztem Überschuss** mit Dieselpreis, Verbrauch und Kosten je km; Überschuss je Tour mit Fahrerkosten je Stunde.
- **Karte** an fünf Stellen mit echten Routen und zwei Ansichten: eigene Schemazeichnung und Straßenkarte aus OpenStreetMap-Daten vom eigenen Server.
- **Fahrer-App** (aus Stufe 6 vorgezogen): eigene Konten, nur die Tour des Tages, Bestätigung der Stopps. Sie ist standardmäßig aus und wird erst eingeschaltet, wenn der Datenschutz für Fahrerdaten geklärt ist.
- **Auswertungen** und **Systemprotokoll**: Ausgänge der Treffer, Erlös je km, Überschuss, Anteil Leerkilometer.
- **Eigener Routing-Dienst** (GraphHopper auf dem eigenen Server statt eines gehosteten Dienstes); der Telegram-Bot der Stufe 1 ist entfernt.

**In diesem Repository** (Stand 05.12.2026)

- **Suche und Bewertung:** Lücke „Rückfahrt“ je Haupttour, Suchprofil „Umkreis-Paar“, Worker mit Fälligkeiten in der Datenbank (neustartfest, `FOR UPDATE SKIP LOCKED`), PostGIS-Korridorfilter, Routing mit Cache, harte Regeln, Prüffälle mit Reason Codes, Arbeitszeit und Gesamtgewicht als Ampel, Auswahl der besten N je Fahrzeug.
- **Web-App** (FastAPI, serverseitige Jinja2-Seiten, ohne Build-Schritt):
  - Anmeldung mit Sitzungen, Sperre nach Fehlversuchen und Argon2-Hashes;
  - Dashboard „Übersicht“ mit offenen Angeboten, Abdeckung der nächsten Einsatztage und den Fahrzeugen von heute;
  - „Angebote“ mit Filtern, Prüfung und Kalkulation;
  - „Haupttouren“ mit eigener Kartenzeichnung (ohne fremde Kartenkacheln), Lückenauswahl, Rückfahrt-Wahl und Steuerung („Weiter suchen“, „Voll“, Suche je Lücke abbrechen, „Mehr anzeigen“);
  - „Fahrzeuge“ und „Einstellungen“ (versioniert, mit Vorschau der Folgen) samt Benutzerkonten;
  - Handy-Ansicht für Anmeldung, Übersicht und Angebote.
- **Entscheidungen** laufen über genau einen Anwendungsfall mit Rechteprüfung, Zeilensperre, einmaligem Aktions-Token (doppelter Klick wirkt einmal) und Audit. Ein Angebot, das bei mehreren Fahrzeugen passt, wird nach der Übernahme überall als „vergeben an …“ gesperrt.
- **Daten und Datenschutz:** Angebotsinhalte werden spätestens am Ende des Ladetags gelöscht, übernommene Aufträge bleiben als Archiv. An den Routing-Dienst gehen nur PLZ-Koordinaten. Es gibt keine IP-Adressen in Datenbank oder Anwendungslogs.
- **Sicherheit:** CSRF-Token auf jedem Formular, Content-Security-Policy ohne fremde Quellen, Autoescape aller Angebotstexte. Ein Test liest alle Routen aus der Anwendung und prüft für jede Sitzungspflicht und CSRF-Schutz, auch für Seiten, die später dazukommen.
- **Qualität:** rund 2000 Tests (Unit, Contract und Integration gegen PostgreSQL mit PostGIS), mypy strict, Ruff, import-linter für die Modulgrenzen, 100 % Zweigabdeckung im Fachkern, gitleaks. Ein einziger Prüfbefehl lokal und in CI.

**Was noch fehlt**

- **Stufe 4:** echte Anbindung an die Frachtbörse, nur nach schriftlicher Freigabe durch den Betreiber; Produktion mit TLS, Backups und Restore-Test; Pilotbetrieb.
- **Stufe 5:** voller Deckungsbeitrag mit Kostenprofilen, Maut und Fixkosten.

Einzelheiten: [PROJECT_PLAN.md](docs/PROJECT_PLAN.md).

## Architektur in Kürze

<p align="center"><img src="docs/diagrams/architektur.svg" alt="Architektur: Disponent und Fahrer erreichen über einen Reverse Proxy die Web-App; ein Python-Prozess mit Web-App, Worker und interner API nutzt PostgreSQL mit PostGIS, Kartendaten und einen Routing-Dienst auf dem eigenen Server und liest die Frachtbörse" width="860"></p>

Ein modularer Monolith (Paket `dispo_assistent`): ein Python-Prozess, dessen Rollen Web-App, Worker und interne API sich einzeln abschalten lassen. Der Fachkern (`tours`, `search`, `matching`, `economics`) arbeitet ohne Datenbank, Netz und Uhr; import-linter erzwingt die Grenzen. Alle fachlichen Werte (Grenzwerte, Puffer, Takt) liegen versioniert in der Datenbank und sind in der Web-App änderbar; jede Bewertung speichert die verwendete Version. Mehr in [ARCHITECTURE.md](docs/ARCHITECTURE.md) und [DATA_MODEL.md](docs/DATA_MODEL.md).

**Technik in diesem Repository:** Python 3.12 · FastAPI · Jinja2 · SQLAlchemy 2 (async) · Alembic · PostgreSQL 16 + PostGIS · GeoAlchemy2 · OpenRouteService · python-telegram-bot · Pydantic · Docker Compose · uv · pytest · Ruff · mypy · import-linter · gitleaks · GitHub Actions

**Seither im laufenden Projekt:** GraphHopper als eigener Routing-Dienst, MapLibre GL JS mit einer Protomaps-Karte vom eigenen Server; python-telegram-bot ist entfernt.

Die Diagramme sind mit [Excalidraw](https://excalidraw.com) gezeichnet; die Quelldateien liegen als `.excalidraw` neben den SVGs in [docs/diagrams](docs/diagrams) und lassen sich dort öffnen und bearbeiten.

## Schnell starten

Voraussetzungen: Python 3.12, [uv](https://docs.astral.sh/uv/), Docker, Git und [gitleaks](https://github.com/gitleaks/gitleaks) im PATH.

```powershell
uv sync
uv run pre-commit install
Copy-Item .env.example .env
```

In `.env` mindestens `POSTGRES_PASSWORD` und die beiden Rollenpasswörter eintragen. Telegram bleibt aus (`BOT_ENABLED=false`).

```powershell
docker compose up --build
```

Das startet `db` (PostgreSQL 16 + PostGIS), `migrate` (Alembic, danach Startwerte und Rechtetabelle) und `app`. Lokal ist die Web-App unter http://127.0.0.1:8001 erreichbar, die interne API unter http://127.0.0.1:8000 (`/health`, `/ready`).

Erstes Konto anlegen (das Passwort wird verdeckt abgefragt, nie als Argument übergeben):

```powershell
docker compose exec app python -m dispo_assistent.web.accounts --username admin --display-name "Admin"
```

Testdaten (PLZ-Tabelle aus GeoNames, zwei erfundene Fahrzeuge und zwei Beispieltouren):

```powershell
uv run python -m dispo_assistent.geo.load --download --country DE --source-date 2026-12-01
uv run python -m dispo_assistent.seed
```

Mit `EXCHANGE_PROVIDER=mock` liefert der Mock die erfundenen Angebote aus `fixtures/exchange/` (Szenarien in der README dort); er verschiebt ihre Daten so, dass die Referenzwoche heute beginnt.

## Prüfen

Ein Befehl für alle Prüfungen, lokal wie in CI:

```powershell
uv run python scripts/check.py
```

Er prüft: Lockdatei, Ruff (Lint und Format), mypy strict, Modulgrenzen, Tests mit Abdeckung (gesamt mindestens 85 %, Fachkern 100 % Zweige), Sperrliste der Abhängigkeiten, Compose-Konfiguration und gitleaks. Die Integrationstests brauchen eine eigene Testdatenbank auf dem `db`-Container; einmalig anlegen:

```powershell
docker compose exec db createdb -U dispo_assistent_migrate dispo_assistent_test
```

Vor dem Prüfbefehl die Testdatenbank und die beiden Rollenpasswörter setzen (Werte wie in `.env`):

```powershell
$env:TEST_DATABASE_URL = "postgresql+psycopg://dispo_assistent_migrate:<POSTGRES_PASSWORD>@127.0.0.1:5432/dispo_assistent_test"
```

```powershell
$env:DISPO_ASSISTENT_APP_PASSWORD = "<wie in .env>"; $env:DISPO_ASSISTENT_RO_PASSWORD = "<wie in .env>"
```

Tests rufen OpenRouteService nie auf; sie spielen aufgezeichnete Antworten aus `tests/fixtures/ors/` ab.

## Struktur

```
src/dispo_assistent/   Module nach ARCHITECTURE §4; main.py ist der Einstieg
tests/                 unit · contract · integration (gegen PostGIS)
scripts/check.py       einziger Prüfbefehl
migrations/            Alembic
config/defaults.yaml   Startwerte der Einstellungen (Platzhalter gekennzeichnet)
fixtures/              erfundene Angebote, Fahrzeuge und Touren
docker/  ops/          Image, Deploy-Skript, Server-Compose, Backup (Entwurf)
docs/                  Planung, Architektur, Datenmodell, Sicherheit, Betrieb, Regeln
docs/images/           Bildschirmfotos mit Testdaten
docs/diagrams/         Diagramme als SVG und Excalidraw-Quelldatei
```

## Dokumentation

| Dokument | Inhalt |
|---|---|
| [PROJECT_PLAN.md](docs/PROJECT_PLAN.md) | Zweck, Umfang, Stufen mit Stand, Definition of Done, Abnahmekriterien |
| [ARCHITECTURE.md](docs/ARCHITECTURE.md) | Module, Kernablauf, Lücken, Suchprofile, Filter, Rangfolge, Web-App |
| [DATA_MODEL.md](docs/DATA_MODEL.md) | Tabellen, Einstellungen, Reason Codes, Statusmaschinen, Aufbewahrung |
| [SECURITY_AND_PRIVACY.md](docs/SECURITY_AND_PRIVACY.md) | Bedrohungen, Maßnahmen, Datenschutz, Prüfliste |
| [OPERATIONS.md](docs/OPERATIONS.md) | Server einrichten, Ausrollen, Sicherung |
| [OPEN_QUESTIONS.md](docs/OPEN_QUESTIONS.md) | Offene Fragen, technische Annahmen (I…) und Entscheidungen (J…), auf die der Code verweist |
| [RULES.md](docs/RULES.md) | Dauerhafte Projektregeln |
| [REASON_CODES.md](docs/REASON_CODES.md) | Katalog der Prüf- und Verwerfungsgründe (aus dem Code erzeugt) |
