""" "Ablehnen" with exclusion and reason against PostgreSQL (WP 2.6; J30, J75 to J78;
ARCHITECTURE 8 stage 0, 11.2; DATA_MODEL 3.9, 3.17, 5.2, 6; criterion 11).

The world: seed with T-01 (XX-TS 001, Köln -> Hamburg on the way back) searched with the mock
and the dashboard choice made: MOCK-0001 (hit) and MOCK-0003, -0004, -0005, -0010 (review cases)
are shown. Decisions go through the use case the web app calls (`worker.offer_actions`)."""

from __future__ import annotations

import itertools
import uuid
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select, update

from dispo_assistent.audit.models import AuditEvent
from dispo_assistent.core.clock import FixedClock
from dispo_assistent.core.logging import get_logger
from dispo_assistent.exchange.mock import MockFreightSearch
from dispo_assistent.matching.models import Candidate, Exclusion, RejectionStat
from dispo_assistent.matching.schemas import CandidateStatus, RejectionReason
from dispo_assistent.offers.models import Offer
from dispo_assistent.persons.models import Person
from dispo_assistent.telegram.models import AdminActionRecord
from dispo_assistent.telegram.schemas import ActionResult
from dispo_assistent.tours.models import Gap, Tour
from dispo_assistent.worker import decisions, offer_actions
from dispo_assistent.worker.decisions import Decision, DecisionResult
from dispo_assistent.worker.display import display_pending
from dispo_assistent.worker.retention import delete_expired
from dispo_assistent.worker.search import search_tour

from .conftest import ADMIN_TELEGRAM_ID, MEMBER_TELEGRAM_ID, ROOT, TelegramWorld

pytestmark = pytest.mark.integration
LOG = get_logger("dispo_assistent.worker")
OFFERS = ROOT / "fixtures" / "exchange" / "freight-offers"
_KEYS = (f"web:{index:032x}" for index in itertools.count(1))


def key() -> str:
    return next(_KEYS)


async def show(world: TelegramWorld) -> None:
    await display_pending(world.sessions, world.clock, log=LOG)


async def person(world: TelegramWorld, telegram_user_id: int = ADMIN_TELEGRAM_ID) -> uuid.UUID:
    async with world.sessions() as session:
        found = await session.scalar(
            select(Person.id).where(Person.telegram_user_id == telegram_user_id)
        )
    assert found is not None
    return found


async def tour(world: TelegramWorld, label: str = "T-01") -> Tour:
    async with world.sessions() as session:
        found = await session.scalar(select(Tour).where(Tour.source_ref == f"SEED:{label}"))
    assert found is not None
    return found


async def candidates(world: TelegramWorld, public_id: str) -> list[tuple[Candidate, Gap]]:
    """All candidates of the offer with their gaps, oldest first."""
    async with world.sessions() as session:
        rows = await session.execute(
            select(Candidate, Gap)
            .join(Offer, Offer.id == Candidate.offer_id)
            .join(Gap, Gap.id == Candidate.gap_id)
            .where(Offer.public_id == public_id)
            .order_by(Candidate.evaluated_at, Gap.created_at, Candidate.id)
        )
        return [(candidate, gap) for candidate, gap in rows.all()]


async def shown(world: TelegramWorld, public_id: str, label: str = "T-01") -> Candidate:
    """The candidate of the offer in the open gap of the tour."""
    wanted = await tour(world, label)
    found = [
        c
        for c, g in await candidates(world, public_id)
        if g.tour_id == wanted.id and g.status == "OFFEN"
    ]
    assert len(found) == 1, found
    return found[0]


async def decide(
    world: TelegramWorld,
    target: Candidate,
    decision: Decision,
    *,
    reason: RejectionReason | None = None,
    who: int = ADMIN_TELEGRAM_ID,
    one_time: str | None = None,
) -> DecisionResult:
    return await offer_actions.decide(
        world.sessions,
        world.clock,
        await person(world, who),
        target.id,
        decision,
        one_time or key(),
        reason=reason,
    )


async def reject(
    world: TelegramWorld,
    public_id: str,
    answer: Decision | None = None,
    reason: RejectionReason | None = None,
) -> Candidate:
    target = await shown(world, public_id)
    assert (await decide(world, target, Decision.ABLEHNEN)).result is ActionResult.APPLIED
    if answer is not None:
        assert (await decide(world, target, answer)).result is ActionResult.APPLIED
    if reason is not None:
        result = await decide(world, target, Decision.GRUND, reason=reason)
        assert result.result is ActionResult.APPLIED
    return target


async def rows[T](world: TelegramWorld, model: type[T]) -> list[T]:
    async with world.sessions() as session:
        return list((await session.scalars(select(model))).all())


async def stats(world: TelegramWorld) -> list[tuple[date, str, str, str]]:
    return sorted(
        (row.day, row.gap_type, row.reason, row.scope) for row in await rows(world, RejectionStat)
    )


async def actions(world: TelegramWorld) -> list[AdminActionRecord]:
    async with world.sessions() as session:
        return list(
            (
                await session.scalars(
                    select(AdminActionRecord).order_by(
                        AdminActionRecord.received_at, AdminActionRecord.id
                    )
                )
            ).all()
        )


async def events(world: TelegramWorld, event_type: str) -> list[AuditEvent]:
    async with world.sessions() as session:
        return list(
            (
                await session.scalars(
                    select(AuditEvent)
                    .where(AuditEvent.event_type == event_type)
                    .order_by(AuditEvent.occurred_at, AuditEvent.id)
                )
            ).all()
        )


async def offer(world: TelegramWorld, public_id: str) -> Offer:
    async with world.sessions() as session:
        found = await session.scalar(select(Offer).where(Offer.public_id == public_id))
    assert found is not None
    return found


async def search(world: TelegramWorld, label: str = "T-01") -> dict[str, int]:
    """One search run of the tour with the mock, as the worker makes it."""
    wanted = await tour(world, label)
    async with world.sessions() as session, session.begin():
        locked = await session.get(Tour, wanted.id, with_for_update=True)
        assert locked is not None
        report = await search_tour(
            session,
            world.clock,
            locked,
            freight_search=MockFreightSearch(world.clock, OFFERS),
            routing=world.routing,
            max_pages=5,
            log=LOG,
        )
    return dict(report.counts_by_stage)


async def mark_changed(world: TelegramWorld, target: Candidate) -> None:
    """The offer changed since the candidate was evaluated: the next search sees a new hash."""
    async with world.sessions() as session, session.begin():
        await session.execute(
            update(Candidate)
            .where(Candidate.id == target.id)
            .values(offer_content_hash="changed-since")
        )


async def reshown_in_new_gap(world: TelegramWorld) -> None:
    """Take MOCK-0001 and withdraw it: the way back Köln -> Hamburg is derived again as a new gap
    (J71); then search and show as the worker does."""
    taken = await shown(world, "MOCK-0001")
    assert (await decide(world, taken, Decision.UEBERNEHMEN)).result is ActionResult.APPLIED
    assert (await decide(world, taken, Decision.ZURUECKZIEHEN)).result is ActionResult.APPLIED
    await search(world)
    await show(world)


# --- the rejection is counted at once (J78) ----------------------------------------------------


async def test_ablehnen_counts_the_rejection_without_the_offer(
    telegram_world: TelegramWorld,
) -> None:
    world = telegram_world
    await show(world)

    target = await reject(world, "MOCK-0003")

    assert (await shown(world, "MOCK-0003")).status == "ABGELEHNT"
    (row,) = await rows(world, RejectionStat)
    assert (row.day, row.gap_type, row.reason, row.scope) == (
        date(2026, 12, 7),
        "RUECKFAHRT",
        "OHNE",
        "KEIN_AUSSCHLUSS",
    )
    assert row.vehicle_id == target.vehicle_id
    stored = {c.name: getattr(row, c.name) for c in RejectionStat.__table__.columns}
    offer_ids = {(await offer(world, "MOCK-0003")).id, target.id, target.offer_id}
    assert not offer_ids & set(stored.values())
    assert "MOCK-0003" not in repr(stored)
    assert await rows(world, Exclusion) == []


# --- "Ausschließen?" ------------------------------------------------------------------------------


async def test_nur_diese_tour_stores_the_exclusion_for_the_tour(
    telegram_world: TelegramWorld,
) -> None:
    world = telegram_world
    await show(world)
    admin = await person(world)

    target = await reject(world, "MOCK-0003", Decision.AUSSCHLIESSEN_TOUR)

    (exclusion,) = await rows(world, Exclusion)
    found = await offer(world, "MOCK-0003")
    assert (exclusion.offer_public_id_hash, exclusion.scope, exclusion.tour_id) == (
        found.public_id_hash,
        "TOUR",
        (await tour(world)).id,
    )
    assert (exclusion.created_by, exclusion.created_at) == (admin, world.clock.now())
    assert exclusion.expires_at == found.retention_until
    assert await stats(world) == [(date(2026, 12, 7), "RUECKFAHRT", "OHNE", "TOUR")]
    record = (await actions(world))[-1]
    assert (record.action, record.result, record.source, record.candidate_id) == (
        "AUSSCHLIESSEN_TOUR",
        "APPLIED",
        "WEB",
        target.id,
    )
    applied = (await events(world, "ACTION_APPLIED"))[-1]
    assert applied.details["action"] == "AUSSCHLIESSEN_TOUR"
    assert applied.details["scope"] == "TOUR"
    assert "MOCK-0003" not in repr(applied.details)
    assert (await shown(world, "MOCK-0003")).status == "ABGELEHNT"  # the status stays


async def test_alle_fahrzeuge_closes_open_hits_of_the_offer_elsewhere(
    telegram_world: TelegramWorld,
) -> None:
    """J77: hits of the same offer at other vehicles go at once; decisions and orders stay."""
    world = telegram_world
    await show(world)
    await search(world, "T-02")  # every offer is evaluated for T-02 as well (mostly discarded)
    t02 = await tour(world, "T-02")
    elsewhere = {
        public_id: next(c for c, g in await candidates(world, public_id) if g.tour_id == t02.id)
        for public_id in ("MOCK-0003", "MOCK-0004")
    }
    async with world.sessions() as session, session.begin():
        for public_id, status in (("MOCK-0003", "GEMELDET"), ("MOCK-0004", "ZURUECKGESTELLT")):
            await session.execute(
                update(Candidate)
                .where(Candidate.id == elsewhere[public_id].id)
                .values(status=status, outcome="PRUEFFALL")
            )

    await reject(world, "MOCK-0003", Decision.AUSSCHLIESSEN_ALLE)
    await reject(world, "MOCK-0004", Decision.AUSSCHLIESSEN_TOUR)

    closed = next(c for c, g in await candidates(world, "MOCK-0003") if g.tour_id == t02.id)
    assert (closed.status, closed.outcome) == ("VERWORFEN", "VERWORFEN")
    assert [found["code"] for found in closed.reason_codes] == ["EXCLUDED_BY_ADMIN"]
    assert closed.reason_codes[0]["values"] == {"scope": "ALLE"}
    kept = next(c for c, g in await candidates(world, "MOCK-0004") if g.tour_id == t02.id)
    assert kept.status == "ZURUECKGESTELLT"  # "Nur diese Tour" leaves other tours alone
    change = [
        e
        for e in await events(world, "CANDIDATE_STATUS_CHANGED")
        if e.candidate_id == closed.id and e.status_before == "GEMELDET"
    ]
    assert [(e.status_before, e.actor_type, e.reason_codes) for e in change] == [
        ("GEMELDET", "SYSTEM", ["EXCLUDED_BY_ADMIN"])
    ]
    assert change[0].details["exclusion"] == "ALLE"


async def test_nein_stores_no_exclusion_and_leads_to_the_reason(
    telegram_world: TelegramWorld,
) -> None:
    world = telegram_world
    await show(world)

    admin = await person(world)

    target = await reject(world, "MOCK-0003", Decision.NICHT_AUSSCHLIESSEN)

    assert await rows(world, Exclusion) == []
    assert await stats(world) == [(date(2026, 12, 7), "RUECKFAHRT", "OHNE", "KEIN_AUSSCHLUSS")]
    record = (await actions(world))[-1]
    assert (record.action, record.result, record.source, record.candidate_id) == (
        "NICHT_AUSSCHLIESSEN",
        "APPLIED",
        "WEB",
        target.id,
    )
    applied = (await events(world, "ACTION_APPLIED"))[-1]
    assert (applied.actor_type, applied.actor_id, applied.candidate_id) == ("WEB", admin, target.id)
    assert applied.details["action"] == "NICHT_AUSSCHLIESSEN"
    assert applied.details["scope"] == "KEIN_AUSSCHLUSS"
    assert "MOCK-0003" not in repr(applied.details)
    again = await decide(world, target, Decision.AUSSCHLIESSEN_ALLE)
    assert (again.result, again.reason) == (ActionResult.INVALID_STATE, decisions.ANSWERED)
    assert await rows(world, Exclusion) == []


# --- the reason (J30) ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "scope"),
    [
        (Decision.AUSSCHLIESSEN_TOUR, "TOUR"),
        (Decision.AUSSCHLIESSEN_ALLE, "ALLE"),
        (Decision.NICHT_AUSSCHLIESSEN, "KEIN_AUSSCHLUSS"),
    ],
)
async def test_the_reason_completes_the_statistics(
    telegram_world: TelegramWorld, answer: Decision, scope: str
) -> None:
    world = telegram_world
    await show(world)

    target = await reject(world, "MOCK-0003", answer, RejectionReason.PREIS)

    assert await stats(world) == [(date(2026, 12, 7), "RUECKFAHRT", "PREIS", scope)]
    record = (await actions(world))[-1]
    assert (record.action, record.result, record.payload) == (
        "GRUND",
        "APPLIED",
        {"rejection_reason": "PREIS"},
    )
    late = await decide(world, target, Decision.GRUND, reason=RejectionReason.ZEIT)
    assert (late.result, late.reason) == (ActionResult.INVALID_STATE, decisions.ANSWERED)
    assert await stats(world) == [(date(2026, 12, 7), "RUECKFAHRT", "PREIS", scope)]


async def test_skipping_the_reason_keeps_ohne(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    await show(world)

    await reject(world, "MOCK-0003", Decision.AUSSCHLIESSEN_TOUR, RejectionReason.OHNE)

    assert await stats(world) == [(date(2026, 12, 7), "RUECKFAHRT", "OHNE", "TOUR")]
    assert (await actions(world))[-1].action == "GRUND"


async def test_rows_without_an_id_still_add_up(telegram_world: TelegramWorld) -> None:
    """The statistics hold no candidate: an answer completes any row with the same values. The
    sums are right whichever row it is."""
    world = telegram_world
    await show(world)
    first = await shown(world, "MOCK-0003")
    second = await shown(world, "MOCK-0004")
    third = await shown(world, "MOCK-0005")
    for target in (first, second, third):
        await decide(world, target, Decision.ABLEHNEN)

    await decide(world, second, Decision.AUSSCHLIESSEN_ALLE)
    await decide(world, first, Decision.NICHT_AUSSCHLIESSEN)
    await decide(world, second, Decision.GRUND, reason=RejectionReason.ANBIETER)
    await decide(world, first, Decision.GRUND, reason=RejectionReason.STRECKE)

    day = date(2026, 12, 7)
    assert await stats(world) == [
        (day, "RUECKFAHRT", "ANBIETER", "ALLE"),
        (day, "RUECKFAHRT", "OHNE", "KEIN_AUSSCHLUSS"),
        (day, "RUECKFAHRT", "STRECKE", "KEIN_AUSSCHLUSS"),
    ]


async def test_an_answer_to_a_rejection_before_migration_adds_its_row(
    telegram_world: TelegramWorld,
) -> None:
    """A candidate rejected before WP 2.6 has no row yet: the answer writes one."""
    world = telegram_world
    await show(world)
    target = await reject(world, "MOCK-0003")
    async with world.sessions() as session, session.begin():
        for row in (await session.scalars(select(RejectionStat))).all():
            await session.delete(row)

    await decide(world, target, Decision.AUSSCHLIESSEN_TOUR)

    assert await stats(world) == [(date(2026, 12, 7), "RUECKFAHRT", "OHNE", "TOUR")]


async def test_the_day_is_the_day_of_the_rejection(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    await show(world)
    target = await reject(world, "MOCK-0003")
    world.clock.advance(hours=21)  # 08.12., 07:00 in Berlin

    await decide(world, target, Decision.AUSSCHLIESSEN_TOUR)
    await decide(world, target, Decision.GRUND, reason=RejectionReason.ZEIT)

    assert await stats(world) == [(date(2026, 12, 7), "RUECKFAHRT", "ZEIT", "TOUR")]


# --- order, state, rights and idempotency -------------------------------------------------------


async def test_the_questions_come_in_their_order(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    await show(world)
    open_one = await shown(world, "MOCK-0004")
    target = await reject(world, "MOCK-0003")

    early = await decide(world, target, Decision.GRUND, reason=RejectionReason.PREIS)
    not_rejected = await decide(world, open_one, Decision.AUSSCHLIESSEN_TOUR)

    assert (early.result, early.reason) == (ActionResult.INVALID_STATE, decisions.ANSWERED)
    assert (not_rejected.result, not_rejected.reason, not_rejected.status) == (
        ActionResult.INVALID_STATE,
        None,
        CandidateStatus.GEMELDET,
    )
    assert await rows(world, Exclusion) == []
    assert await stats(world) == [(date(2026, 12, 7), "RUECKFAHRT", "OHNE", "KEIN_AUSSCHLUSS")]
    invalid = await events(world, "ACTION_INVALID_STATE")
    assert [e.details["action"] for e in invalid] == ["GRUND", "AUSSCHLIESSEN_TOUR"]


async def test_each_question_needs_its_right(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    await show(world)
    target = await reject(world, "MOCK-0003")
    member = await person(world, MEMBER_TELEGRAM_ID)

    results = [
        await decide(world, target, decision, who=MEMBER_TELEGRAM_ID)
        for decision in (Decision.AUSSCHLIESSEN_TOUR, Decision.AUSSCHLIESSEN_ALLE)
    ]

    assert [(r.result, r.reason) for r in results] == [(ActionResult.DENIED, "NOT_ALLOWED")] * 2
    assert await rows(world, Exclusion) == []
    denied = [r for r in await actions(world) if r.result == "DENIED"]
    assert [(r.action, r.person_id, r.source) for r in denied] == [
        ("AUSSCHLIESSEN_TOUR", member, "WEB"),
        ("AUSSCHLIESSEN_ALLE", member, "WEB"),
    ]
    assert len(await events(world, "ACTION_DENIED")) == 2


async def test_the_same_token_twice_excludes_once(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    await show(world)
    target = await reject(world, "MOCK-0003")
    one_time = key()

    first = await decide(world, target, Decision.AUSSCHLIESSEN_ALLE, one_time=one_time)
    second = await decide(world, target, Decision.AUSSCHLIESSEN_ALLE, one_time=one_time)

    assert [first.result, second.result] == [ActionResult.APPLIED, ActionResult.DUPLICATE]
    assert len(await rows(world, Exclusion)) == 1
    assert len(await events(world, "ACTION_DUPLICATE")) == 1


async def test_a_token_of_another_form_is_refused(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    await show(world)
    target = await reject(world, "MOCK-0003")

    result = await offer_actions.decide(
        world.sessions, world.clock, await person(world), target.id, Decision.GRUND, None
    )

    assert (result.result, result.reason) == (ActionResult.DENIED, offer_actions.INVALID_TOKEN)


async def test_a_gap_without_a_tour_cannot_be_excluded_for_its_tour(
    telegram_world: TelegramWorld,
) -> None:
    world = telegram_world
    await show(world)
    target = await reject(world, "MOCK-0003")
    async with world.sessions() as session, session.begin():
        await session.execute(update(Gap).where(Gap.id == target.gap_id).values(tour_id=None))

    result = await decide(world, target, Decision.AUSSCHLIESSEN_TOUR)

    assert (result.result, result.reason) == (ActionResult.INVALID_STATE, decisions.NO_TOUR)
    assert await rows(world, Exclusion) == []


# --- criterion 11: excluded offers do not come back, others only when changed ------------------


async def test_an_offer_excluded_for_the_tour_stays_away_in_new_gaps(
    telegram_world: TelegramWorld,
) -> None:
    """J75: "Nur diese Tour" holds for the gap derived again after a withdrawal."""
    world = telegram_world
    await show(world)
    await reject(world, "MOCK-0003", Decision.AUSSCHLIESSEN_TOUR)

    await reshown_in_new_gap(world)

    newest, gap = (await candidates(world, "MOCK-0003"))[-1]
    assert gap.status == "OFFEN"
    assert (newest.status, newest.outcome) == ("VERWORFEN", "VERWORFEN")
    assert [found["code"] for found in newest.reason_codes] == ["EXCLUDED_BY_ADMIN"]
    assert newest.routing_provider is None  # discarded at stage 0, no routing


async def test_an_offer_excluded_for_all_vehicles_stays_away_everywhere(
    telegram_world: TelegramWorld,
) -> None:
    world = telegram_world
    await show(world)
    await reject(world, "MOCK-0003", Decision.AUSSCHLIESSEN_ALLE)

    counts = await search(world, "T-02")

    t02 = await tour(world, "T-02")
    (there,) = [c for c, g in await candidates(world, "MOCK-0003") if g.tour_id == t02.id]
    assert [found["code"] for found in there.reason_codes] == ["EXCLUDED_BY_ADMIN"]
    assert counts["exclusion"] >= 1


async def test_a_changed_offer_stays_excluded(telegram_world: TelegramWorld) -> None:
    world = telegram_world
    await show(world)
    target = await reject(world, "MOCK-0003", Decision.AUSSCHLIESSEN_TOUR)
    await mark_changed(world, target)

    await search(world)
    await show(world)

    (after,) = [c for c, _ in await candidates(world, "MOCK-0003")]
    assert after.status == "ABGELEHNT"
    assert after.offer_content_hash == "changed-since"  # not evaluated again


async def test_a_rejected_offer_does_not_come_back_unchanged(
    telegram_world: TelegramWorld,
) -> None:
    world = telegram_world
    await show(world)
    await reject(world, "MOCK-0003", Decision.NICHT_AUSSCHLIESSEN)

    counts = await search(world)
    await show(world)

    (after,) = [c for c, _ in await candidates(world, "MOCK-0003")]
    assert after.status == "ABGELEHNT"
    assert counts["exclusion"] >= 1  # ALREADY_NOTIFIED_UNCHANGED


async def test_a_rejected_offer_comes_back_when_it_changes(
    telegram_world: TelegramWorld,
) -> None:
    """DATA_MODEL 5.2: ABGELEHNT (not excluded) -> BEREIT when the content hash changed and the
    rules are met; the dashboard shows it again and it can be rejected again."""
    world = telegram_world
    await show(world)
    target = await reject(world, "MOCK-0003", Decision.NICHT_AUSSCHLIESSEN)
    await mark_changed(world, target)

    await search(world)
    await show(world)

    (after,) = [c for c, _ in await candidates(world, "MOCK-0003")]
    assert after.status == "GEMELDET"
    assert after.offer_content_hash != "changed-since"
    back = [
        (e.status_before, e.status_after)
        for e in await events(world, "CANDIDATE_STATUS_CHANGED")
        if e.candidate_id == after.id
    ]
    assert back[-2:] == [("ABGELEHNT", "BEREIT"), ("BEREIT", "GEMELDET")]
    again = await decide(world, after, Decision.ABLEHNEN)
    assert again.result is ActionResult.APPLIED
    assert len(await stats(world)) == 2


async def test_a_changed_rejected_offer_that_fails_a_rule_stays_rejected(
    telegram_world: TelegramWorld,
) -> None:
    """I99: re-evaluated, but discarded now: it stays ABGELEHNT with the new evaluation."""
    world = telegram_world
    await show(world)
    target = await reject(world, "MOCK-0001", Decision.NICHT_AUSSCHLIESSEN)
    await mark_changed(world, target)
    async with world.sessions() as session, session.begin():  # less room left in the gap
        await session.execute(update(Gap).where(Gap.id == target.gap_id).values(free_kg=500))

    await search(world)

    (after,) = [c for c, _ in await candidates(world, "MOCK-0001")]
    assert (after.status, after.outcome) == ("ABGELEHNT", "VERWORFEN")
    assert "VEH_PAYLOAD_EXCEEDED" in [found["code"] for found in after.reason_codes]
    assert after.offer_content_hash != "changed-since"


async def test_nein_holds_only_for_the_gap(telegram_world: TelegramWorld) -> None:
    """J76: in the gap derived again after a withdrawal it is a new hit, even unchanged."""
    world = telegram_world
    await show(world)
    await reject(world, "MOCK-0003", Decision.NICHT_AUSSCHLIESSEN)

    await reshown_in_new_gap(world)

    statuses = [(c.status, g.status) for c, g in await candidates(world, "MOCK-0003")]
    assert statuses == [("ABGELEHNT", "ERSETZT"), ("GEMELDET", "OFFEN")]


# --- retention: exclusions go with their offer (DATA_MODEL 6) ------------------------------------


async def test_exclusions_go_with_the_deletion_of_their_offer(
    telegram_world: TelegramWorld,
) -> None:
    world = telegram_world
    await show(world)
    await reject(world, "MOCK-0003", Decision.AUSSCHLIESSEN_ALLE)
    await reject(world, "MOCK-0004", Decision.AUSSCHLIESSEN_TOUR)
    excluded = await offer(world, "MOCK-0003")
    deadline = excluded.retention_until

    async with world.sessions() as session, session.begin():
        before = await delete_expired(session, FixedClock(deadline.replace(hour=0)), log=LOG)
    assert before.exclusions_deleted == 0
    assert len(await rows(world, Exclusion)) == 2

    async with world.sessions() as session, session.begin():
        report = await delete_expired(session, FixedClock(deadline), log=LOG)

    assert report.exclusions_deleted == 2
    assert await rows(world, Exclusion) == []
    assert len(await stats(world)) == 2  # the statistics stay without limit
    async with world.sessions() as session:
        erased = await session.get(Offer, excluded.id)
    assert erased is not None and erased.deleted_at is not None


async def test_an_exclusion_lives_as_long_as_its_offer(telegram_world: TelegramWorld) -> None:
    """An offer seen again with a later loading day keeps its exclusion until its new end."""
    world = telegram_world
    await show(world)
    await reject(world, "MOCK-0003", Decision.AUSSCHLIESSEN_ALLE)
    first_end = (await offer(world, "MOCK-0003")).retention_until
    async with world.sessions() as session, session.begin():
        await session.execute(
            update(Offer)
            .where(Offer.public_id == "MOCK-0003")
            .values(retention_until=datetime(2026, 12, 10, 23, 0, tzinfo=UTC))
        )

    async with world.sessions() as session, session.begin():
        report = await delete_expired(session, FixedClock(first_end), log=LOG)

    assert report.exclusions_deleted == 0
    assert len(await rows(world, Exclusion)) == 1
