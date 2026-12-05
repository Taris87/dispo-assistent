"""What the overview (dashboard) and the offers page show, read from the database (WP 2.4;
ARCHITECTURE 9, 24.2; DATA_MODEL 5.2; J65, J68). Read only.

An offer of the page is a candidate (offer x gap) that was shown or decided: GEMELDET ("Neu",
waiting for a decision), ZURUECKGESTELLT, UEBERNOMMEN, IN_TOUR, ABGELEHNT, VERGEBEN, ABGELAUFEN,
ZURUECKGEZOGEN. Candidates of replaced gaps (ERSETZT, the tour was changed) are left out, like on
the tour page (I80); so are candidates still waiting in a gap that holds an order already (BELEGT,
J44), which can no longer be decided. A withdrawn order stays listed (its gap is replaced).
An offer whose content was deleted at the end of its loading day keeps its row with the status;
everything from the offer is then unknown. Each candidate belongs to exactly one vehicle, the
one of its gap (criterion 7). An offer at several vehicles is one candidate at each; once taken
over at one, the others are VERGEBEN and name the plate ("vergeben an", WP 2.7), with a note
when that order was withdrawn since (J80).
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import ColumnElement, Select, and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.core.clock import Clock
from dispo_assistent.core.localtime import LOCAL_TIMEZONE, local_date
from dispo_assistent.core.schemas import Location
from dispo_assistent.matching.models import Candidate
from dispo_assistent.matching.rejection import RejectionDialog
from dispo_assistent.matching.rules import total_weight
from dispo_assistent.matching.schemas import CandidateOutcome, CandidateStatus, WeightCheck
from dispo_assistent.matching.taken import taken_by
from dispo_assistent.offers.models import Offer
from dispo_assistent.search.models import SearchRun
from dispo_assistent.settings.service import SettingsService
from dispo_assistent.tours.coverage import Coverage, TourSpan, coverage
from dispo_assistent.tours.models import Gap, Tour, TourStop
from dispo_assistent.tours.planning import last_to_withdraw, next_to_confirm
from dispo_assistent.tours.schemas import GapStatus, GapType, TourStatus
from dispo_assistent.tours.status import PLANNED_STATUSES
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.worker import rejections, repository
from dispo_assistent.worker.tour_views import TourRow, list_tours

S = CandidateStatus
# In the order of the list: waiting first, then decided, then the rest.
LISTED = (
    S.GEMELDET,
    S.UEBERNOMMEN,
    S.IN_TOUR,
    S.ZURUECKGESTELLT,
    S.ABGELEHNT,
    S.ZURUECKGEZOGEN,
    S.VERGEBEN,
    S.ABGELAUFEN,
)
WAITING = (S.GEMELDET, S.ZURUECKGESTELLT)  # not decided yet
MAX_ROWS = 100  # the list of the offers page; older ones stay in the database
SPARK_HOURS = 12


class Filter(StrEnum):
    """The status filters of the offers page (mockup "Angebote", words of J29/J30)."""

    ALLE = "alle"
    NEU = "neu"
    UEBERNOMMEN = "uebernommen"
    IN_TOUR = "in-tour"
    ABGELEHNT = "abgelehnt"
    ABGELAUFEN = "abgelaufen"

    @property
    def statuses(self) -> tuple[CandidateStatus, ...]:
        return {
            Filter.ALLE: LISTED,
            Filter.NEU: (S.GEMELDET,),
            Filter.UEBERNOMMEN: (S.UEBERNOMMEN,),
            Filter.IN_TOUR: (S.IN_TOUR,),
            Filter.ABGELEHNT: (S.ABGELEHNT,),
            Filter.ABGELAUFEN: (S.ABGELAUFEN,),
        }[self]


@dataclass(frozen=True)
class OfferRow:
    candidate_id: uuid.UUID
    status: CandidateStatus
    outcome: CandidateOutcome
    vehicle_id: uuid.UUID
    plate: str
    vehicle_class: str
    body_type: str | None
    gap_type: GapType
    gap_start: Location
    on_tour: bool  # the gap belongs to a main tour
    deleted: bool  # the offer content is deleted (end of the loading day)
    public_id: str | None
    deep_link: str | None
    pickup: Location | None
    delivery: Location | None
    pickup_window: tuple[datetime | None, datetime | None]
    delivery_window: tuple[datetime | None, datetime | None]
    weight_kg: int | None
    loading_meters: Decimal | None
    body_types: tuple[str, ...]
    price_amount: Decimal | None
    price_currency: str | None
    revenue_per_km_eur: Decimal | None
    detour_m: int | None
    detour_s: int | None
    approach_m: int | None
    approach_s: int | None
    loaded_m: int | None
    routing_provider: str | None
    reason_codes: tuple[dict[str, Any], ...]
    free_text: str | None
    tour_id: uuid.UUID | None = None
    weight: WeightCheck | None = None  # J49, J74: total weight with this load against F.1
    can_confirm: bool = False  # the first provisional order of its tour (In Tour übernehmen)
    can_withdraw: bool = False  # the last order of its tour, still provisional (J44)
    rejection: RejectionDialog | None = None  # ABGELEHNT: the questions after it (J30, WP 2.6)
    taken_by: str | None = None  # VERGEBEN: the plate the offer was given to (WP 2.7)
    taken_back: bool = False  # VERGEBEN: that order was withdrawn since (J80)


@dataclass(frozen=True)
class OfferList:
    rows: tuple[OfferRow, ...]
    more: int  # rows of the filter beyond MAX_ROWS
    counts: dict[Filter, int]  # per status filter, within the vehicle filter


@dataclass(frozen=True)
class SearchState:
    active_tours: int
    next_search_at: datetime | None
    last_run_at: datetime | None
    last_run_offers: int | None


@dataclass(frozen=True)
class OpenGap:
    gap_type: GapType
    start: Location
    earliest_start: datetime | None
    search_stopped: bool


@dataclass(frozen=True)
class VehicleToday:
    vehicle_id: uuid.UUID
    plate: str
    vehicle_class: str
    body_type: str | None
    home: Location | None
    tour: TourRow | None  # the current or next planned main tour
    gap: OpenGap | None  # its first open gap
    waiting: int  # offers waiting for a decision (GEMELDET)


@dataclass(frozen=True)
class VehicleCoverage:
    plate: str
    coverage: Coverage


def _location(value: object) -> Location | None:
    return Location.model_validate(value) if value is not None else None


def _status_order() -> Any:
    return case(
        *((Candidate.status == status.value, index) for index, status in enumerate(LISTED)),
        else_=len(LISTED),
    )


Rows = Select[Candidate, Offer, Gap, Vehicle]


def _visible() -> ColumnElement[bool]:
    """Which candidates the pages show (module docstring)."""
    return or_(
        Gap.status == GapStatus.OFFEN.value,
        and_(
            Gap.status != GapStatus.ERSETZT.value,
            Candidate.status.not_in([status.value for status in WAITING]),
        ),
        Candidate.status == S.ZURUECKGEZOGEN.value,
    )


def _rows_query() -> Rows:
    return (
        select(Candidate, Offer, Gap, Vehicle)
        .join(Offer, Offer.id == Candidate.offer_id)
        .join(Gap, Gap.id == Candidate.gap_id)
        .join(Vehicle, Vehicle.id == Candidate.vehicle_id)
        .where(_visible())
    )


def _row(candidate: Candidate, offer: Offer, gap: Gap, vehicle: Vehicle) -> OfferRow:
    return OfferRow(
        candidate_id=candidate.id,
        status=CandidateStatus(candidate.status),
        outcome=CandidateOutcome(candidate.outcome),
        vehicle_id=vehicle.id,
        plate=vehicle.plate,
        vehicle_class=vehicle.vehicle_class,
        body_type=vehicle.body_type,
        gap_type=GapType(gap.gap_type),
        gap_start=Location.model_validate(gap.start_location),
        on_tour=gap.tour_id is not None,
        deleted=offer.deleted_at is not None,
        public_id=offer.public_id,
        deep_link=offer.deep_link,
        pickup=_location(offer.pickup_location),
        delivery=_location(offer.delivery_location),
        pickup_window=(offer.pickup_window_start, offer.pickup_window_end),
        delivery_window=(offer.delivery_window_start, offer.delivery_window_end),
        weight_kg=offer.weight_kg,
        loading_meters=offer.loading_meters,
        body_types=tuple(offer.required_body_types),
        price_amount=offer.price_amount,
        price_currency=offer.price_currency,
        revenue_per_km_eur=candidate.revenue_per_km_eur,
        detour_m=candidate.detour_m,
        detour_s=candidate.detour_s,
        approach_m=candidate.approach_m,
        approach_s=candidate.approach_s,
        loaded_m=candidate.loaded_m,
        routing_provider=candidate.routing_provider,
        reason_codes=tuple(candidate.reason_codes),
        free_text=offer.free_text,
        tour_id=gap.tour_id,
        taken_by=taken_by(candidate.reason_codes) if candidate.status == S.VERGEBEN.value else None,
        weight=total_weight(
            weight_kg=offer.weight_kg,
            free_kg=gap.free_kg,
            tzgm_kg=vehicle.tzgm_kg,
            payload_kg=vehicle.payload_kg,
            curb_weight_kg=vehicle.curb_weight_kg,
        ),
    )


async def _rows(session: AsyncSession, statement: Rows) -> tuple[OfferRow, ...]:
    result = await session.execute(statement)
    found = [_row(r.Candidate, r.Offer, r.Gap, r.Vehicle) for r in result.all()]
    given = {r.candidate_id for r in found if r.status is S.VERGEBEN}
    if not given:
        return tuple(found)
    offer_of = dict(
        (
            await session.execute(
                select(Candidate.id, Candidate.offer_id).where(Candidate.id.in_(list(given)))
            )
        ).all()
    )
    orders = await repository.orders_among(session, set(offer_of.values()))
    return tuple(
        replace(row, taken_back=offer_of[row.candidate_id] not in orders)
        if row.candidate_id in given
        else row
        for row in found
    )


def _ordered(statement: Rows) -> Rows:
    return statement.order_by(
        _status_order(),
        Candidate.rank_score.desc().nulls_last(),
        Offer.pickup_window_start.nulls_last(),
        Candidate.id,
    )


async def waiting(session: AsyncSession, *, limit: int) -> tuple[tuple[OfferRow, ...], int]:
    """Offers waiting for a decision, the earliest loading first; and how many there are."""
    where = (Candidate.status == S.GEMELDET.value, Gap.status == GapStatus.OFFEN.value)
    total = await session.scalar(
        select(func.count())
        .select_from(Candidate)
        .join(Gap, Gap.id == Candidate.gap_id)
        .where(*where)
    )
    rows = await _rows(
        session,
        _rows_query()
        .where(*where)
        .order_by(
            Offer.pickup_window_start.nulls_last(),
            Candidate.rank_score.desc().nulls_last(),
            Candidate.id,
        )
        .limit(limit),
    )
    return rows, int(total or 0)


async def offer_list(
    session: AsyncSession, *, status: Filter, vehicle_id: uuid.UUID | None
) -> OfferList:
    """The offers of one status filter and optionally one vehicle, with the counts per filter."""
    base = (_visible(),)
    vehicle = (Candidate.vehicle_id == vehicle_id,) if vehicle_id is not None else ()
    counted = await session.execute(
        select(Candidate.status, func.count())
        .join(Gap, Gap.id == Candidate.gap_id)
        .where(*base, *vehicle, Candidate.status.in_([s.value for s in LISTED]))
        .group_by(Candidate.status)
    )
    by_status: Counter[str] = Counter({value: int(count) for value, count in counted.all()})
    counts = {item: sum(by_status[s.value] for s in item.statuses) for item in Filter}
    statement = _rows_query().where(
        *vehicle, Candidate.status.in_([s.value for s in status.statuses])
    )
    rows = await _rows(session, _ordered(statement).limit(MAX_ROWS))
    return OfferList(rows=rows, more=max(0, counts[status] - len(rows)), counts=counts)


async def offer_detail(session: AsyncSession, candidate_id: uuid.UUID) -> OfferRow | None:
    """One offer of the page; None if it does not exist or is not listed. An order knows
    whether it can be taken into the tour or withdrawn now (its place in the chain, J44); a
    rejected offer the questions after „Ablehnen“ (J30)."""
    rows = await _rows(
        session,
        _rows_query().where(
            Candidate.id == candidate_id, Candidate.status.in_([s.value for s in LISTED])
        ),
    )
    if not rows:
        return None
    row = rows[0]
    if row.status is S.ABGELEHNT:
        return replace(row, rejection=await rejections.dialog(session, row.candidate_id))
    if row.status is not S.UEBERNOMMEN or row.tour_id is None:
        return row
    chain = await repository.order_chain(session, row.tour_id)
    return replace(
        row,
        can_confirm=next_to_confirm(chain) == row.candidate_id,
        can_withdraw=last_to_withdraw(chain) == row.candidate_id,
    )


async def hits_per_hour(session: AsyncSession, clock: Clock) -> tuple[int, ...]:
    """Hits and review cases found per hour over the last SPARK_HOURS hours, oldest first."""
    now = clock.now()
    since = now - timedelta(hours=SPARK_HOURS)
    found = (
        await session.scalars(
            select(Offer.first_seen_at)
            .join(Candidate, Candidate.offer_id == Offer.id)
            .where(
                Offer.first_seen_at > since,
                Candidate.outcome.in_(
                    [CandidateOutcome.TREFFER.value, CandidateOutcome.PRUEFFALL.value]
                ),
                Candidate.status != S.VERWORFEN.value,
            )
        )
    ).all()
    buckets = [0] * SPARK_HOURS
    for seen in found:
        age = int((now - seen).total_seconds() // 3600)
        buckets[SPARK_HOURS - 1 - min(max(age, 0), SPARK_HOURS - 1)] += 1
    return tuple(buckets)


async def new_today(session: AsyncSession, clock: Clock) -> int:
    """Offers waiting for a decision whose offer was first seen today (Berlin)."""
    midnight = _local_midnight(clock.now())
    found = await session.scalar(
        select(func.count())
        .select_from(Candidate)
        .join(Gap, Gap.id == Candidate.gap_id)
        .join(Offer, Offer.id == Candidate.offer_id)
        .where(
            Candidate.status == S.GEMELDET.value,
            Gap.status == GapStatus.OFFEN.value,
            Offer.first_seen_at >= midnight,
        )
    )
    return int(found or 0)


def _local_midnight(instant: datetime) -> datetime:
    return datetime.combine(local_date(instant), time(0), tzinfo=LOCAL_TIMEZONE)


async def search_state(session: AsyncSession) -> SearchState:
    """Active tours with their next search, and the last finished search run."""
    active = (
        await session.execute(
            select(func.count(), func.min(Tour.next_search_at)).where(
                Tour.status == TourStatus.AKTIV.value
            )
        )
    ).one()
    last = (
        await session.execute(
            select(SearchRun.finished_at, SearchRun.offers_found)
            .where(SearchRun.finished_at.is_not(None))
            .order_by(SearchRun.finished_at.desc(), SearchRun.id.desc())
            .limit(1)
        )
    ).first()
    return SearchState(
        active_tours=int(active[0] or 0),
        next_search_at=active[1],
        last_run_at=last[0] if last is not None else None,
        last_run_offers=last[1] if last is not None else None,
    )


async def _first_open_gaps(
    session: AsyncSession, tour_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, OpenGap]:
    if not tour_ids:
        return {}
    gaps = (
        await session.scalars(
            select(Gap)
            .where(Gap.tour_id.in_(list(tour_ids)), Gap.status == GapStatus.OFFEN.value)
            .order_by(Gap.earliest_start.nulls_last(), Gap.created_at, Gap.id)
        )
    ).all()
    first: dict[uuid.UUID, OpenGap] = {}
    for gap in gaps:
        if gap.tour_id is not None and gap.tour_id not in first:
            first[gap.tour_id] = OpenGap(
                gap_type=GapType(gap.gap_type),
                start=Location.model_validate(gap.start_location),
                earliest_start=gap.earliest_start,
                search_stopped=gap.search_stopped_at is not None,
            )
    return first


def _end(row: TourRow) -> datetime | None:
    if not row.stops:
        return None
    return row.stops[-1].window_end or row.stops[-1].window_start


def current_tour(tours: Sequence[TourRow], now: datetime) -> TourRow | None:
    """The planned tour that runs now or comes next (timetable order); else the last one."""
    for row in tours:
        end = _end(row)
        if end is None or end >= now:
            return row
    return tours[-1] if tours else None


async def vehicles_today(session: AsyncSession, clock: Clock) -> list[VehicleToday]:
    """Every active vehicle with its current or next main tour and what waits for it."""
    now = clock.now()
    vehicles = (
        await session.scalars(
            select(Vehicle).where(Vehicle.is_active.is_(True)).order_by(Vehicle.plate)
        )
    ).all()
    tours = await list_tours(session)  # planned, in timetable order
    by_vehicle: dict[uuid.UUID, list[TourRow]] = {}
    for row in tours:
        by_vehicle.setdefault(row.vehicle_id, []).append(row)
    chosen = {vehicle.id: current_tour(by_vehicle.get(vehicle.id, []), now) for vehicle in vehicles}
    gaps = await _first_open_gaps(session, [row.id for row in chosen.values() if row])
    counted = await session.execute(
        select(Candidate.vehicle_id, func.count())
        .join(Gap, Gap.id == Candidate.gap_id)
        .where(Candidate.status == S.GEMELDET.value, Gap.status == GapStatus.OFFEN.value)
        .group_by(Candidate.vehicle_id)
    )
    waiting_by_vehicle = {vehicle_id: int(count) for vehicle_id, count in counted.all()}
    result = []
    for vehicle in vehicles:
        tour = chosen[vehicle.id]
        result.append(
            VehicleToday(
                vehicle_id=vehicle.id,
                plate=vehicle.plate,
                vehicle_class=vehicle.vehicle_class,
                body_type=vehicle.body_type,
                home=_location(vehicle.home_location),
                tour=tour,
                gap=gaps.get(tour.id) if tour is not None else None,
                waiting=waiting_by_vehicle.get(vehicle.id, 0),
            )
        )
    return result


async def coverage_by_vehicle(session: AsyncSession, clock: Clock) -> list[VehicleCoverage]:
    """Coverage of the planning goal per active vehicle (`tours.coverage`, I84)."""
    now = clock.now()
    today = local_date(now)
    midnight = _local_midnight(now)
    vehicles = (
        await session.scalars(
            select(Vehicle).where(Vehicle.is_active.is_(True)).order_by(Vehicle.plate)
        )
    ).all()
    counted = (TourStatus.AKTIV.value, TourStatus.VOLL.value, TourStatus.ABGESCHLOSSEN.value)
    recent = select(TourStop.tour_id).where(
        or_(TourStop.window_end >= midnight, TourStop.window_start >= midnight)
    )
    timeless = (
        select(TourStop.tour_id)
        .group_by(TourStop.tour_id)
        .having(func.count(TourStop.window_start) + func.count(TourStop.window_end) == 0)
    )
    tours = (
        await session.scalars(
            select(Tour).where(
                Tour.status.in_(counted),
                or_(
                    Tour.id.in_(recent),
                    Tour.status.in_([status.value for status in PLANNED_STATUSES])
                    & Tour.id.in_(timeless),
                ),
            )
        )
    ).all()
    stops = await repository.stop_plans(session, [tour.id for tour in tours])
    spans: dict[uuid.UUID, list[TourSpan]] = {}
    for tour in tours:
        plan = stops[tour.id]
        first = (plan[0].window_start or plan[0].window_end) if plan else None
        last = (plan[-1].window_end or plan[-1].window_start) if plan else None
        spans.setdefault(tour.vehicle_id, []).append(TourSpan(first=first, last=last))
    settings = SettingsService(session, clock)
    result = []
    for vehicle in vehicles:
        target = (await settings.require("planning.target_days", vehicle_id=vehicle.id)).value
        working = vehicle.working_days
        if working is None:
            working = (await settings.require("planning.working_days", vehicle_id=vehicle.id)).value
        result.append(
            VehicleCoverage(
                plate=vehicle.plate,
                coverage=coverage(today, working, target, spans.get(vehicle.id, [])),
            )
        )
    return result


@dataclass(frozen=True)
class HeldBack:
    """A planned tour with hits held back in its open gaps ("Mehr anzeigen", J79)."""

    tour_id: uuid.UUID
    plate: str
    count: int


async def held_back(session: AsyncSession) -> list[HeldBack]:
    """Per planned tour, how many hits are held back; for the hint on the overview."""
    rows = await session.execute(
        select(Tour.id, Vehicle.plate, func.count(Candidate.id))
        .join(Gap, Gap.tour_id == Tour.id)
        .join(Candidate, Candidate.gap_id == Gap.id)
        .join(Vehicle, Vehicle.id == Tour.vehicle_id)
        .where(
            Tour.status.in_([status.value for status in PLANNED_STATUSES]),
            Gap.status == GapStatus.OFFEN.value,
            Candidate.status == S.ZURUECKGESTELLT.value,
            Candidate.outcome == CandidateOutcome.TREFFER.value,
        )
        .group_by(Tour.id, Vehicle.plate)
        .order_by(Vehicle.plate, Tour.id)
    )
    return [
        HeldBack(tour_id=tour_id, plate=plate, count=int(count)) for tour_id, plate, count in rows
    ]
