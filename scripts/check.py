"""Single quality gate for dispo-assistent.

Runs the same steps locally (Windows) and in CI, in this order:
lock, ruff, format, mypy, imports, test-database, pytest, coverage-core, dependencies,
compose-config, gitleaks-history, gitleaks-worktree.
Every step runs even if an earlier one fails; the exit code is 0 only if all steps passed.

Usage:
    uv run python scripts/check.py            # everything
    uv run python scripts/check.py --list     # step names
    uv run python scripts/check.py --skip gitleaks-history --skip pytest
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# RULES.md rule 10: libraries for browser automation or HTML scraping stay out.
# Names are normalised per PEP 503 (lowercase, runs of "-", "_", "." collapsed to "-").
# lxml is deliberately NOT listed: zeep (SOAP client, stage 4) depends on it.
BLOCKED_DEPENDENCIES: frozenset[str] = frozenset(
    {
        # browser automation
        "selenium",
        "seleniumbase",
        "undetected-chromedriver",
        "playwright",
        "pyppeteer",
        "splinter",
        "helium",
        "nodriver",
        "zendriver",
        "drissionpage",
        "browser-use",
        "mechanize",
        "mechanicalsoup",
        "robobrowser",
        # HTML scraping
        "scrapy",
        "parsel",
        "requests-html",
        "pyquery",
        "beautifulsoup4",
        "bs4",
        "html5lib",
        "selectolax",
        "trafilatura",
        "newspaper3k",
        "extruct",
        "cloudscraper",
        "cfscrape",
    }
)

# PROJECT_PLAN 6 and OPEN_QUESTIONS I5: 100 % branch coverage for the domain core, the
# permission check and the web sign-in (sessions, CSRF, lock; I67); everything else at least
# the `fail_under` in pyproject.toml (85 %).
FULL_COVERAGE_MODULES: tuple[str, ...] = (
    "*/dispo_assistent/tours/*",
    "*/dispo_assistent/search/*",
    "*/dispo_assistent/matching/*",
    "*/dispo_assistent/persons/permissions.py",
    "*/dispo_assistent/web/auth.py",
    "*/dispo_assistent/web/security.py",
    "*/dispo_assistent/web/passwords.py",
)

_REQUIREMENT_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
_NAME_SEPARATORS = re.compile(r"[-_.]+")

Printer = Callable[[str], None]
Runner = Callable[[Sequence[str], Path], int]
ToolResolver = Callable[[str], str]


# ---------------------------------------------------------------------------
# Dependency blocklist
# ---------------------------------------------------------------------------
def normalize_name(name: str) -> str:
    """Normalise a distribution name as PEP 503 does."""
    return _NAME_SEPARATORS.sub("-", name.strip()).lower()


def _requirement_name(spec: str) -> str | None:
    match = _REQUIREMENT_NAME.match(spec)
    return match.group(1) if match else None


def dependency_names_from_pyproject(text: str) -> set[str]:
    """Normalised names from [project].dependencies, optional-dependencies and dependency-groups."""
    data = tomllib.loads(text)
    project = data.get("project", {})
    specs: list[object] = list(project.get("dependencies", []))
    for extra in project.get("optional-dependencies", {}).values():
        specs.extend(extra)
    for group in data.get("dependency-groups", {}).values():
        specs.extend(group)

    names: set[str] = set()
    for spec in specs:
        if not isinstance(spec, str):
            continue  # e.g. {include-group = "..."} entries
        name = _requirement_name(spec)
        if name is not None:
            names.add(normalize_name(name))
    return names


def package_names_from_uv_lock(text: str) -> set[str]:
    """Normalised names of every package in uv.lock, including transitive ones."""
    data = tomllib.loads(text)
    return {normalize_name(str(pkg["name"])) for pkg in data.get("package", []) if "name" in pkg}


def find_blocked_dependencies(
    names: Iterable[str], blocklist: frozenset[str] = BLOCKED_DEPENDENCIES
) -> list[str]:
    """Sorted, normalised names that appear on the blocklist."""
    return sorted({normalize_name(name) for name in names} & blocklist)


def check_dependencies(root: Path = ROOT, out: Printer = print) -> int:
    """Return 1 if pyproject.toml or uv.lock names a blocked dependency, else 0."""
    names = dependency_names_from_pyproject((root / "pyproject.toml").read_text(encoding="utf-8"))
    lock = root / "uv.lock"
    if lock.is_file():
        names |= package_names_from_uv_lock(lock.read_text(encoding="utf-8"))
    blocked = find_blocked_dependencies(names)
    if blocked:
        out("blocked dependencies found (RULES.md rule 10): " + ", ".join(blocked))
        return 1
    out(f"{len(names)} dependency names checked against the blocklist, none blocked")
    return 0


# ---------------------------------------------------------------------------
# Test database
# ---------------------------------------------------------------------------
def check_test_database(env: Mapping[str, str] = os.environ, out: Printer = print) -> int:
    """Fail clearly when the integration tests would be skipped.

    The worker guarantees (SKIP LOCKED, restart), migrations and repositories are only tested
    against PostGIS, and the coverage thresholds count those tests. Without TEST_DATABASE_URL the
    gate would be green for the wrong reason (OPEN_QUESTIONS I43).
    """
    url = env.get("TEST_DATABASE_URL", "")
    if not url:
        out(
            "TEST_DATABASE_URL is not set: integration tests would be skipped. "
            "Start the db container and set it (README, 'Integrationstests lokal')."
        )
        return 1
    if not url.startswith("postgresql+psycopg://"):
        out("TEST_DATABASE_URL must start with postgresql+psycopg://")
        return 1
    out("TEST_DATABASE_URL is set; integration tests run against PostGIS")
    return 0


# ---------------------------------------------------------------------------
# Compose configuration
# ---------------------------------------------------------------------------
def check_compose(
    root: Path = ROOT,
    which: Callable[[str], str | None] = shutil.which,
    runner: Runner | None = None,
    out: Printer = print,
) -> int:
    """Validate both shapes against .env.example; skip without docker.

    Dev: compose.yaml plus compose.override.yaml. Server: compose.yaml plus
    ops/compose.server.yaml, as ops/deploy.sh loads them. `docker compose config` needs only the
    CLI plugin, not a running daemon.
    """
    docker = which("docker")
    if docker is None:
        out("skipped: docker not found on PATH")
        return 0
    run = runner or run_command
    for overlay in ("compose.override.yaml", "ops/compose.server.yaml"):
        argv = (
            docker,
            "compose",
            "--env-file",
            ".env.example",
            "-f",
            "compose.yaml",
            "-f",
            overlay,
            "config",
            "--quiet",
        )
        code = run(argv, root)
        if code != 0:
            return code
    return 0


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Step:
    """One check: either an external command (argv) or a Python action returning an exit code."""

    name: str
    argv: tuple[str, ...] | None = None
    action: Callable[[], int] | None = None
    cwd: Path = ROOT

    def __post_init__(self) -> None:
        if (self.argv is None) == (self.action is None):
            raise ValueError(f"step {self.name!r}: give exactly one of argv or action")


@dataclass(frozen=True)
class StepResult:
    step: Step
    returncode: int
    seconds: float


def resolve_tool(name: str) -> str:
    """Executable from the active virtual environment, else from PATH, else the bare name.

    `uv run` exports the path of the running uv binary as UV; use it so the gate works
    even when uv itself is not on PATH inside the environment.
    """
    if name == "uv" and os.environ.get("UV"):
        return os.environ["UV"]
    scripts_dir = Path(sys.executable).parent
    for candidate in (scripts_dir / name, scripts_dir / f"{name}.exe"):
        if candidate.is_file():
            return str(candidate)
    return shutil.which(name) or name


def run_command(argv: Sequence[str], cwd: Path) -> int:
    """Run a command and return its exit code; 127 if the executable does not exist."""
    sys.stdout.flush()
    try:
        return subprocess.run(list(argv), cwd=cwd, check=False).returncode
    except FileNotFoundError:
        print(f"executable not found: {argv[0]}")
        return 127


def build_steps(root: Path = ROOT, tool: ToolResolver = resolve_tool) -> list[Step]:
    """The complete gate. Order matters only for readability; every step always runs."""
    python = sys.executable
    gitleaks = (tool("gitleaks"), "--config", str(root / ".gitleaks.toml"))
    return [
        Step("lock", argv=(tool("uv"), "lock", "--check"), cwd=root),
        Step("ruff", argv=(tool("ruff"), "check", "."), cwd=root),
        Step("format", argv=(tool("ruff"), "format", "--check", "."), cwd=root),
        Step("mypy", argv=(tool("mypy"),), cwd=root),
        Step("imports", argv=(tool("lint-imports"),), cwd=root),
        Step("test-database", action=check_test_database),
        Step("pytest", argv=(python, "-m", "pytest"), cwd=root),
        Step(
            "coverage-core",
            argv=(
                python,
                "-m",
                "coverage",
                "report",
                "--fail-under=100",
                "--include=" + ",".join(FULL_COVERAGE_MODULES),
            ),
            cwd=root,
        ),
        Step("dependencies", action=lambda: check_dependencies(root)),
        Step("compose-config", action=lambda: check_compose(root)),
        Step(
            "gitleaks-history",
            argv=(*gitleaks, "git", "--no-banner", "--redact", "--exit-code", "1", str(root)),
            cwd=root,
        ),
        Step(
            "gitleaks-worktree",
            argv=(*gitleaks, "dir", "--no-banner", "--redact", "--exit-code", "1", str(root)),
            cwd=root,
        ),
    ]


def select_steps(steps: Sequence[Step], skip: set[str]) -> list[Step]:
    return [step for step in steps if step.name not in skip]


def run_steps(
    steps: Sequence[Step], runner: Runner = run_command, out: Printer = print
) -> list[StepResult]:
    """Run every step, never stopping early, and collect the results."""
    results: list[StepResult] = []
    for step in steps:
        out(f"\n=== {step.name} ===")
        started = time.perf_counter()
        if step.argv is not None:
            out("$ " + " ".join(step.argv))
            code = runner(step.argv, step.cwd)
        elif step.action is not None:
            code = step.action()
        else:  # pragma: no cover - prevented by Step.__post_init__
            raise AssertionError(step)
        verdict = "OK" if code == 0 else f"FAIL (exit {code})"
        out(f"--- {step.name}: {verdict}")
        results.append(StepResult(step, code, time.perf_counter() - started))
    return results


def exit_code(results: Sequence[StepResult]) -> int:
    return 0 if all(result.returncode == 0 for result in results) else 1


def summary(results: Sequence[StepResult], out: Printer = print) -> None:
    width = max((len(result.step.name) for result in results), default=4)
    out("\n" + "=" * (width + 22))
    for result in results:
        status = "OK  " if result.returncode == 0 else "FAIL"
        out(f"{result.step.name.ljust(width)}  {status}  {result.seconds:7.1f}s")
    out("=" * (width + 22))
    out("all checks passed" if exit_code(results) == 0 else "some checks FAILED")


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the dispo-assistent quality gate.")
    parser.add_argument(
        "--skip", action="append", default=[], metavar="STEP", help="skip a step (repeatable)"
    )
    parser.add_argument("--list", action="store_true", help="list step names and exit")
    return parser


def main(argv: Sequence[str] | None = None, out: Printer = print) -> int:
    args = build_parser().parse_args(argv)
    steps = build_steps()
    names = {step.name for step in steps}
    if args.list:
        for step in steps:
            out(step.name)
        return 0
    unknown = sorted(set(args.skip) - names)
    if unknown:
        out("unknown step(s): " + ", ".join(unknown) + ". Use --list to see the names.")
        return 2
    results = run_steps(select_steps(steps, set(args.skip)), out=out)
    summary(results, out=out)
    return exit_code(results)


if __name__ == "__main__":
    sys.exit(main())
