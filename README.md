# dispo-assistent

A dispatch assistant for a small trucking company. It reads freight offers from a freight exchange (read-only), checks them against the vehicles' planned tours and presents suitable part loads, return loads and follow-up tours to the dispatcher for a decision, in a web app that also works on the phone. The system books nothing, accepts nothing and contacts no one: **the software finds and rates, the human decides.**

> Public version of an ongoing project. Company and provider names are removed; license plates, tours and offers are made up, and the screenshots show test data. The freight exchange is connected as a mock until its operator approves the real interface.
>
> The screenshots and diagrams show the state of development in December 2026. The code in this repository is the public version of 2026-12-05 (end of stage 2); what has been added since is listed under [Status](#status).
>
> The user interface and the detailed documents in `docs/` are in German.

## What it looks like

<table>
  <tr>
    <td width="50%" valign="top"><img src="docs/images/planung-woche.webp" alt="Planning as a timeline: three vehicles over one week with tours, gaps and suggestions from the freight exchange, below one suggestion on the map with a before and after comparison"></td>
    <td width="50%" valign="top"><img src="docs/images/planung-fahrzeug.webp" alt="Planning per vehicle: search switches and plan with stops and surplus of the tour, map with route and search areas, list of matching offers"></td>
  </tr>
  <tr>
    <td valign="top"><b>Planning, week.</b> One timeline for all vehicles: tours, requested orders, buffers, free days and, dashed, the suggestions that fit into the plan. At the top the page counts the gaps of the next three days. A selected suggestion appears on the map with its route and a before and after comparison: kilometers, of which empty, driving time, arrival and slack per stop, estimated surplus.</td>
    <td valign="top"><b>Planning per vehicle.</b> At the top the vehicle's days; on the left the search switches and the plan with stops, loading times, buffers and the estimated surplus of the tour (freight price minus fuel and driver costs). In the middle the map with route and search areas; on the right the matching offers, sorted by estimated surplus, with detour, approach and review cases.</td>
  </tr>
</table>

<table>
  <tr>
    <td width="34%" valign="top"><img src="docs/images/fahrer-app.png" alt="Driver app on the phone: today's tour with a completed loading stop in Hamburg and the next stop in Cologne, button Arrived"></td>
    <td valign="top"><b>Driver app.</b> The driver signs in on the phone, enters the license plate at the start of the shift and only sees today's tour: stops with postcode and town, time windows, load and the buffer until the next window. The driver confirms "Departed", "Arrived" and "Left"; from then on the buffer uses the real times, and dispatch sees the progress in the timeline. No prices, no other vehicles, no tracking.</td>
  </tr>
</table>

## How it works

<p align="center"><img src="docs/diagrams/ablauf.svg" alt="Flow in seven steps: create tour, detect gaps, fetch offers, check, rank, decide, driver app; a confirmed order creates new gaps" width="860"></p>

A trucking company plans its tours every day through a freight exchange. After every accepted order, someone searches by hand for return loads and part loads so that the trucks run empty as little as possible. The dispatch assistant takes over this search:

1. The dispatcher creates a **tour** (by offer number or by hand).
2. This produces **gaps**: sections where the vehicle has space or time, for example the return trip, a part load on the way, the empty approach or the follow-up after the tour. For vehicles without a tour, the system searches around the home base on every free working day.
3. For each gap a worker regularly searches the freight exchange and checks every offer in two stages: a **corridor filter** in PostGIS (distance to the route line, direction of travel), then **detour and schedule** with real routes and driving times, plus **hard rules** such as payload, loading meters, body type, equipment and dangerous goods.
4. If a crucial detail is missing, the offer is not discarded but flagged as a **review case**.
5. The matches are ranked by **estimated surplus**: price minus cost per km times extra kilometers.
6. The dispatcher **decides**: "I'll take it" means requested, "Reject" with a reason, "Add to tour" with the agreed price. A confirmed order changes the tour, which creates new gaps and the follow-up search.
7. The **driver** sees the tour on the phone and confirms the stops.

## Status

Stage 1 (foundation and first end-to-end run), stage 2 (operation through the web app) and stage 3 (coverage, search without a tour, planning and reports) are accepted.

**Added since the public version** (not yet in this repository)

- **Planning** as a list and a timeline for all vehicles, with a planning goal: every vehicle should be firmly booked three days ahead.
- **Search without a tour** around the home base and a follow-up search after every confirmed tour, so tours can be planned as a chain.
- **Ranking by estimated surplus** with diesel price, consumption and cost per km; surplus per tour with driver cost per hour.
- **Map** in five places with real routes and two views: an own schematic drawing and a street map from OpenStreetMap data served from our own server.
- **Driver app** (brought forward from stage 6): separate accounts, only today's tour, confirmation of stops. It is off by default and is only switched on once data protection for driver data is settled.
- **Reports** and **system log**: outcomes of matches, revenue per km, surplus, share of empty kilometers.
- **Own routing service** (GraphHopper on our own server instead of a hosted service); the Telegram bot from stage 1 has been removed.

**In this repository** (as of 2026-12-05)

- **Search and rating:** "return trip" gap per main tour, search profile "radius pair", worker with due dates in the database (restart-safe, `FOR UPDATE SKIP LOCKED`), PostGIS corridor filter, routing with cache, hard rules, review cases with reason codes, working time and gross weight as a traffic light, selection of the best N per vehicle.
- **Web app** (FastAPI, server-rendered Jinja2 pages, no build step):
  - sign-in with sessions, lockout after failed attempts and Argon2 hashes;
  - "Overview" dashboard with open offers, coverage of the next working days and today's vehicles;
  - "Offers" with filters, review and calculation;
  - "Main tours" with an own map drawing (no third-party map tiles), gap selection, return trip choice and controls ("Keep searching", "Full", stop search per gap, "Show more");
  - "Vehicles" and "Settings" (versioned, with a preview of the effects) including user accounts;
  - mobile view for sign-in, overview and offers.
- **Decisions** go through exactly one use case with permission check, row lock, single-use action token (a double click acts once) and audit. An offer that fits several vehicles is locked everywhere as "assigned to …" once it has been taken.
- **Data and privacy:** offer contents are deleted at the latest at the end of the loading day; accepted orders stay in an archive. Only postcode coordinates are sent to the routing service. No IP addresses are stored in the database or application logs.
- **Security:** CSRF token on every form, Content Security Policy without third-party sources, autoescaping of all offer texts. A test reads all routes from the application and checks session requirement and CSRF protection for each one, including pages added later.
- **Quality:** about 2000 tests (unit, contract and integration against PostgreSQL with PostGIS), mypy strict, Ruff, import-linter for module boundaries, 100 % branch coverage in the domain core, gitleaks. One single check command locally and in CI.

**Still missing**

- **Stage 4:** real connection to the freight exchange, only after written approval by its operator; production with TLS, backups and a restore test; pilot operation.
- **Stage 5:** full contribution margin with cost profiles, tolls and fixed costs.

Details: [PROJECT_PLAN.md](docs/PROJECT_PLAN.md).

## Architecture in brief

<p align="center"><img src="docs/diagrams/architektur.svg" alt="Architecture: dispatcher and driver reach the web app through a reverse proxy; one Python process with web app, worker and internal API uses PostgreSQL with PostGIS, map data and a routing service on our own server and reads the freight exchange" width="860"></p>

A modular monolith (package `dispo_assistent`): one Python process whose roles (web app, worker and internal API) can be switched off individually. The domain core (`tours`, `search`, `matching`, `economics`) works without database, network or clock; import-linter enforces the boundaries. All business values (limits, buffers, intervals) are stored versioned in the database and can be changed in the web app; every rating stores the version it used. More in [ARCHITECTURE.md](docs/ARCHITECTURE.md) and [DATA_MODEL.md](docs/DATA_MODEL.md).

**Tech in this repository:** Python 3.12 · FastAPI · Jinja2 · SQLAlchemy 2 (async) · Alembic · PostgreSQL 16 + PostGIS · GeoAlchemy2 · OpenRouteService · python-telegram-bot · Pydantic · Docker Compose · uv · pytest · Ruff · mypy · import-linter · gitleaks · GitHub Actions

**Since then in the running project:** GraphHopper as own routing service, MapLibre GL JS with a Protomaps map from our own server; python-telegram-bot has been removed.

The diagrams are drawn with [Excalidraw](https://excalidraw.com); the source files are stored as `.excalidraw` next to the SVGs in [docs/diagrams](docs/diagrams) and can be opened and edited there.

## Quick start

Requirements: Python 3.12, [uv](https://docs.astral.sh/uv/), Docker, Git and [gitleaks](https://github.com/gitleaks/gitleaks) on the PATH.

```powershell
uv sync
uv run pre-commit install
Copy-Item .env.example .env
```

In `.env`, set at least `POSTGRES_PASSWORD` and the two role passwords. Telegram stays off (`BOT_ENABLED=false`). All available settings are listed in `.env.example`.

```powershell
docker compose up --build
```

This starts `db` (PostgreSQL 16 + PostGIS), `migrate` (Alembic, then initial values and permission table) and `app`. Locally the web app runs at http://127.0.0.1:8001 and the internal API at http://127.0.0.1:8000 (`/health`, `/ready`).

Create the first account (the password is prompted hidden, never passed as an argument):

```powershell
docker compose exec app python -m dispo_assistent.web.accounts --username admin --display-name "Admin"
```

Test data (postcode table from GeoNames, two made-up vehicles and two sample tours):

```powershell
uv run python -m dispo_assistent.geo.load --download --country DE --source-date 2026-12-01
uv run python -m dispo_assistent.seed
```

With `EXCHANGE_PROVIDER=mock`, the mock serves the made-up offers from `fixtures/exchange/` (scenarios in the README there); it shifts their dates so that the reference week starts today.

## Checks

One command for all checks, locally and in CI:

```powershell
uv run python scripts/check.py
```

It checks: lock file, Ruff (lint and format), mypy strict, module boundaries, tests with coverage (at least 85 % overall, 100 % branches in the domain core), dependency block list, Compose configuration and gitleaks. The integration tests need their own test database on the `db` container; create it once:

```powershell
docker compose exec db createdb -U dispo_assistent_migrate dispo_assistent_test
```

Before running the check command, set the test database and the two role passwords (values as in `.env`):

```powershell
$env:TEST_DATABASE_URL = "postgresql+psycopg://dispo_assistent_migrate:<POSTGRES_PASSWORD>@127.0.0.1:5432/dispo_assistent_test"
```

```powershell
$env:DISPO_ASSISTENT_APP_PASSWORD = "<as in .env>"; $env:DISPO_ASSISTENT_RO_PASSWORD = "<as in .env>"
```

Tests never call OpenRouteService; they replay recorded responses from `tests/fixtures/ors/`.

## Structure

```
src/dispo_assistent/   modules as in ARCHITECTURE §4; main.py is the entry point
tests/                 unit · contract · integration (against PostGIS)
scripts/check.py       the single check command
migrations/            Alembic
config/defaults.yaml   initial values of the settings (placeholders marked)
fixtures/              made-up offers, vehicles and tours
docker/  ops/          image, deploy script, server Compose, backup (draft)
docs/                  planning, architecture, data model, security, operations, rules
docs/images/           screenshots with test data
docs/diagrams/         diagrams as SVG and Excalidraw source files
```

## Documentation

The documents are in German.

| Document | Contents |
|---|---|
| [PROJECT_PLAN.md](docs/PROJECT_PLAN.md) | Purpose, scope, stages with status, definition of done, acceptance criteria |
| [ARCHITECTURE.md](docs/ARCHITECTURE.md) | Modules, core flow, gaps, search profiles, filters, ranking, web app |
| [DATA_MODEL.md](docs/DATA_MODEL.md) | Tables, settings, reason codes, state machines, retention |
| [SECURITY_AND_PRIVACY.md](docs/SECURITY_AND_PRIVACY.md) | Threats, measures, data protection, checklist |
| [OPERATIONS.md](docs/OPERATIONS.md) | Server setup, rollout, backup |
| [OPEN_QUESTIONS.md](docs/OPEN_QUESTIONS.md) | Open questions, technical assumptions (I…) and decisions (J…) that the code refers to |
| [RULES.md](docs/RULES.md) | Permanent project rules |
| [REASON_CODES.md](docs/REASON_CODES.md) | Catalog of review and rejection reasons (generated from the code) |
