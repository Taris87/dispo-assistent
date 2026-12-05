"""initial schema: PostGIS, every stage-1 table, roles and grants

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-01 15:00:00

Tables from DATA_MODEL 3 except exclusions, rejection_stats and vehicle_cost_profiles (later
stages). Enums are text columns with CHECK constraints, ids are UUIDv7 set by the application,
geometries are WGS 84. Roles per DATA_MODEL 8: the migration runs as the migrate role (the
database owner); it creates dispo_assistent_app (DML, audit_events only INSERT/SELECT) and
dispo_assistent_ro (read only) with passwords from DISPO_ASSISTENT_APP_PASSWORD and
DISPO_ASSISTENT_RO_PASSWORD.
The downgrade drops our tables, sequence and grants; it keeps the PostGIS extension and keeps
a role that another database on the same server still depends on.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Sequence
from enum import StrEnum
from typing import Any

import psycopg
import sqlalchemy as sa
from alembic import op
from geoalchemy2 import Geometry
from psycopg import sql
from sqlalchemy.dialects import postgresql as pg

revision: str = "0001_initial_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SRID = 4326
APP_ROLE = "dispo_assistent_app"
RO_ROLE = "dispo_assistent_ro"
APP_ROLE_ENV_NAME = "DISPO_ASSISTENT_APP_PASSWORD"
RO_ROLE_ENV_NAME = "DISPO_ASSISTENT_RO_PASSWORD"


# ---------------------------------------------------------------------------
# Enumerations (DATA_MODEL 4). Listed here so the migration never changes when code evolves.
# ---------------------------------------------------------------------------
class VehicleClass(StrEnum):
    VAN = "VAN"
    TRUCK = "TRUCK"
    OTHER = "OTHER"


class BodyType(StrEnum):
    BOX = "BOX"
    CURTAIN = "CURTAIN"
    PANEL_VAN = "PANEL_VAN"
    FLATBED = "FLATBED"
    OTHER = "OTHER"


class TourStatus(StrEnum):
    AKTIV = "AKTIV"
    VOLL = "VOLL"
    ABGESCHLOSSEN = "ABGESCHLOSSEN"
    STORNIERT = "STORNIERT"


class TourSource(StrEnum):
    EXCHANGE_LOOKUP = "EXCHANGE_LOOKUP"
    DIALOG = "DIALOG"
    TRANSPORT_ORDER = "TRANSPORT_ORDER"


class StopType(StrEnum):
    PICKUP = "PICKUP"
    DELIVERY = "DELIVERY"


class StopOrigin(StrEnum):
    HAUPTTOUR = "HAUPTTOUR"
    ZWISCHENTOUR = "ZWISCHENTOUR"


class GapType(StrEnum):
    RUECKFAHRT = "RUECKFAHRT"
    ZULADUNG = "ZULADUNG"
    ANFAHRT = "ANFAHRT"
    ZWISCHEN_AUFTRAEGEN = "ZWISCHEN_AUFTRAEGEN"
    FREIER_TAG = "FREIER_TAG"


class GapStatus(StrEnum):
    OFFEN = "OFFEN"
    BELEGT = "BELEGT"
    ERSETZT = "ERSETZT"
    ABGELAUFEN = "ABGELAUFEN"


class StartChoice(StrEnum):
    STANDORT = "STANDORT"
    LETZTER_ENTLADEORT = "LETZTER_ENTLADEORT"
    HEIMAT = "HEIMAT"


class SearchTrigger(StrEnum):
    TAKT = "TAKT"
    WEITER_SUCHEN = "WEITER_SUCHEN"
    HAUPTLADUNG = "HAUPTLADUNG"
    TOUR_GEAENDERT = "TOUR_GEAENDERT"


class ProfileType(StrEnum):
    UMKREIS_PAAR = "UMKREIS_PAAR"
    PLZ_LEITREGIONEN = "PLZ_LEITREGIONEN"


class Provider(StrEnum):
    MOCK = "mock"
    EXCHANGE = "exchange"


class CandidateStatus(StrEnum):
    VERWORFEN = "VERWORFEN"
    BEREIT = "BEREIT"
    GEMELDET = "GEMELDET"
    ZURUECKGESTELLT = "ZURUECKGESTELLT"
    UEBERNOMMEN = "UEBERNOMMEN"
    ABGELEHNT = "ABGELEHNT"
    IN_TOUR = "IN_TOUR"
    VERGEBEN = "VERGEBEN"
    ABGELAUFEN = "ABGELAUFEN"


class CandidateOutcome(StrEnum):
    TREFFER = "TREFFER"
    PRUEFFALL = "PRUEFFALL"
    VERWORFEN = "VERWORFEN"


class Role(StrEnum):
    ADMIN = "ADMIN"
    MITGLIED = "MITGLIED"


class AdminAction(StrEnum):
    UEBERNEHMEN = "UEBERNEHMEN"
    ABLEHNEN = "ABLEHNEN"
    AUSSCHLIESSEN_TOUR = "AUSSCHLIESSEN_TOUR"
    AUSSCHLIESSEN_ALLE = "AUSSCHLIESSEN_ALLE"
    NICHT_AUSSCHLIESSEN = "NICHT_AUSSCHLIESSEN"
    GRUND = "GRUND"
    IN_TOUR_UEBERNEHMEN = "IN_TOUR_UEBERNEHMEN"
    MEHR_ANZEIGEN = "MEHR_ANZEIGEN"
    WEITER_SUCHEN = "WEITER_SUCHEN"
    VOLL = "VOLL"
    HAUPTLADUNG_SUCHEN = "HAUPTLADUNG_SUCHEN"
    TOUR_ANLEGEN = "TOUR_ANLEGEN"
    TOUR_AENDERN = "TOUR_AENDERN"
    TOUR_STORNIEREN = "TOUR_STORNIEREN"
    FAHRZEUG_ANLEGEN = "FAHRZEUG_ANLEGEN"
    FAHRZEUG_AENDERN = "FAHRZEUG_AENDERN"
    EINSTELLUNG_AENDERN = "EINSTELLUNG_AENDERN"
    NUTZER_VERWALTEN = "NUTZER_VERWALTEN"
    WOCHE_ABRUFEN = "WOCHE_ABRUFEN"


class ActionResult(StrEnum):
    APPLIED = "APPLIED"
    DUPLICATE = "DUPLICATE"
    DENIED = "DENIED"
    INVALID_STATE = "INVALID_STATE"


class NotificationKind(StrEnum):
    TOUR_KOPF = "TOUR_KOPF"
    TREFFER = "TREFFER"
    PRUEFFALL = "PRUEFFALL"
    FREIER_TAG = "FREIER_TAG"
    WOCHE = "WOCHE"


class NotificationStatus(StrEnum):
    PENDING = "PENDING"
    SENT = "SENT"
    EDITED = "EDITED"
    FAILED = "FAILED"


class SettingScope(StrEnum):
    GLOBAL = "GLOBAL"
    VEHICLE = "VEHICLE"
    TOUR = "TOUR"


class JobType(StrEnum):
    SUCHLAUF = "SUCHLAUF"
    LOESCHUNG = "LOESCHUNG"
    PLANUNGSZIEL = "PLANUNGSZIEL"
    CACHE = "CACHE"


class JobStatus(StrEnum):
    OFFEN = "OFFEN"
    LAEUFT = "LAEUFT"
    ERLEDIGT = "ERLEDIGT"
    FEHLER = "FEHLER"


class AuditEventType(StrEnum):
    TOUR_CREATED = "TOUR_CREATED"
    TOUR_CHANGED = "TOUR_CHANGED"
    TOUR_STATUS_CHANGED = "TOUR_STATUS_CHANGED"
    GAPS_RECALCULATED = "GAPS_RECALCULATED"
    SEARCH_RUN = "SEARCH_RUN"
    SEARCH_FAILED = "SEARCH_FAILED"
    OFFER_SEEN = "OFFER_SEEN"
    OFFER_DELETED = "OFFER_DELETED"
    CANDIDATE_STATUS_CHANGED = "CANDIDATE_STATUS_CHANGED"
    NOTIFICATION_SENT = "NOTIFICATION_SENT"
    NOTIFICATION_FAILED = "NOTIFICATION_FAILED"
    ACTION_APPLIED = "ACTION_APPLIED"
    ACTION_DUPLICATE = "ACTION_DUPLICATE"
    ACTION_DENIED = "ACTION_DENIED"
    ACTION_INVALID_STATE = "ACTION_INVALID_STATE"
    VEHICLE_CHANGED = "VEHICLE_CHANGED"
    SETTING_CHANGED = "SETTING_CHANGED"
    PERMISSION_CHANGED = "PERMISSION_CHANGED"
    USER_ADDED = "USER_ADDED"
    USER_DEACTIVATED = "USER_DEACTIVATED"
    FOREIGN_CHAT_IGNORED = "FOREIGN_CHAT_IGNORED"


class ActorType(StrEnum):
    SYSTEM = "SYSTEM"
    ADMIN = "ADMIN"
    MITGLIED = "MITGLIED"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def enum_check(column: str, enum: type[StrEnum]) -> sa.CheckConstraint:
    quoted = ", ".join(f"'{member.value}'" for member in enum)
    return sa.CheckConstraint(f"{column} IN ({quoted})", name=f"{column}_enum")


def point(name: str, *, nullable: bool = True) -> sa.Column[Any]:
    return sa.Column(
        name, Geometry(geometry_type="POINT", srid=SRID, spatial_index=False), nullable=nullable
    )


def line(name: str, *, nullable: bool = True) -> sa.Column[Any]:
    return sa.Column(
        name,
        Geometry(geometry_type="LINESTRING", srid=SRID, spatial_index=False),
        nullable=nullable,
    )


def tz(name: str, *, nullable: bool = True) -> sa.Column[Any]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def uuid_pk() -> sa.Column[Any]:
    return sa.Column("id", sa.Uuid(), primary_key=True)


def gist(table: str, column: str) -> None:
    op.create_index(f"ix_{table}_{column}", table, [column], postgresql_using="gist")


def _cursor() -> Any:
    dbapi_connection = op.get_bind().connection.dbapi_connection
    if dbapi_connection is None:
        raise RuntimeError("migration needs a live DBAPI connection for role statements")
    return dbapi_connection.cursor()


def _password(env_var: str, role: str) -> str:
    password = os.environ.get(env_var)
    if not password:
        raise RuntimeError(f"{env_var} must be set to create the database role {role}")
    return password


def _ensure_role(cursor: Any, role: str, password: str) -> None:
    cursor.execute(sql.SQL("SELECT 1 FROM pg_roles WHERE rolname = {}").format(sql.Literal(role)))
    if cursor.fetchone() is None:
        cursor.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(password)
            )
        )
    else:
        cursor.execute(
            sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(password)
            )
        )


def create_roles_and_grants() -> None:
    cursor = _cursor()
    _ensure_role(cursor, APP_ROLE, _password(APP_ROLE_ENV_NAME, APP_ROLE))
    _ensure_role(cursor, RO_ROLE, _password(RO_ROLE_ENV_NAME, RO_ROLE))
    cursor.execute("SELECT current_database()")
    database = cursor.fetchone()[0]
    app, ro = sql.Identifier(APP_ROLE), sql.Identifier(RO_ROLE)
    statements = [
        sql.SQL("GRANT CONNECT ON DATABASE {} TO {}, {}").format(sql.Identifier(database), app, ro),
        sql.SQL("GRANT USAGE ON SCHEMA public TO {}, {}").format(app, ro),
        sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}").format(
            app
        ),
        sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(app),
        sql.SQL("REVOKE UPDATE, DELETE, TRUNCATE ON audit_events FROM {}").format(app),
        sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA public TO {}").format(ro),
        sql.SQL(
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
            "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {}"
        ).format(app),
        sql.SQL(
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO {}"
        ).format(app),
        sql.SQL("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO {}").format(
            ro
        ),
    ]
    for statement in statements:
        cursor.execute(statement)


def drop_roles_and_grants() -> None:
    cursor = _cursor()
    for role in (APP_ROLE, RO_ROLE):
        identifier = sql.Identifier(role)
        cursor.execute(
            sql.SQL("SELECT 1 FROM pg_roles WHERE rolname = {}").format(sql.Literal(role))
        )
        if cursor.fetchone() is None:
            continue
        cursor.execute(
            sql.SQL(
                "ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM {}"
            ).format(identifier)
        )
        cursor.execute(
            sql.SQL(
                "ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM {}"
            ).format(identifier)
        )
        cursor.execute(sql.SQL("DROP OWNED BY {}").format(identifier))
        # Roles are cluster-wide: drop only if no other database on the server still uses them.
        cursor.execute("SAVEPOINT drop_role")
        try:
            cursor.execute(sql.SQL("DROP ROLE {}").format(identifier))
        except psycopg.errors.DependentObjectsStillExist:
            cursor.execute("ROLLBACK TO SAVEPOINT drop_role")
            logging.getLogger("alembic.runtime.migration").warning(
                "role %s kept: other databases on this server still depend on it", role
            )
        else:
            cursor.execute("RELEASE SAVEPOINT drop_role")


# ---------------------------------------------------------------------------
# Upgrade
# ---------------------------------------------------------------------------
def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS postgis")
    op.execute(sa.schema.CreateSequence(sa.Sequence("settings_version_seq")))

    op.create_table(
        "postal_codes",
        sa.Column("country", sa.CHAR(2), nullable=False),
        sa.Column("postal_code", sa.Text(), nullable=False),
        sa.Column("city", sa.Text(), nullable=False),
        point("point", nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("source_date", sa.Date(), nullable=False),
        sa.PrimaryKeyConstraint("country", "postal_code", "city"),
    )
    op.create_index(
        "ix_postal_codes_region", "postal_codes", ["country", sa.text("left(postal_code, 2)")]
    )
    gist("postal_codes", "point")

    op.create_table(
        "telegram_users",
        uuid_pk(),
        sa.Column("telegram_user_id", sa.BigInteger(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        tz("created_at", nullable=False),
        tz("deactivated_at"),
        sa.UniqueConstraint("telegram_user_id"),
        enum_check("role", Role),
    )

    op.create_table(
        "vehicles",
        uuid_pk(),
        sa.Column("plate", sa.Text(), nullable=False),
        sa.Column("label", sa.Text()),
        sa.Column("vehicle_class", sa.Text(), nullable=False),
        sa.Column("body_type", sa.Text()),
        sa.Column("tzgm_kg", sa.Integer()),
        sa.Column("zgg_kg", sa.Integer()),
        sa.Column("curb_weight_kg", sa.Integer()),
        sa.Column("payload_kg", sa.Integer()),
        sa.Column("cargo_length_cm", sa.Integer()),
        sa.Column("cargo_width_cm", sa.Integer()),
        sa.Column("cargo_height_cm", sa.Integer()),
        sa.Column("loading_meters", sa.Numeric(5, 2)),
        sa.Column("pallet_capacity_euro", sa.Integer()),
        sa.Column("has_tail_lift", sa.Boolean()),
        sa.Column("tail_lift_capacity_kg", sa.Integer()),
        sa.Column("side_loading", sa.Boolean()),
        sa.Column("has_loading_crane", sa.Boolean()),
        sa.Column("adr_equipped", sa.Boolean()),
        sa.Column("equipment", pg.ARRAY(sa.Text()), nullable=False),
        sa.Column("home_location", pg.JSONB()),
        point("home_point"),
        sa.Column("countries", pg.ARRAY(sa.Text()), nullable=False),
        sa.Column("working_days", pg.ARRAY(sa.Integer())),
        sa.Column("telegram_topic_id", sa.BigInteger()),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("data_sources", pg.JSONB(), nullable=False),
        tz("created_at", nullable=False),
        tz("updated_at", nullable=False),
        sa.UniqueConstraint("plate"),
        enum_check("vehicle_class", VehicleClass),
        enum_check("body_type", BodyType),
    )
    gist("vehicles", "home_point")

    op.create_table(
        "permissions",
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("allowed", sa.Boolean(), nullable=False),
        sa.Column("changed_by", sa.Uuid(), sa.ForeignKey("telegram_users.id")),
        tz("changed_at", nullable=False),
        sa.PrimaryKeyConstraint("role", "action"),
        enum_check("role", Role),
        enum_check("action", AdminAction),
    )

    op.create_table(
        "settings",
        uuid_pk(),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("scope_id", sa.Uuid()),
        sa.Column("value", pg.JSONB(), nullable=False),
        sa.Column(
            "version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("nextval('settings_version_seq')"),
        ),
        tz("valid_from", nullable=False),
        sa.Column("changed_by", sa.Uuid(), sa.ForeignKey("telegram_users.id")),
        sa.Column("comment", sa.Text()),
        sa.UniqueConstraint(
            "key", "scope", "scope_id", "version", postgresql_nulls_not_distinct=True
        ),
        sa.CheckConstraint(
            "(scope = 'GLOBAL') = (scope_id IS NULL)", name="scope_id_matches_scope"
        ),
        enum_check("scope", SettingScope),
    )
    op.create_index("ix_settings_lookup", "settings", ["key", "scope", "scope_id", "version"])

    op.create_table(
        "tours",
        uuid_pk(),
        sa.Column("vehicle_id", sa.Uuid(), sa.ForeignKey("vehicles.id"), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("source_ref", sa.Text()),
        line("route_line"),
        sa.Column("route_provider", sa.Text()),
        tz("route_computed_at"),
        sa.Column("gap_types", pg.ARRAY(sa.Text())),
        sa.Column("search_interval_min", sa.Integer()),
        tz("next_search_at"),
        sa.Column("telegram_message_id", sa.BigInteger()),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("telegram_users.id"), nullable=False),
        sa.Column("confirmed_by", sa.Uuid(), sa.ForeignKey("telegram_users.id")),
        tz("created_at", nullable=False),
        tz("confirmed_at"),
        tz("updated_at", nullable=False),
        enum_check("status", TourStatus),
        enum_check("source", TourSource),
    )
    op.create_index("ix_tours_vehicle_id", "tours", ["vehicle_id"])
    op.create_index("ix_tours_next_search_at", "tours", ["next_search_at"])
    gist("tours", "route_line")

    op.create_table(
        "tour_stops",
        uuid_pk(),
        sa.Column("tour_id", sa.Uuid(), sa.ForeignKey("tours.id"), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("stop_type", sa.Text(), nullable=False),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("candidate_id", sa.Uuid()),
        sa.Column("location", pg.JSONB(), nullable=False),
        point("point"),
        tz("window_start"),
        tz("window_end"),
        sa.Column("load_change_kg", sa.Integer()),
        sa.Column("load_change_ldm", sa.Numeric(5, 2)),
        sa.Column("load_change_pallets", sa.Integer()),
        sa.UniqueConstraint("tour_id", "sequence"),
        enum_check("stop_type", StopType),
        enum_check("origin", StopOrigin),
    )
    gist("tour_stops", "point")

    op.create_table(
        "gaps",
        uuid_pk(),
        sa.Column("tour_id", sa.Uuid(), sa.ForeignKey("tours.id")),
        sa.Column("vehicle_id", sa.Uuid(), sa.ForeignKey("vehicles.id"), nullable=False),
        sa.Column("gap_type", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("start_location", pg.JSONB(), nullable=False),
        sa.Column("end_location", pg.JSONB(), nullable=False),
        point("start_point", nullable=False),
        point("end_point", nullable=False),
        line("line"),
        tz("earliest_start"),
        tz("latest_end"),
        sa.Column("free_kg", sa.Integer()),
        sa.Column("free_ldm", sa.Numeric(5, 2)),
        sa.Column("start_choice", sa.Text()),
        sa.Column("requested_by", sa.Uuid(), sa.ForeignKey("telegram_users.id")),
        tz("created_at", nullable=False),
        enum_check("gap_type", GapType),
        enum_check("status", GapStatus),
        enum_check("start_choice", StartChoice),
    )
    op.create_index("ix_gaps_tour_id", "gaps", ["tour_id"])
    op.create_index("ix_gaps_vehicle_id", "gaps", ["vehicle_id"])
    gist("gaps", "start_point")
    gist("gaps", "end_point")
    gist("gaps", "line")

    op.create_table(
        "search_runs",
        uuid_pk(),
        sa.Column("gap_id", sa.Uuid(), sa.ForeignKey("gaps.id"), nullable=False),
        sa.Column("trigger", sa.Text(), nullable=False),
        sa.Column("profile_type", sa.Text(), nullable=False),
        sa.Column("filter", pg.JSONB(), nullable=False),
        sa.Column("settings_version", sa.Integer(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        tz("started_at", nullable=False),
        tz("finished_at"),
        sa.Column("pages", sa.Integer(), nullable=False),
        sa.Column("offers_found", sa.Integer(), nullable=False),
        sa.Column("candidates_new", sa.Integer(), nullable=False),
        sa.Column("notified", sa.Integer(), nullable=False),
        sa.Column("counts_by_stage", pg.JSONB(), nullable=False),
        sa.Column("error", sa.Text()),
        enum_check("trigger", SearchTrigger),
        enum_check("profile_type", ProfileType),
        enum_check("provider", Provider),
    )
    op.create_index("ix_search_runs_gap_id", "search_runs", ["gap_id"])

    op.create_table(
        "offers",
        uuid_pk(),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("public_id", sa.Text()),
        sa.Column("public_id_hash", sa.Text(), nullable=False),
        sa.Column("deep_link", sa.Text()),
        sa.Column("content_hash", sa.Text(), nullable=False),
        sa.Column("pickup_location", pg.JSONB()),
        sa.Column("delivery_location", pg.JSONB()),
        point("pickup_point"),
        point("delivery_point"),
        tz("pickup_window_start"),
        tz("pickup_window_end"),
        tz("delivery_window_start"),
        tz("delivery_window_end"),
        sa.Column("weight_kg", sa.Integer()),
        sa.Column("loading_meters", sa.Numeric(5, 2)),
        sa.Column("length_cm", sa.Integer()),
        sa.Column("width_cm", sa.Integer()),
        sa.Column("height_cm", sa.Integer()),
        sa.Column("pallets", sa.Integer()),
        sa.Column("pieces", sa.Integer()),
        sa.Column("required_body_types", pg.ARRAY(sa.Text()), nullable=False),
        sa.Column("required_equipment", pg.ARRAY(sa.Text()), nullable=False),
        sa.Column("dangerous_goods", sa.Boolean()),
        sa.Column("price_amount", sa.Numeric(12, 2)),
        sa.Column("price_currency", sa.CHAR(3)),
        sa.Column("provider_company_ref", sa.Text()),
        sa.Column("free_text", sa.Text()),
        sa.Column("data_quality", pg.JSONB(), nullable=False),
        tz("first_seen_at", nullable=False),
        tz("last_seen_at", nullable=False),
        tz("retention_until", nullable=False),
        tz("deleted_at"),
        sa.Column("normalizer_version", sa.Text(), nullable=False),
        sa.UniqueConstraint("source", "public_id_hash"),
        enum_check("source", Provider),
    )
    op.create_index("ix_offers_retention_until", "offers", ["retention_until"])
    gist("offers", "pickup_point")
    gist("offers", "delivery_point")

    op.create_table(
        "offer_raw_payloads",
        uuid_pk(),
        sa.Column("offer_id", sa.Uuid(), sa.ForeignKey("offers.id"), nullable=False),
        tz("fetched_at", nullable=False),
        sa.Column("payload", pg.JSONB(), nullable=False),
        sa.Column("payload_hash", sa.Text(), nullable=False),
        tz("retention_until", nullable=False),
    )
    op.create_index("ix_offer_raw_payloads_offer_id", "offer_raw_payloads", ["offer_id"])
    op.create_index(
        "ix_offer_raw_payloads_retention_until", "offer_raw_payloads", ["retention_until"]
    )

    op.create_table(
        "candidates",
        uuid_pk(),
        sa.Column("offer_id", sa.Uuid(), sa.ForeignKey("offers.id"), nullable=False),
        sa.Column("gap_id", sa.Uuid(), sa.ForeignKey("gaps.id"), nullable=False),
        sa.Column("vehicle_id", sa.Uuid(), sa.ForeignKey("vehicles.id"), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("reason_codes", pg.JSONB(), nullable=False),
        sa.Column("corridor_distance_m", sa.Integer()),
        sa.Column("detour_m", sa.Integer()),
        sa.Column("detour_s", sa.Integer()),
        sa.Column("loaded_m", sa.Integer()),
        sa.Column("revenue_per_km_eur", sa.Numeric(8, 3)),
        sa.Column("time_slack_s", sa.Integer()),
        sa.Column("rank_score", sa.Numeric(6, 4)),
        sa.Column("routing_provider", sa.Text()),
        sa.Column("settings_version", sa.Integer(), nullable=False),
        sa.Column("offer_content_hash", sa.Text(), nullable=False),
        tz("evaluated_at", nullable=False),
        sa.Column("engine_version", sa.Text(), nullable=False),
        sa.UniqueConstraint("offer_id", "gap_id"),
        enum_check("status", CandidateStatus),
        enum_check("outcome", CandidateOutcome),
    )
    op.create_index("ix_candidates_gap_id", "candidates", ["gap_id"])
    op.create_index("ix_candidates_vehicle_id_status", "candidates", ["vehicle_id", "status"])

    op.create_foreign_key(
        "fk_tour_stops_candidate_id_candidates",
        "tour_stops",
        "candidates",
        ["candidate_id"],
        ["id"],
    )

    op.create_table(
        "notifications",
        uuid_pk(),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("candidate_id", sa.Uuid(), sa.ForeignKey("candidates.id")),
        sa.Column("tour_id", sa.Uuid(), sa.ForeignKey("tours.id")),
        sa.Column("vehicle_id", sa.Uuid(), sa.ForeignKey("vehicles.id"), nullable=False),
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("topic_id", sa.BigInteger()),
        sa.Column("message_id", sa.BigInteger()),
        sa.Column("reply_to_message_id", sa.BigInteger()),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("offer_content_hash", sa.Text()),
        sa.Column("fields_sent", pg.ARRAY(sa.Text()), nullable=False),
        tz("sent_at"),
        sa.Column("error", sa.Text()),
        enum_check("kind", NotificationKind),
        enum_check("status", NotificationStatus),
    )
    op.create_index("ix_notifications_candidate_id", "notifications", ["candidate_id"])
    op.create_index("ix_notifications_tour_id", "notifications", ["tour_id"])

    op.create_table(
        "admin_actions",
        uuid_pk(),
        sa.Column("callback_id", sa.Text()),
        sa.Column("telegram_user_id", sa.BigInteger(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("candidate_id", sa.Uuid()),
        sa.Column("tour_id", sa.Uuid()),
        sa.Column("vehicle_id", sa.Uuid()),
        sa.Column("payload", pg.JSONB(), nullable=False),
        sa.Column("result", sa.Text(), nullable=False),
        tz("received_at", nullable=False),
        sa.UniqueConstraint("callback_id"),
        enum_check("action", AdminAction),
        enum_check("result", ActionResult),
    )

    op.create_table(
        "route_cache",
        uuid_pk(),
        sa.Column("waypoints_hash", sa.Text(), nullable=False),
        sa.Column("waypoints", pg.JSONB(), nullable=False),
        sa.Column("profile_hash", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("distance_m", sa.Integer()),
        sa.Column("duration_s", sa.Integer()),
        line("line"),
        sa.Column("profile_supported", sa.Boolean(), nullable=False),
        tz("computed_at", nullable=False),
        tz("expires_at", nullable=False),
        sa.UniqueConstraint("waypoints_hash", "profile_hash", "provider"),
    )
    op.create_index("ix_route_cache_expires_at", "route_cache", ["expires_at"])
    gist("route_cache", "line")

    op.create_table(
        "jobs",
        uuid_pk(),
        sa.Column("job_type", sa.Text(), nullable=False),
        tz("due_at", nullable=False),
        sa.Column("payload", pg.JSONB(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.Text()),
        sa.Column("locked_by", sa.Text()),
        tz("locked_at"),
        enum_check("job_type", JobType),
        enum_check("status", JobStatus),
    )
    op.create_index("ix_jobs_status_due_at", "jobs", ["status", "due_at"])

    op.create_table(
        "audit_events",
        uuid_pk(),
        tz("occurred_at", nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("actor_type", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.Uuid()),
        sa.Column("vehicle_id", sa.Uuid()),
        sa.Column("tour_id", sa.Uuid()),
        sa.Column("gap_id", sa.Uuid()),
        sa.Column("candidate_id", sa.Uuid()),
        sa.Column("offer_id", sa.Uuid()),
        sa.Column("status_before", sa.Text()),
        sa.Column("status_after", sa.Text()),
        sa.Column("reason_codes", pg.JSONB()),
        sa.Column("details", pg.JSONB(), nullable=False),
        enum_check("event_type", AuditEventType),
        enum_check("actor_type", ActorType),
    )
    op.create_index("ix_audit_events_occurred_at", "audit_events", ["occurred_at"])
    op.create_index("ix_audit_events_candidate_id", "audit_events", ["candidate_id"])
    op.create_index("ix_audit_events_tour_id", "audit_events", ["tour_id"])

    create_roles_and_grants()


# ---------------------------------------------------------------------------
# Downgrade
# ---------------------------------------------------------------------------
def downgrade() -> None:
    drop_roles_and_grants()
    op.drop_table("audit_events")
    op.drop_table("jobs")
    op.drop_table("route_cache")
    op.drop_table("admin_actions")
    op.drop_table("notifications")
    op.drop_constraint("fk_tour_stops_candidate_id_candidates", "tour_stops", type_="foreignkey")
    op.drop_table("candidates")
    op.drop_table("offer_raw_payloads")
    op.drop_table("offers")
    op.drop_table("search_runs")
    op.drop_table("gaps")
    op.drop_table("tour_stops")
    op.drop_table("tours")
    op.drop_table("settings")
    op.drop_table("permissions")
    op.drop_table("vehicles")
    op.drop_table("telegram_users")
    op.drop_table("postal_codes")
    op.execute(sa.schema.DropSequence(sa.Sequence("settings_version_seq")))
    # The PostGIS extension stays: it belongs to the database environment (the postgis image
    # installs it with dependants such as postgis_topology), and upgrade() uses IF NOT EXISTS.
