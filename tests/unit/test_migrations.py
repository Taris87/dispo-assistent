"""Migration state helpers read alembic.ini without warnings and report the script head."""

from pathlib import Path

import pytest

from dispo_assistent.db.migrations import head_revision

ROOT = Path(__file__).resolve().parents[2]
HEAD_REVISION = "0011_account_actions"


def test_head_revision_is_the_latest_migration() -> None:
    assert head_revision(ROOT / "alembic.ini") == HEAD_REVISION


def test_head_revision_does_not_depend_on_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert head_revision(ROOT / "alembic.ini") == HEAD_REVISION
