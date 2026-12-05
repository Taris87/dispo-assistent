"""The mock scenarios against the seed tours with real ORS geometry (STOPP 3, WP 1.6).

Expected outcomes per offer and tour are the table in `fixtures/exchange/README.md`. Routes come
from recorded ORS answers (`tests/fixtures/ors/`), so CI needs no network. The same test is the
manual run against the real ORS:

    ORS_RECORD=1 uv run pytest tests/integration/test_matching_scenarios_db.py

with ORS_API_KEY and TEST_DATABASE_URL in the environment. It records every answer, writes
`tests/fixtures/ors/RECORDING.md` with the number of calls and checks the same expectations.
"""

import json
import os
from datetime import UTC, date, datetime
from pathlib import Path

import httpx2
import pytest
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.bootstrap import bootstrap
from dispo_assistent.core.clock import FixedClock
from dispo_assistent.core.logging import get_logger
from dispo_assistent.exchange.mock import MockFreightSearch
from dispo_assistent.geo.geonames import parse_geonames
from dispo_assistent.geo.repository import upsert_postal_codes
from dispo_assistent.matching.models import Candidate
from dispo_assistent.offers.models import Offer
from dispo_assistent.routing.ors import DEFAULT_BASE_URL, OrsProvider
from dispo_assistent.seed import seed
from dispo_assistent.tours.models import Gap, Tour
from dispo_assistent.worker.search import TourSearchReport, search_tour

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "tests" / "fixtures" / "postal_codes" / "DE_sample.txt"
OFFERS = ROOT / "fixtures" / "exchange" / "freight-offers"
RECORDINGS = ROOT / "tests" / "fixtures" / "ors"
D0_MORNING = datetime(2026, 12, 7, 5, 0, tzinfo=UTC)  # Monday 06:00 in Berlin
LOG = get_logger("dispo_assistent.worker")

T = "TREFFER"
P = "PRUEFFALL"
V = "VERWORFEN"
CORRIDOR = "CORRIDOR_DISTANCE_EXCEEDED"

# fixtures/exchange/README.md, "Szenarien": outcome and a code that must be among the reasons.
EXPECTED: dict[str, dict[str, tuple[str, set[str]]]] = {
    "T-01": {
        "MOCK-0001": (T, set()),
        "MOCK-0002": (V, {CORRIDOR}),
        "MOCK-0003": (P, {"DATA_MISSING_WEIGHT"}),
        "MOCK-0004": (P, {"DATA_MISSING_LOADING_METERS"}),
        "MOCK-0005": (P, {"DATA_MISSING_PRICE"}),
        "MOCK-0006": (V, {"VEH_LOADING_METERS_EXCEEDED"}),
        "MOCK-0007": (V, {CORRIDOR}),
        "MOCK-0008": (V, {"OFFER_EXCLUDED_BY_RULE"}),
        "MOCK-0009": (V, {"TIME_PICKUP_UNREACHABLE"}),  # before the gap starts
        "MOCK-0010": (P, {"DATA_CONTRADICTORY"}),
        "MOCK-0011": (V, {CORRIDOR}),
        "MOCK-0012": (V, {"CORRIDOR_WRONG_DIRECTION"}),
        "MOCK-0013": (V, {"VEH_PAYLOAD_EXCEEDED"}),
        "MOCK-0014": (V, {"VEH_BODY_TYPE_MISMATCH"}),
    },
    "T-02": {
        **{f"MOCK-{n:04d}": (V, {CORRIDOR}) for n in range(1, 15)},
        "MOCK-0002": (P, {"DATA_MISSING_VEHICLE_PAYLOAD"}),
        "MOCK-0007": (P, {"DATA_MISSING_VEHICLE_EQUIPMENT"}),
    },
}


async def outcomes(session: AsyncSession, tour: Tour) -> dict[str, tuple[str, set[str]]]:
    rows = await session.execute(
        select(Offer.public_id, Candidate.outcome, Candidate.reason_codes)
        .join(Offer, Offer.id == Candidate.offer_id)
        .join(Gap, Gap.id == Candidate.gap_id)
        .where(Gap.tour_id == tour.id)
    )
    return {
        str(public_id): (outcome, {found["code"] for found in reasons})
        for public_id, outcome, reasons in rows.all()
    }


def _km(metres: int | None) -> str:
    return f"{metres / 1000:.1f}" if metres is not None else "-"


async def candidate_table(session: AsyncSession, tour: Tour) -> list[str]:
    """The corridor results of one tour for the STOPP 3 review, one row per offer."""
    rows = await session.execute(
        select(Offer.public_id, Candidate)
        .join(Offer, Offer.id == Candidate.offer_id)
        .join(Gap, Gap.id == Candidate.gap_id)
        .where(Gap.tour_id == tour.id)
        .order_by(Offer.public_id)
    )
    lines = [
        (
            "| Angebot | Ergebnis | Gründe | Abstand km | Umweg km | Ladestrecke km | EUR/km "
            "| Reserve h | Rang |"
        ),
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for public_id, candidate in rows.all():
        codes = ", ".join(found["code"] for found in candidate.reason_codes) or "-"
        slack = (
            f"{candidate.time_slack_s / 3600:.1f}" if candidate.time_slack_s is not None else "-"
        )
        lines.append(
            f"| {public_id} | {candidate.outcome} | {codes} "
            f"| {_km(candidate.corridor_distance_m)} | {_km(candidate.detour_m)} "
            f"| {_km(candidate.loaded_m)} | {candidate.revenue_per_km_eur or '-'} | {slack} "
            f"| {candidate.rank_score or '-'} |"
        )
    return lines


def write_recording_note(
    calls: int, reports: dict[str, TourSearchReport], tables: dict[str, list[str]]
) -> None:
    lines = [
        "# Aufgezeichnete ORS-Antworten",
        "",
        (
            "Erzeugt von `tests/integration/test_matching_scenarios_db.py` mit `ORS_RECORD=1` "
            "gegen das gehostete OpenRouteService. Gesendet wurden nur PLZ-Koordinaten."
        ),
        "",
        f"- Aufgezeichnet am: {date.today().isoformat()}",  # noqa: DTZ011 - a note, not logic
        f"- ORS-Abrufe insgesamt: {calls}",
        f"- Dateien: {len(list(RECORDINGS.glob('*.json')))}",
        "",
        "| Tour | Abrufe im Suchlauf | Cache-Treffer | Kandidaten neu |",
        "|---|---|---|---|",
    ]
    lines += [
        f"| {label} | {report.routing_calls} | {report.routing_cache_hits} "
        f"| {report.candidates_new} |"
        for label, report in reports.items()
    ]
    lines += ["", "| Datei | Profil | Wegpunkte | Status | Strecke km |", "|---|---|---|---|---|"]
    for path in sorted(RECORDINGS.glob("*.json")):
        recorded = json.loads(path.read_text(encoding="utf-8"))
        profile = recorded["request"]["path"].split("/")[-2]
        points = len(recorded["request"]["body"]["coordinates"])
        distance = "-"
        if recorded["status"] == 200:
            summary = recorded["response"]["features"][0]["properties"]["summary"]
            distance = f"{summary.get('distance', 0) / 1000:.1f}"
        lines.append(f"| {path.name} | {profile} | {points} | {recorded['status']} | {distance} |")
    lines += [
        "",
        "## Ergebnisse je Seed-Tour",
        "",
        (
            "Suchlauf am D0 (Montag 07.12.2026) um 06:00 Uhr mit den Platzhaltern aus "
            "`config/defaults.yaml`. Abstand = größerer Abstand von Lade- oder Entladeort zur "
            "Lückenlinie; Reserve = knappste Zeitreserve gegenüber den Zeitfenstern."
        ),
    ]
    for label, table in tables.items():
        lines += ["", f"### {label}", "", *table]
    (RECORDINGS / "RECORDING.md").write_text("\n".join(lines) + "\n", "utf-8", newline="\n")


async def test_the_seed_tours_against_every_mock_scenario(
    session: AsyncSession,
    ors_transport: httpx2.AsyncBaseTransport,
    ors_api_key: SecretStr,
) -> None:
    clock = FixedClock(D0_MORNING)
    client = httpx2.AsyncClient(base_url=DEFAULT_BASE_URL, transport=ors_transport)
    ors = OrsProvider(client=client, api_key=ors_api_key)
    await upsert_postal_codes(
        session,
        parse_geonames(SAMPLE.read_text(encoding="utf-8").splitlines()),
        source="test",
        source_date=date(2026, 12, 1),
    )
    await bootstrap(session, clock=clock, defaults_path=ROOT / "config" / "defaults.yaml")
    await seed(
        session,
        clock=clock,
        fixtures_dir=ROOT / "fixtures" / "vehicles",
        admin_telegram_id=123456789,
        tours_dir=ROOT / "fixtures" / "tours",
        routing=ors,
    )
    reports: dict[str, TourSearchReport] = {}
    tables: dict[str, list[str]] = {}
    found: dict[str, dict[str, tuple[str, set[str]]]] = {}
    for label in ("T-01", "T-02"):
        tour = await session.scalar(select(Tour).where(Tour.source_ref == f"SEED:{label}"))
        assert tour is not None
        assert tour.route_provider == "ors"
        reports[label] = await search_tour(
            session,
            clock,
            tour,
            freight_search=MockFreightSearch(clock, OFFERS),
            routing=ors,
            max_pages=5,
            log=LOG,
        )
        found[label] = await outcomes(session, tour)
        tables[label] = await candidate_table(session, tour)
    await ors.aclose()
    calls = getattr(ors_transport, "calls", 0)
    if os.environ.get("ORS_RECORD") == "1":
        write_recording_note(calls, reports, tables)
    else:  # every distinct request once; repeats are answered by the route cache
        assert calls == len(list(RECORDINGS.glob("*.json")))

    mismatches = []
    for label, expected in EXPECTED.items():
        for public_id, (outcome, codes) in expected.items():
            actual = found[label].get(public_id)
            if actual is None or actual[0] != outcome or not codes <= actual[1]:
                mismatches.append((label, public_id, (outcome, sorted(codes)), actual))
    assert not mismatches, mismatches
