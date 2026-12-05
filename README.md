# dispo-assistent

Dispositionsassistent für einen kleinen Transportbetrieb. Er liest Frachtangebote aus einer Frachtbörse (nur lesend), prüft sie gegen die geplanten Touren der Fahrzeuge und legt passende Zuladungen und Rückfahrten dem Disponenten zur Entscheidung vor, in einer Web-App, auch am Handy. Das System bucht nichts, nimmt nichts an und kontaktiert niemanden: **Die Software findet und bewertet, der Mensch entscheidet.**

> Öffentliche Fassung eines laufenden Projekts. Firmen- und Anbieternamen sind entfernt, alle Kennzeichen, Orte und Angebote sind erfunden. Die Frachtbörse ist als Mock angebunden, bis ihr Betreiber die echte Schnittstelle freigibt.

## Worum es geht

Ein Transportbetrieb plant seine Touren täglich über eine Frachtbörse. Nach jedem angenommenen Auftrag wird von Hand nach Rück- und Zuladungen gesucht, damit die Fahrzeuge möglichst wenig leer fahren. Der Dispo-Assistent übernimmt diese Suche:

1. Der Disponent legt eine **Haupttour** an (per Angebotsnummer oder Formular).
2. Daraus entstehen **Lücken**: Abschnitte, in denen das Fahrzeug Platz oder Zeit hat, zum Beispiel die Rückfahrt.
3. Für jede Lücke sucht ein Worker im Takt in der Frachtbörse und prüft jedes Angebot in zwei Stufen: **Korridorfilter** in PostGIS (Abstand zur Routenlinie, Fahrtrichtung), dann **Umweg und Zeitplan** mit echten Routen und Fahrzeiten von OpenRouteService, dazu **harte Regeln** wie Nutzlast, Lademeter, Aufbau, Ausstattung und Gefahrgut.
4. Fehlt eine entscheidende Angabe, wird das Angebot nicht verworfen, sondern als **Prüffall** gekennzeichnet.
5. Die besten Treffer erscheinen im **Dashboard**. Der Disponent entscheidet: „Übernehme ich“, „Ablehnen“ (mit Ausschluss und Grund), „In Tour übernehmen“, „Zurückziehen“.

## Ist-Stand (Dezember 2026)

Stufe 1 (Fundament und Durchstich) und Stufe 2 (Bedienung über die Web-App) sind abgenommen; Stufe 3 ist in Arbeit.

**Was heute läuft**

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

- Die echte Anbindung an die Frachtbörse: Bis zur Freigabe durch den Betreiber arbeitet das System mit einem Mock in der Struktur der veröffentlichten Such-Schnittstelle.
- Die Testumgebung auf dem VPS; Deploy-Skript und Betriebsanleitung liegen bereit ([OPERATIONS.md](docs/OPERATIONS.md)).
- Die Inhalte der Stufe 3 (unten).

## Ziel (Soll)

**Stufe 3 – Abdeckung, Suche ohne Haupttour, Übersicht und Planung** (in Arbeit)

- „Übernehme ich“ heißt nur noch „angefragt“; fest wird ein Auftrag erst mit „In Tour übernehmen“ und dem vereinbarten Preis.
- Weitere Lücken: Zuladung unterwegs, leere Anfahrt, Strecke zwischen zwei Aufträgen; Fahrzeit je Abschnitt und Ankunft je Stopp mit einstellbarem Verkehrszuschlag.
- Fahrzeuge ohne Haupttour: automatische Suche im Umkreis des Standorts für jeden freien Einsatztag; nach jeder festen Tour eine Anschluss-Suche, sodass sich Touren zu einer Kette planen lassen.
- Rangfolge nach geschätztem Überschuss: Preis minus Kosten je km mal Mehrkilometer, mit Dieselpreis, Verbrauch und sonstigen Kosten als Einstellungen. Leerfahrten werden so klein wie möglich gehalten.
- Neue Seiten: Planung (Liste und Zeitleiste), Fahrzeug-Übersicht, Systemprotokoll, Auswertungen (Ausgänge der Treffer, Erlös je km, Überschuss, Anteil Leerkilometer).
- Karte an fünf Stellen mit echten Routen und eine zweite Ansicht mit Straßen aus OpenStreetMap-Daten vom eigenen Server.

**Danach**

- **Stufe 4:** echte Anbindung an die Frachtbörse, nur nach schriftlicher Freigabe; Produktion mit TLS, Backups und Restore-Test; Pilotbetrieb.
- **Stufe 5:** voller Deckungsbeitrag mit Kostenprofilen, Fahrerkosten und Maut.
- **Stufe 6:** Fahrer-Zugänge, jeder Fahrer sieht nur seine eigene Tour.

Einzelheiten: [PROJECT_PLAN.md](docs/PROJECT_PLAN.md).

## Architektur in Kürze

```
Browser ──HTTPS──> Reverse Proxy ──> app (ein Python-Prozess, Rollen einzeln abschaltbar)
                                       ├── Web-App      FastAPI + Jinja2, eigener Port
                                       ├── Worker       Suchtakt, Löschjob, Hintergrundjobs
                                       ├── interne API  /health, /ready (nur lokal)
                                       └── Telegram-Bot Stufe 1, seit Stufe 2 abgeschaltet
                                            │
                     PostgreSQL 16 + PostGIS ┘     Frachtbörse (Mock) · OpenRouteService
```

Ein modularer Monolith (Paket `dispo_assistent`). Der Fachkern (`tours`, `search`, `matching`, `economics`) arbeitet ohne Datenbank, Netz und Uhr; import-linter erzwingt die Grenzen. Alle fachlichen Werte (Grenzwerte, Puffer, Takt) liegen versioniert in der Datenbank und sind in der Web-App änderbar; jede Bewertung speichert die verwendete Version. Mehr in [ARCHITECTURE.md](docs/ARCHITECTURE.md) und [DATA_MODEL.md](docs/DATA_MODEL.md).

**Technik:** Python 3.12 · FastAPI · Jinja2 · SQLAlchemy 2 (async) · Alembic · PostgreSQL 16 + PostGIS · GeoAlchemy2 · OpenRouteService · python-telegram-bot · Pydantic · Docker Compose · uv · pytest · Ruff · mypy · import-linter · gitleaks · GitHub Actions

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
