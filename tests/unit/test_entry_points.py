"""Entry points load every table model, so the ORM can resolve all foreign keys at flush time.

Runs in a fresh interpreter: inside the test session other tests have imported the models already.
"""

import subprocess
import sys

import pytest

from dispo_assistent.registry import metadata

CHECK = (
    "import importlib, sys; importlib.import_module(sys.argv[1]); "
    "from dispo_assistent.db.base import Base; print(' '.join(sorted(Base.metadata.tables)))"
)


@pytest.mark.parametrize(
    "module",
    [
        "dispo_assistent.main",
        "dispo_assistent.seed",
        "dispo_assistent.bootstrap",
        "dispo_assistent.web.accounts",
    ],
)
def test_entry_point_registers_every_table(module: str) -> None:
    result = subprocess.run(  # noqa: S603 - fixed interpreter and arguments
        [sys.executable, "-c", CHECK, module], capture_output=True, text=True, check=True
    )
    assert set(result.stdout.split()) == set(metadata.tables)
