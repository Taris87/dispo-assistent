"""The package scaffold matches ARCHITECTURE.md sections 4.1 and 21."""

import importlib
import tomllib
from pathlib import Path

import pytest

import dispo_assistent

ROOT = Path(__file__).resolve().parents[2]

ARCHITECTURE_MODULES = (
    "core",
    "db",
    "settings",
    "geo",
    "exchange",
    "vehicles",
    "tours",
    "search",
    "offers",
    "matching",
    "routing",
    "economics",
    "telegram",
    "telegram.handlers",
    "persons",
    "web",
    "audit",
    "worker",
    "api",
)


def test_version_matches_pyproject() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert dispo_assistent.__version__ == pyproject["project"]["version"]


@pytest.mark.parametrize("name", ARCHITECTURE_MODULES)
def test_module_from_architecture_exists(name: str) -> None:
    module = importlib.import_module(f"dispo_assistent.{name}")
    assert module.__doc__, f"dispo_assistent.{name} needs a docstring stating its responsibility"


def test_no_module_outside_architecture() -> None:
    package_dir = ROOT / "src" / "dispo_assistent"
    found = sorted(p.name for p in package_dir.iterdir() if p.is_dir() and p.name != "__pycache__")
    expected = sorted(m for m in ARCHITECTURE_MODULES if "." not in m)
    assert found == expected
