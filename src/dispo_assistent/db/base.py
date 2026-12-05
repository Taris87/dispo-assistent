"""Declarative base, naming convention and the enum-as-text-with-check helper (DATA_MODEL 1, 8)."""

from __future__ import annotations

from enum import StrEnum

from sqlalchemy import CheckConstraint, MetaData
from sqlalchemy.orm import DeclarativeBase

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

SRID_WGS84 = 4326


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def enum_values(enum: type[StrEnum]) -> tuple[str, ...]:
    return tuple(member.value for member in enum)


def enum_check(column: str, enum: type[StrEnum]) -> CheckConstraint:
    """`column IN (...)` over the members of `enum`; enums are text columns, never PG enums."""
    quoted = ", ".join(f"'{value}'" for value in enum_values(enum))
    return CheckConstraint(f"{column} IN ({quoted})", name=f"{column}_enum")
