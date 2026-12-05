"""Vehicle changes from the web app against PostgreSQL (WP 2.2; DATA_MODEL 3.1, 3.12;
RULES.md rules 3 and 8): rights first, the home location only from the postal-code table,
provenance per field with source WEB, exactly one audit event per change."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from dispo_assistent.audit.models import AuditEvent
from dispo_assistent.core.clock import FixedClock
from dispo_assistent.core.ids import new_id
from dispo_assistent.geo.geonames import PostalCodeRecord
from dispo_assistent.geo.repository import upsert_postal_codes
from dispo_assistent.persons.models import Permission, Person
from dispo_assistent.persons.permissions import seed_permissions
from dispo_assistent.persons.schemas import AdminAction, Role
from dispo_assistent.telegram.models import AdminActionRecord
from dispo_assistent.vehicles.models import Vehicle
from dispo_assistent.vehicles.schemas import BodyType, Equipment, VehicleClass, VehicleInput
from dispo_assistent.worker import vehicles as use_cases
from dispo_assistent.worker.vehicles import Outcome

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 7, 9, tzinfo=UTC)
POSTAL_CODES = [
    PostalCodeRecord("DE", "50667", "Köln", 50.9381, 6.9542),
    PostalCodeRecord("DE", "20095", "Hamburg Altstadt", 53.5503, 9.9931),
    # One postal code, two places: the person may name the place.
    PostalCodeRecord("DE", "99998", "TEST-Nord", 51.0, 10.0),
    PostalCodeRecord("DE", "99998", "TEST-Süd", 50.9, 10.0),
]


def vehicle_input(**changes: Any) -> VehicleInput:
    values: dict[str, Any] = {
        "plate": "XX-TS 007",
        "label": "TEST-07",
        "vehicle_class": VehicleClass.VAN,
        "body_type": BodyType.BOX,
        "tzgm_kg": 3500,
        "payload_kg": 1100,
        "loading_meters": Decimal("4.2"),
        "has_tail_lift": True,
        "has_loading_crane": False,
        "equipment": (Equipment.STRAPS,),
        "home_country": "DE",
        "home_postal_code": "50667",
        "countries": ("DE",),
        "working_days": (1, 2, 3, 4, 5),
        "is_active": True,
    }
    values.update(changes)
    return VehicleInput(**values)


async def person(
    session: AsyncSession, role: Role = Role.ADMIN, *, active: bool = True
) -> uuid.UUID:
    row = Person(
        id=new_id(),
        telegram_user_id=None,
        display_name=f"TEST-{role.value}",
        role=role.value,
        is_active=active,
        created_at=NOW,
    )
    session.add(row)
    await session.flush()
    return row.id


@pytest.fixture
async def world(session: AsyncSession) -> tuple[AsyncSession, FixedClock, uuid.UUID]:
    clock = FixedClock(NOW)
    await seed_permissions(session, clock)
    await upsert_postal_codes(session, POSTAL_CODES, source="test", source_date=date(2026, 12, 1))
    return session, clock, await person(session)


async def audit_events(session: AsyncSession, event_type: str) -> list[AuditEvent]:
    return list(
        (
            await session.scalars(
                select(AuditEvent)
                .where(AuditEvent.event_type == event_type)
                .order_by(AuditEvent.occurred_at, AuditEvent.id)
            )
        ).all()
    )


async def admin_actions(session: AsyncSession) -> list[AdminActionRecord]:
    return list(
        (
            await session.scalars(
                select(AdminActionRecord).order_by(
                    AdminActionRecord.received_at, AdminActionRecord.id
                )
            )
        ).all()
    )


async def stored(session: AsyncSession, vehicle_id: uuid.UUID) -> Vehicle:
    vehicle = await session.get(Vehicle, vehicle_id, populate_existing=True)
    assert vehicle is not None
    return vehicle


async def created(
    session: AsyncSession, clock: FixedClock, admin: uuid.UUID, **changes: Any
) -> uuid.UUID:
    result = await use_cases.create(session, clock, admin, vehicle_input(**changes), {})
    assert result.outcome is Outcome.SAVED, result
    assert result.vehicle_id is not None
    return result.vehicle_id


# --- create ----------------------------------------------------------------------------------


async def test_create_stores_every_field_with_web_provenance(world: Any) -> None:
    session, clock, admin = world

    vehicle_id = await created(session, clock, admin)

    vehicle = await stored(session, vehicle_id)
    assert (vehicle.plate, vehicle.label, vehicle.vehicle_class) == ("XX-TS 007", "TEST-07", "VAN")
    assert (vehicle.tzgm_kg, vehicle.payload_kg, vehicle.zgg_kg) == (3500, 1100, None)
    assert vehicle.loading_meters == Decimal("4.20")
    assert (vehicle.has_tail_lift, vehicle.has_loading_crane, vehicle.adr_equipped) == (
        True,
        False,
        None,
    )
    # The list carries the items whose column is true, in catalogue order.
    assert vehicle.equipment == ["TAIL_LIFT", "STRAPS"]
    assert vehicle.home_location == {
        "country": "DE",
        "postal_code": "50667",
        "city": "Köln",
        "precision": "POSTAL_CODE",
    }
    point = (
        await session.execute(
            select(func.ST_X(Vehicle.home_point), func.ST_Y(Vehicle.home_point)).where(
                Vehicle.id == vehicle_id
            )
        )
    ).one()
    assert tuple(point) == pytest.approx((6.9542, 50.9381))
    assert (vehicle.countries, vehicle.working_days, vehicle.is_active) == (
        ["DE"],
        [1, 2, 3, 4, 5],
        True,
    )
    assert vehicle.telegram_topic_id is None
    assert vehicle.created_at == vehicle.updated_at == NOW
    for field in ("plate", "payload_kg", "zgg_kg", "home_location", "home_point", "is_active"):
        assert vehicle.data_sources[field] == {
            "source": "WEB",
            "updated_at": NOW.isoformat(),
            "updated_by": str(admin),
        }, field


async def test_create_writes_one_audit_event_and_one_admin_action(world: Any) -> None:
    session, clock, admin = world

    vehicle_id = await created(session, clock, admin)

    (event,) = await audit_events(session, "VEHICLE_CHANGED")
    assert (event.actor_type, event.actor_id, event.vehicle_id) == ("WEB", admin, vehicle_id)
    assert event.details["created"] is True
    assert event.details["source"] == "WEB"
    assert event.details["changes"]["payload_kg"] == {"before": None, "after": 1100}
    assert event.details["changes"]["loading_meters"] == {"before": None, "after": "4.2"}
    assert "zgg_kg" not in event.details["changes"]  # unknown before and after: no change
    assert await audit_events(session, "ACTION_APPLIED") == []  # exactly one event per change
    (action,) = await admin_actions(session)
    assert (action.source, action.person_id, action.telegram_user_id) == ("WEB", admin, None)
    assert (action.action, action.result, action.vehicle_id) == (
        "FAHRZEUG_ANLEGEN",
        "APPLIED",
        vehicle_id,
    )


async def test_without_postal_code_the_home_stays_unknown(world: Any) -> None:
    session, clock, admin = world
    vehicle_id = await created(session, clock, admin, home_country=None, home_postal_code=None)
    vehicle = await stored(session, vehicle_id)
    assert (vehicle.home_location, vehicle.home_point) == (None, None)


async def test_a_postal_code_outside_the_table_is_refused(world: Any) -> None:
    session, clock, admin = world
    result = await use_cases.create(
        session, clock, admin, vehicle_input(home_postal_code="12345"), {}
    )
    assert result.outcome is Outcome.INVALID
    assert "12345" in result.errors["home_postal_code"]
    assert "PLZ-Tabelle" in result.errors["home_postal_code"]
    assert await session.scalar(select(func.count()).select_from(Vehicle)) == 0
    assert await audit_events(session, "VEHICLE_CHANGED") == []
    assert await admin_actions(session) == []


async def test_the_place_of_a_shared_postal_code_may_be_named(world: Any) -> None:
    session, clock, admin = world
    first = await created(session, clock, admin, home_postal_code="99998")
    named = await created(
        session, clock, admin, plate="XX-TS 008", home_postal_code="99998", home_city="test-süd"
    )
    homes = [(await stored(session, vehicle)).home_location or {} for vehicle in (first, named)]
    assert [home.get("city") for home in homes] == ["TEST-Nord", "TEST-Süd"]  # first by name

    wrong = await use_cases.create(
        session,
        clock,
        admin,
        vehicle_input(plate="XX-TS 009", home_postal_code="99998", home_city="Mainz"),
        {},
    )
    assert wrong.outcome is Outcome.INVALID
    assert "TEST-Nord, TEST-Süd" in wrong.errors["home_city"]


async def test_a_plate_exists_only_once(world: Any) -> None:
    session, clock, admin = world
    await created(session, clock, admin)
    result = await use_cases.create(session, clock, admin, vehicle_input(label="TEST-08"), {})
    assert result.outcome is Outcome.INVALID
    assert "XX-TS 007" in result.errors["plate"]
    assert len(await audit_events(session, "VEHICLE_CHANGED")) == 1


async def test_form_errors_are_handed_back_without_writing(world: Any) -> None:
    session, clock, admin = world
    result = await use_cases.create(session, clock, admin, None, {"payload_kg": "Bitte ..."})
    assert (result.outcome, result.errors) == (Outcome.INVALID, {"payload_kg": "Bitte ..."})
    assert await admin_actions(session) == []


# --- rights ----------------------------------------------------------------------------------


async def test_a_person_without_the_right_is_refused_with_audit(world: Any) -> None:
    session, clock, _admin = world
    member = await person(session, Role.MITGLIED)

    result = await use_cases.create(session, clock, member, vehicle_input(), {})

    assert result.outcome is Outcome.DENIED
    assert await session.scalar(select(func.count()).select_from(Vehicle)) == 0
    (action,) = await admin_actions(session)
    assert (action.source, action.person_id, action.action, action.result) == (
        "WEB",
        member,
        "FAHRZEUG_ANLEGEN",
        "DENIED",
    )
    (event,) = await audit_events(session, "ACTION_DENIED")
    assert (event.actor_type, event.actor_id) == ("WEB", member)
    assert event.details == {"action": "FAHRZEUG_ANLEGEN", "source": "WEB", "reason": "NOT_ALLOWED"}


async def test_rights_are_checked_before_the_input(world: Any) -> None:
    session, clock, _admin = world
    member = await person(session, Role.MITGLIED)
    result = await use_cases.create(session, clock, member, None, {"plate": "Kennzeichen fehlt."})
    assert (result.outcome, result.errors) == (Outcome.DENIED, {})


async def test_a_deactivated_admin_is_refused(world: Any) -> None:
    session, clock, _admin = world
    gone = await person(session, Role.ADMIN, active=False)
    result = await use_cases.create(session, clock, gone, vehicle_input(), {})
    assert result.outcome is Outcome.DENIED
    (event,) = await audit_events(session, "ACTION_DENIED")
    assert event.details["reason"] == "INACTIVE"


async def test_creating_and_changing_are_separate_rights(world: Any) -> None:
    session, clock, admin = world
    vehicle_id = await created(session, clock, admin)
    permission = await session.get(Permission, ("ADMIN", AdminAction.FAHRZEUG_AENDERN.value))
    assert permission is not None
    permission.allowed = False
    await session.flush()

    changed = await use_cases.update(
        session, clock, admin, vehicle_id, vehicle_input(payload_kg=900), {}
    )
    toggled = await use_cases.set_active(session, clock, admin, vehicle_id, active=False)

    assert (changed.outcome, toggled.outcome) == (Outcome.DENIED, Outcome.DENIED)
    assert (await stored(session, vehicle_id)).payload_kg == 1100
    assert [a.action for a in await admin_actions(session) if a.result == "DENIED"] == [
        "FAHRZEUG_AENDERN",
        "FAHRZEUG_AENDERN",
    ]


@pytest.mark.parametrize(
    ("allowed", "expected"),
    [
        ({"FAHRZEUG_ANLEGEN"}, True),
        ({"FAHRZEUG_AENDERN"}, True),
        (set(), False),
    ],
)
async def test_the_list_opens_with_either_vehicle_right(
    world: Any, allowed: set[str], expected: bool
) -> None:
    session, clock, _admin = world
    member = await person(session, Role.MITGLIED)
    for action in allowed:
        permission = await session.get(Permission, ("MITGLIED", action))
        assert permission is not None
        permission.allowed = True
    await session.flush()

    may = await use_cases.may_open(
        session,
        clock,
        member,
        (AdminAction.FAHRZEUG_ANLEGEN, AdminAction.FAHRZEUG_AENDERN),
        page="/fahrzeuge",
    )

    assert may is expected
    denied = await audit_events(session, "ACTION_DENIED")
    if expected:
        assert denied == []
    else:
        (event,) = denied
        assert (event.actor_type, event.actor_id) == ("WEB", member)
        assert event.details == {
            "page": "/fahrzeuge",
            "actions": ["FAHRZEUG_ANLEGEN", "FAHRZEUG_AENDERN"],
            "source": "WEB",
            "reason": "NOT_ALLOWED",
        }
    assert await admin_actions(session) == []  # opening a page is no action


# --- change ----------------------------------------------------------------------------------


async def test_a_cleared_field_becomes_null(world: Any) -> None:
    session, clock, admin = world
    vehicle_id = await created(session, clock, admin)
    clock.advance(minutes=5)

    result = await use_cases.update(
        session,
        clock,
        admin,
        vehicle_id,
        vehicle_input(payload_kg=None, has_tail_lift=None, body_type=None, working_days=None),
        {},
    )

    assert result.outcome is Outcome.SAVED
    vehicle = await stored(session, vehicle_id)
    assert (vehicle.payload_kg, vehicle.has_tail_lift, vehicle.body_type, vehicle.working_days) == (
        None,
        None,
        None,
        None,
    )
    assert vehicle.equipment == ["STRAPS"]  # the tail lift is unknown now, not in the list
    assert vehicle.updated_at == clock.now()
    assert vehicle.data_sources["payload_kg"]["updated_at"] == clock.now().isoformat()
    assert vehicle.data_sources["plate"]["updated_at"] == NOW.isoformat()  # unchanged field


async def test_every_change_writes_exactly_one_audit_event(world: Any) -> None:
    session, clock, admin = world
    vehicle_id = await created(session, clock, admin)

    await use_cases.update(session, clock, admin, vehicle_id, vehicle_input(payload_kg=900), {})
    await use_cases.update(
        session, clock, admin, vehicle_id, vehicle_input(payload_kg=900, tzgm_kg=None), {}
    )

    events = await audit_events(session, "VEHICLE_CHANGED")
    assert len(events) == 3
    assert events[1].details["changes"] == {"payload_kg": {"before": 1100, "after": 900}}
    assert events[1].details["created"] is False
    assert events[2].details["changes"] == {"tzgm_kg": {"before": 3500, "after": None}}
    applied = [a for a in await admin_actions(session) if a.action == "FAHRZEUG_AENDERN"]
    assert [a.payload for a in applied] == [{"fields": ["payload_kg"]}, {"fields": ["tzgm_kg"]}]


async def test_saving_without_a_change_writes_nothing(world: Any) -> None:
    session, clock, admin = world
    vehicle_id = await created(session, clock, admin)

    result = await use_cases.update(session, clock, admin, vehicle_id, vehicle_input(), {})

    assert result.outcome is Outcome.UNCHANGED
    assert len(await audit_events(session, "VEHICLE_CHANGED")) == 1
    assert len(await admin_actions(session)) == 1


async def test_a_new_home_moves_the_home_point(world: Any) -> None:
    session, clock, admin = world
    vehicle_id = await created(session, clock, admin)
    await use_cases.update(
        session, clock, admin, vehicle_id, vehicle_input(home_postal_code="20095"), {}
    )
    vehicle = await stored(session, vehicle_id)
    assert vehicle.home_location is not None
    assert vehicle.home_location["city"] == "Hamburg Altstadt"
    (event,) = (await audit_events(session, "VEHICLE_CHANGED"))[1:]
    assert set(event.details["changes"]) == {"home_location"}
    latitude = await session.scalar(
        select(func.ST_Y(Vehicle.home_point)).where(Vehicle.id == vehicle_id)
    )
    assert latitude == pytest.approx(53.5503)


async def test_the_plate_may_change_but_not_to_another_vehicles(world: Any) -> None:
    session, clock, admin = world
    first = await created(session, clock, admin)
    second = await created(session, clock, admin, plate="XX-TS 008")

    renamed = await use_cases.update(
        session, clock, admin, first, vehicle_input(plate="XX-TS 010"), {}
    )
    taken = await use_cases.update(
        session, clock, admin, second, vehicle_input(plate="XX-TS 010"), {}
    )

    assert renamed.outcome is Outcome.SAVED
    assert (await stored(session, first)).plate == "XX-TS 010"
    assert taken.outcome is Outcome.INVALID
    assert "XX-TS 010" in taken.errors["plate"]


async def test_changing_an_unknown_vehicle_finds_nothing(world: Any) -> None:
    session, clock, admin = world
    missing = new_id()
    assert (
        await use_cases.update(session, clock, admin, missing, vehicle_input(), {})
    ).outcome is Outcome.NOT_FOUND
    assert (
        await use_cases.set_active(session, clock, admin, missing, active=False)
    ).outcome is Outcome.NOT_FOUND
    assert await admin_actions(session) == []


async def test_update_hands_back_form_errors(world: Any) -> None:
    session, clock, admin = world
    vehicle_id = await created(session, clock, admin)
    result = await use_cases.update(session, clock, admin, vehicle_id, None, {"plate": "x"})
    assert (result.outcome, result.errors) == (Outcome.INVALID, {"plate": "x"})


# --- active and inactive ---------------------------------------------------------------------


async def test_deactivating_and_activating_are_changes_with_audit(world: Any) -> None:
    session, clock, admin = world
    vehicle_id = await created(session, clock, admin)

    off = await use_cases.set_active(session, clock, admin, vehicle_id, active=False)
    again = await use_cases.set_active(session, clock, admin, vehicle_id, active=False)
    on = await use_cases.set_active(session, clock, admin, vehicle_id, active=True)

    assert (off.outcome, again.outcome, on.outcome) == (
        Outcome.SAVED,
        Outcome.UNCHANGED,
        Outcome.SAVED,
    )
    assert (off.plate, (await stored(session, vehicle_id)).is_active) == ("XX-TS 007", True)
    changes = [e.details["changes"] for e in await audit_events(session, "VEHICLE_CHANGED")][1:]
    assert changes == [
        {"is_active": {"before": True, "after": False}},
        {"is_active": {"before": False, "after": True}},
    ]
    assert [a.payload for a in await admin_actions(session)][1:] == [
        {"fields": ["is_active"]},
        {"fields": ["is_active"]},
    ]
