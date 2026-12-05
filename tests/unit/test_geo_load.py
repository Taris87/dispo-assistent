"""The postal-code loader: download helper, file reading and the command line (no database)."""

import io
import urllib.request
import zipfile
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from dispo_assistent.geo import load

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "tests" / "fixtures" / "postal_codes" / "DE_sample.txt"


class _FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self) -> bytes:
        return self._payload

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *args: object) -> None:
        return None


def test_download_extracts_the_country_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("DE.txt", SAMPLE.read_bytes())
        archive.writestr("readme.txt", b"ignored")
    seen: list[tuple[str, Any]] = []

    def fake_urlopen(url: str, timeout: float) -> _FakeResponse:
        seen.append((url, timeout))
        return _FakeResponse(buffer.getvalue())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    target = load.download_geonames("DE", tmp_path / "postal_codes")
    assert target == tmp_path / "postal_codes" / "DE.txt"
    assert target.read_bytes() == SAMPLE.read_bytes()
    assert seen == [("https://download.geonames.org/export/zip/DE.zip", 60)]


def test_read_records_parses_the_sample() -> None:
    records = load.read_records(SAMPLE, country="DE")
    assert len(records) >= 12
    assert records[0].postal_code == "20095"


def test_main_without_file_or_download_fails_with_usage_code(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert load.main([]) == 2
    assert "no file given" in capsys.readouterr().out


def test_main_loads_a_file_through_load_records(
    monkeypatch: pytest.MonkeyPatch, clean_env: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)  # Settings() must not pick up a local .env
    clean_env.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/db")
    clean_env.setenv("BOT_ENABLED", "false")
    calls: list[dict[str, Any]] = []

    async def fake_load_records(
        records: Sequence[Any], *, country: str, source_date: Any, settings: Any
    ) -> tuple[int, int]:
        calls.append({"count": len(list(records)), "country": country, "date": source_date})
        return 12, 12

    monkeypatch.setattr(load, "load_records", fake_load_records)
    assert load.main([str(SAMPLE), "--source-date", "2026-12-01"]) == 0
    assert calls == [{"count": 19, "country": "DE", "date": date(2026, 12, 1)}]


def test_parser_defaults() -> None:
    args = load.build_parser().parse_args([])
    assert args.country == "DE"
    assert args.download is False
    assert args.file is None
