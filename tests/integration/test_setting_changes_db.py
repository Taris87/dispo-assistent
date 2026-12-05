"""Changing settings and their preview as use cases (WP 2.8): version, audit and admin action per
change, rejection of wrong values and missing rights, vehicle and tour values, gaps derived again
at once (J87), and a preview that stores nothing (RULES.md rule 4, I114)."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.audit.models import AuditEvent
from dispo_assistent.matching.models import Candidate
from dispo_assistent.matching.preview import PreviewChange
from dispo_assistent.offers.models import Offer
from dispo_assistent.persons.models import Person
from dispo_assistent.routing.models import RouteCache
from dispo_assistent.settings.models import Setting
from dispo_assistent.settings.schemas import SettingScope
from dispo_assistent.settings.service import SettingsService
from dispo_assistent.telegram.models import AdminActionRecord
from dispo_assistent.tours.models import Gap, Tour
from dispo_assistent.worker.setting_changes import (
    NO_TOUR_VALUE,
    NOT_CHANGEABLE,
    NOT_REMOVABLE,
    SettingChange,
    Target,
    change_settings,
)
from dispo_assistent.worker.setting_preview import preview
from dispo_assistent.worker.web_actions import Outcome
from tests.integration.conftest import ADMIN_TELEGRAM_ID, MEMBER_TELEGRAM_ID, TelegramWorld

pytestmark = pytest.mark.integration


async def _person(session: AsyncSession, telegram_user_id: int) -> uuid.UUID:
    found = await session.scalar(
        select(Person.id).where(Person.telegram_user_id == telegram_user_id)
    )
    assert found is not None
    return found


async def _tour(session: AsyncSession, ref: str = "SEED:T-01") -> Tour:
    tour = await session.scalar(select(Tour).where(Tour.source_ref == ref))
    assert tour is not None
    return tour


async def _count(session: AsyncSession, model: Any, *where: Any) -> int:
    return int(await session.scalar(select(func.count()).select_from(model).where(*where)) or 0)


async def _actions(session: AsyncSession) -> list[AdminActionRecord]:
    return list(
        (
            await session.scalars(
                select(AdminActionRecord).order_by(
                    AdminActionRecord.received_at, AdminActionRecord.id
                )
            )
        ).all()
    )


async def test_every_change_is_a_new_version_with_audit_and_admin_action(
    telegram_world: TelegramWorld,
) -> None:
    async with telegram_world.sessions() as session, session.begin():
        admin = await _person(session, ADMIN_TELEGRAM_ID)
        before = await SettingsService(session, telegram_world.clock).current_version()
        result = await change_settings(
            session,
            telegram_world.clock,
            admin,
            Target(),
            [
                SettingChange("corridor.max_distance_km", 40.0),
                SettingChange("detour.max_km", 100.0),  # the current value: nothing written
                SettingChange("planning.working_days", [1, 2, 3, 4, 5, 6]),
            ],
            {},
        )
    assert result.outcome is Outcome.SAVED
    assert result.saved == ("corridor.max_distance_km", "planning.working_days")
    async with telegram_world.sessions() as session:
        service = SettingsService(session, telegram_world.clock)
        corridor = await service.require("corridor.max_distance_km")
        days = await service.require("planning.working_days")
        assert (corridor.value, corridor.changed_by) == (40.0, admin)
        assert days.value == [1, 2, 3, 4, 5, 6]
        assert {corridor.version, days.version} == {before + 1, before + 2}
        events = (
            await session.scalars(
                select(AuditEvent).where(
                    AuditEvent.event_type == "SETTING_CHANGED", AuditEvent.actor_id == admin
                )
            )
        ).all()
        assert sorted(event.details["key"] for event in events) == [
            "corridor.max_distance_km",
            "planning.working_days",
        ]
        assert {event.actor_type for event in events} == {"WEB"}
        actions = await _actions(session)
        assert [(a.action, a.result, a.source) for a in actions] == [
            ("EINSTELLUNG_AENDERN", "APPLIED", "WEB")
        ] * 2
        assert {a.payload["key"] for a in actions} == {
            "corridor.max_distance_km",
            "planning.working_days",
        }


async def test_wrong_values_are_rejected_and_nothing_is_written(
    telegram_world: TelegramWorld,
) -> None:
    async with telegram_world.sessions() as session, session.begin():
        admin = await _person(session, ADMIN_TELEGRAM_ID)
        versions = await _count(session, Setting)
        result = await change_settings(
            session,
            telegram_world.clock,
            admin,
            Target(),
            [
                SettingChange("corridor.max_distance_km", 0.0),
                SettingChange("search.interval_min", 15),  # fine, but the form is rejected
                SettingChange("telegram.fields", ["gap_type"]),
                SettingChange("detour.max_km", remove=True),
            ],
            {"notify.results_per_run": "Bitte eine ganze Zahl eingeben."},
        )
        assert result.outcome is Outcome.INVALID
        assert result.errors == {
            "corridor.max_distance_km": "Bitte einen Wert über 0 eingeben.",
            "telegram.fields": NOT_CHANGEABLE,
            "detour.max_km": NOT_REMOVABLE,
            "notify.results_per_run": "Bitte eine ganze Zahl eingeben.",
        }
        assert await _count(session, Setting) == versions
        assert await _actions(session) == []


async def test_a_person_without_the_right_is_refused_with_audit(
    telegram_world: TelegramWorld,
) -> None:
    async with telegram_world.sessions() as session, session.begin():
        member = await _person(session, MEMBER_TELEGRAM_ID)
        versions = await _count(session, Setting)
        result = await change_settings(
            session,
            telegram_world.clock,
            member,
            Target(),
            [SettingChange("corridor.max_distance_km", 40.0)],
            {},
        )
        refused = await preview(
            session,
            telegram_world.clock,
            member,
            Target(),
            {"corridor.max_distance_km": 40.0},
            {},
        )
    assert result.outcome is Outcome.DENIED
    assert refused.outcome is Outcome.DENIED
    async with telegram_world.sessions() as session:
        assert await _count(session, Setting) == versions
        actions = await _actions(session)
        assert [(a.action, a.result, a.person_id) for a in actions] == [
            ("EINSTELLUNG_AENDERN", "DENIED", member)
        ] * 2
        denied = await _count(
            session,
            AuditEvent,
            AuditEvent.event_type == "ACTION_DENIED",
            AuditEvent.actor_id == member,
        )
        assert denied == 2


async def test_a_vehicle_value_applies_to_its_tours_and_can_be_removed_again(
    telegram_world: TelegramWorld,
) -> None:
    async with telegram_world.sessions() as session, session.begin():
        admin = await _person(session, ADMIN_TELEGRAM_ID)
        tour = await _tour(session)
        vehicle = Target(SettingScope.VEHICLE, tour.vehicle_id)
        saved = await change_settings(
            session,
            telegram_world.clock,
            admin,
            vehicle,
            [SettingChange("detour.max_km", 60.0), SettingChange("notify.results_per_run", 5)],
            {},
        )
        assert saved.outcome is Outcome.SAVED
        service = SettingsService(session, telegram_world.clock)
        found = await service.require("detour.max_km", vehicle_id=tour.vehicle_id, tour_id=tour.id)
        assert (found.value, found.scope) == (60.0, SettingScope.VEHICLE)
        assert (await service.require("detour.max_km")).value == 100

        tour_only = await change_settings(
            session,
            telegram_world.clock,
            admin,
            Target(SettingScope.TOUR, tour.id),
            [SettingChange("notify.results_per_run", 2)],
            {},
        )
        assert tour_only.errors == {"notify.results_per_run": NO_TOUR_VALUE}

        removed = await change_settings(
            session,
            telegram_world.clock,
            admin,
            vehicle,
            [SettingChange("detour.max_km", remove=True)],
            {},
        )
        assert removed.saved == ("detour.max_km",)
        again = await change_settings(
            session,
            telegram_world.clock,
            admin,
            vehicle,
            [SettingChange("detour.max_km", remove=True)],
            {},
        )
        assert again.outcome is Outcome.UNCHANGED, "nothing left to remove"
        found = await service.require("detour.max_km", vehicle_id=tour.vehicle_id, tour_id=tour.id)
        assert (found.value, found.scope) == (100, SettingScope.GLOBAL)
        assert [a.payload["removed"] for a in await _actions(session)] == [False, False, True]


async def test_an_unknown_vehicle_or_tour_is_not_found(telegram_world: TelegramWorld) -> None:
    async with telegram_world.sessions() as session, session.begin():
        admin = await _person(session, ADMIN_TELEGRAM_ID)
        for target in (
            Target(SettingScope.VEHICLE, uuid.uuid4()),
            Target(SettingScope.TOUR, uuid.uuid4()),
        ):
            result = await change_settings(
                session,
                telegram_world.clock,
                admin,
                target,
                [SettingChange("detour.max_km", 60.0)],
                {},
            )
            assert result.outcome is Outcome.NOT_FOUND
            shown = await preview(
                session, telegram_world.clock, admin, target, {"detour.max_km": 60.0}, {}
            )
            assert shown.outcome is Outcome.NOT_FOUND


async def test_a_new_start_buffer_derives_the_gaps_again_at_once(
    telegram_world: TelegramWorld,
) -> None:
    async with telegram_world.sessions() as session:
        tour = await _tour(session)
        old = await session.scalar(select(Gap).where(Gap.tour_id == tour.id, Gap.status == "OFFEN"))
        assert old is not None and old.earliest_start is not None
    telegram_world.clock.advance(minutes=5)
    async with telegram_world.sessions() as session, session.begin():
        admin = await _person(session, ADMIN_TELEGRAM_ID)
        result = await change_settings(
            session,
            telegram_world.clock,
            admin,
            Target(),
            [SettingChange("gaps.start_buffer_min", 90)],
            {},
        )
    assert result.outcome is Outcome.SAVED
    assert result.refreshed_vehicles >= 1
    async with telegram_world.sessions() as session:
        gaps = (await session.scalars(select(Gap).where(Gap.tour_id == tour.id))).all()
        replaced = next(gap for gap in gaps if gap.id == old.id)
        current = [gap for gap in gaps if gap.status == "OFFEN"]
        assert replaced.status == "ERSETZT"
        assert len(current) == 1
        assert current[0].earliest_start == old.earliest_start + timedelta(minutes=60)
        searched = await _tour(session)
        assert searched.next_search_at == telegram_world.clock.now(), "searched right away"
        assert (
            await _count(
                session,
                AuditEvent,
                AuditEvent.event_type == "GAPS_RECALCULATED",
                AuditEvent.tour_id == tour.id,
            )
            >= 1
        )


async def test_a_rule_value_leaves_the_gaps_alone(telegram_world: TelegramWorld) -> None:
    async with telegram_world.sessions() as session, session.begin():
        admin = await _person(session, ADMIN_TELEGRAM_ID)
        gaps = await _count(session, Gap)
        result = await change_settings(
            session,
            telegram_world.clock,
            admin,
            Target(),
            [SettingChange("detour.max_km", 80.0)],
            {},
        )
        assert result.refreshed_vehicles == 0
        assert await _count(session, Gap) == gaps


# --- preview --------------------------------------------------------------------------------


async def _snapshot(session: AsyncSession) -> dict[str, Any]:
    candidates = (
        await session.execute(
            select(
                Candidate.id,
                Candidate.status,
                Candidate.evaluated_at,
                Candidate.settings_version,
            ).order_by(Candidate.id)
        )
    ).all()
    gaps = (await session.execute(select(Gap.id, Gap.status).order_by(Gap.id))).all()
    return {
        "settings": await _count(session, Setting),
        "audit": await _count(session, AuditEvent),
        "actions": await _count(session, AdminActionRecord),
        "routes": await _count(session, RouteCache),
        "candidates": [tuple(row) for row in candidates],
        "gaps": [tuple(row) for row in gaps],
        "next_search": [
            tuple(row)
            for row in (
                await session.execute(select(Tour.id, Tour.next_search_at).order_by(Tour.id))
            ).all()
        ],
    }


async def test_the_preview_changes_nothing(telegram_world: TelegramWorld) -> None:
    async with telegram_world.sessions() as session:
        before = await _snapshot(session)
    async with telegram_world.sessions() as session, session.begin():
        admin = await _person(session, ADMIN_TELEGRAM_ID)
        result = await preview(
            session,
            telegram_world.clock,
            admin,
            Target(),
            {
                "gaps.start_buffer_min": 1440,
                "time.pickup_buffer_min": 120,
                "time.delivery_buffer_min": 1440,
                "detour.max_km": 0.0,
                "detour.max_percent": 0.0,
                "corridor.max_distance_km": 150.0,
            },
            {},
        )
    assert result.outcome is None
    assert result.total == 14
    async with telegram_world.sessions() as session:
        assert await _snapshot(session) == before


async def test_a_later_start_shows_the_hits_that_would_drop_out(
    telegram_world: TelegramWorld,
) -> None:
    async with telegram_world.sessions() as session:
        admin = await _person(session, ADMIN_TELEGRAM_ID)
        result = await preview(
            session, telegram_world.clock, admin, Target(), {"gaps.start_buffer_min": 1440}, {}
        )
    assert result.counts == {PreviewChange.UNCHANGED: 10, PreviewChange.DROPPED: 4}
    assert {row.change for row in result.rows} == {PreviewChange.DROPPED}
    assert all(
        "TIME_PICKUP_UNREACHABLE" in {found.code.value for found in row.gained}
        for row in result.rows
    )
    assert {row.plate for row in result.rows} == {"XX-TS 001"}
    assert result.example is not None
    assert result.example.buffer_min == 1440
    assert result.example.start - result.example.unloaded == timedelta(hours=24)


async def test_a_route_that_was_never_computed_leaves_the_result_open(
    telegram_world: TelegramWorld,
) -> None:
    # MOCK-0011 lies 142 km from the gap line: with 150 km it would need routing, which the
    # preview never asks for.
    async with telegram_world.sessions() as session:
        admin = await _person(session, ADMIN_TELEGRAM_ID)
        result = await preview(
            session,
            telegram_world.clock,
            admin,
            Target(),
            {"corridor.max_distance_km": 150.0},
            {},
        )
        opened = [row for row in result.rows if row.change is PreviewChange.OPEN]
        offers = {
            offer.id: offer.public_id for offer in (await session.scalars(select(Offer))).all()
        }
        candidates = {
            c.id: offers[c.offer_id] for c in (await session.scalars(select(Candidate))).all()
        }
    assert [candidates[row.candidate_id] for row in opened] == ["MOCK-0011"]


async def test_a_tour_with_its_own_value_is_not_reached_by_a_global_change(
    telegram_world: TelegramWorld,
) -> None:
    async with telegram_world.sessions() as session, session.begin():
        admin = await _person(session, ADMIN_TELEGRAM_ID)
        tour = await _tour(session)
        await SettingsService(session, telegram_world.clock).set(
            "gaps.start_buffer_min",
            30,
            scope=SettingScope.TOUR,
            scope_id=tour.id,
            changed_by=admin,
        )
    async with telegram_world.sessions() as session:
        result = await preview(
            session,
            telegram_world.clock,
            admin,
            Target(),
            {"gaps.start_buffer_min": 1440},
            {},
        )
    assert result.counts == {PreviewChange.UNCHANGED: 14}
    assert result.example is not None and result.example.buffer_min == 30


async def test_the_preview_rejects_wrong_values_and_keys_without_preview(
    telegram_world: TelegramWorld,
) -> None:
    async with telegram_world.sessions() as session:
        admin = await _person(session, ADMIN_TELEGRAM_ID)
        result = await preview(
            session,
            telegram_world.clock,
            admin,
            Target(),
            {"detour.max_km": -1.0, "search.interval_min": 5, "corridor.max_distance_km": 10.0},
            {"corridor.max_distance_km": "Bitte eine Zahl eingeben."},
        )
    assert result.outcome is Outcome.INVALID
    assert result.errors == {
        "detour.max_km": "Bitte mindestens 0 eingeben.",
        "search.interval_min": "Für diesen Wert gibt es keine Vorschau.",
        "corridor.max_distance_km": "Bitte eine Zahl eingeben.",
    }


async def test_a_value_changed_since_the_form_was_drawn_is_not_overwritten_unseen(
    telegram_world: TelegramWorld,
) -> None:
    async with telegram_world.sessions() as session, session.begin():
        admin = await _person(session, ADMIN_TELEGRAM_ID)
        seen = await SettingsService(session, telegram_world.clock).current_version()
        other = await change_settings(
            session,
            telegram_world.clock,
            admin,
            Target(),
            [SettingChange("detour.max_km", 80.0)],
            {},
            seen_version=seen,
        )
        assert other.outcome is Outcome.SAVED
        stale = await change_settings(
            session,
            telegram_world.clock,
            admin,
            Target(),
            [
                SettingChange("detour.max_km", 100.0),
                SettingChange("corridor.max_distance_km", 30.0),
            ],
            {},
            seen_version=seen,
        )
        assert stale.outcome is Outcome.INVALID
        assert list(stale.errors) == ["detour.max_km"]
        assert "Inzwischen hat jemand diesen Wert geändert" in stale.errors["detour.max_km"]
        same = await change_settings(
            session,
            telegram_world.clock,
            admin,
            Target(),
            [SettingChange("detour.max_km", 80.0), SettingChange("corridor.max_distance_km", 35.0)],
            {},
            seen_version=seen,
        )
        assert same.saved == ("corridor.max_distance_km",), "the same value is no conflict"
        found = await SettingsService(session, telegram_world.clock).require("detour.max_km")
        assert found.value == 80.0
