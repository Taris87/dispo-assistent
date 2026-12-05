"""Table `postal_codes` (DATA_MODEL 3.14): postal code -> point per country, offline, with
source and date. Index on the two-digit Leitregion for PLZ_LEITREGIONEN (stage 3)."""

from __future__ import annotations

from datetime import date

from geoalchemy2 import Geometry
from geoalchemy2.elements import WKBElement
from sqlalchemy import CHAR, Date, Index, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from dispo_assistent.db.base import SRID_WGS84, Base


class PostalCode(Base):
    __tablename__ = "postal_codes"
    __table_args__ = (
        Index("ix_postal_codes_region", "country", text("left(postal_code, 2)")),
        Index("ix_postal_codes_point", "point", postgresql_using="gist"),
    )

    country: Mapped[str] = mapped_column(CHAR(2), primary_key=True)
    postal_code: Mapped[str] = mapped_column(Text, primary_key=True)
    city: Mapped[str] = mapped_column(Text, primary_key=True)
    point: Mapped[WKBElement] = mapped_column(
        Geometry(geometry_type="POINT", srid=SRID_WGS84, spatial_index=False), nullable=False
    )
    source: Mapped[str] = mapped_column(Text, nullable=False)
    source_date: Mapped[date] = mapped_column(Date, nullable=False)
