"""Load a GeoNames postal-code file into `postal_codes`.

    uv run python -m dispo_assistent.geo.load data/postal_codes/DE.txt --source-date 2026-12-01
    uv run python -m dispo_assistent.geo.load --download --country DE --source-date 2026-12-01

The download is a separate, explicit step: the file is open data under CC BY 4.0 and is kept in
the repository together with its source and date (data/postal_codes/README.md).
"""

from __future__ import annotations

import argparse
import io
import urllib.request
import zipfile
from collections.abc import Iterable, Sequence
from datetime import date
from pathlib import Path

from dispo_assistent.core.config import Settings
from dispo_assistent.core.logging import configure_logging, get_logger
from dispo_assistent.core.runtime import run_async
from dispo_assistent.db.engine import create_engine
from dispo_assistent.db.session import session_factory
from dispo_assistent.geo.geonames import PostalCodeRecord, parse_geonames
from dispo_assistent.geo.repository import count_postal_codes, upsert_postal_codes

GEONAMES_ZIP_URL = "https://download.geonames.org/export/zip/{country}.zip"
SOURCE_NAME = "GeoNames postal codes (CC BY 4.0)"
DATA_DIR = Path("data") / "postal_codes"


def download_geonames(country: str, destination_dir: Path = DATA_DIR) -> Path:
    """Fetch `<country>.zip` from GeoNames and store `<country>.txt`; returns the file path."""
    url = GEONAMES_ZIP_URL.format(country=country)
    with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 - fixed https host
        payload = response.read()
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        text = archive.read(f"{country}.txt")
    destination_dir.mkdir(parents=True, exist_ok=True)
    target = destination_dir / f"{country}.txt"
    target.write_bytes(text)
    return target


def read_records(path: Path, *, country: str) -> list[PostalCodeRecord]:
    """Parse the file (synchronously, before any event loop runs)."""
    return list(parse_geonames(path.read_text(encoding="utf-8").splitlines(), country=country))


async def load_records(
    records: Iterable[PostalCodeRecord], *, country: str, source_date: date, settings: Settings
) -> tuple[int, int]:
    """Upsert the records with the application's database connection; returns (written, total)."""
    engine = create_engine(settings)
    try:
        async with session_factory(engine)() as session:
            written = await upsert_postal_codes(
                session, records, source=SOURCE_NAME, source_date=source_date
            )
            await session.commit()
            total = await count_postal_codes(session, country)
    finally:
        await engine.dispose()
    return written, total


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Load GeoNames postal codes into the database.")
    parser.add_argument("file", nargs="?", type=Path, help="GeoNames <country>.txt file")
    parser.add_argument("--country", default="DE", help="ISO country code (default DE)")
    parser.add_argument(
        "--source-date", type=date.fromisoformat, default=None, help="date of the download"
    )
    parser.add_argument(
        "--download", action="store_true", help="download <country>.zip from GeoNames first"
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging("INFO")
    log = get_logger("dispo_assistent.geo")
    path: Path | None = args.file
    source_date: date = args.source_date or date.today()  # noqa: DTZ011 - a calendar date
    if args.download:
        path = download_geonames(args.country)
        log.info("downloaded", file=str(path), url=GEONAMES_ZIP_URL.format(country=args.country))
    if path is None:
        log.error("no file given; pass a path or --download")
        return 2
    records = read_records(path, country=args.country)
    written, total = run_async(
        load_records(records, country=args.country, source_date=source_date, settings=Settings())
    )
    log.info(
        "postal codes loaded", file=str(path), country=args.country, written=written, total=total
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
