"""scripts/check.py: the single quality gate, including the dependency blocklist."""

import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

import check

ROOT = Path(__file__).resolve().parents[2]

REQUIRED_STEPS = [
    "lock",
    "ruff",
    "format",
    "mypy",
    "imports",
    "test-database",
    "pytest",
    "coverage-core",
    "dependencies",
    "compose-config",
    "gitleaks-history",
    "gitleaks-worktree",
]


def collect() -> tuple[list[str], check.Printer]:
    lines: list[str] = []
    return lines, lines.append


# ---------------------------------------------------------------------------
# Dependency blocklist
# ---------------------------------------------------------------------------
def test_normalize_name_follows_pep_503() -> None:
    assert check.normalize_name("Beautiful_Soup4") == "beautiful-soup4"
    assert check.normalize_name("undetected.ChromeDriver") == "undetected-chromedriver"
    assert check.normalize_name("  Selenium  ") == "selenium"


def test_pyproject_dependency_names_come_from_every_table() -> None:
    text = """
[project]
dependencies = ["httpx>=0.27", "Selenium ; python_version >= '3.12'"]

[project.optional-dependencies]
soap = ["zeep[async]>=4"]

[dependency-groups]
dev = ["pytest>=8", {include-group = "lint"}]
lint = ["ruff==0.1"]
"""
    assert check.dependency_names_from_pyproject(text) == {
        "httpx",
        "selenium",
        "zeep",
        "pytest",
        "ruff",
    }


def test_pyproject_without_dependencies_yields_nothing() -> None:
    assert check.dependency_names_from_pyproject('[project]\nname = "x"\n') == set()


def test_uv_lock_package_names_are_extracted() -> None:
    text = """
version = 1

[[package]]
name = "playwright"
version = "1.0.0"

[[package]]
name = "httpx"
version = "0.27.0"
"""
    assert check.package_names_from_uv_lock(text) == {"playwright", "httpx"}


def test_blocked_dependencies_are_reported_sorted_and_normalised() -> None:
    names = {"httpx", "Selenium", "beautifulsoup4", "lxml", "Playwright"}
    assert check.find_blocked_dependencies(names) == ["beautifulsoup4", "playwright", "selenium"]


def test_lxml_stays_allowed_because_zeep_needs_it() -> None:
    assert check.find_blocked_dependencies({"lxml"}) == []


def test_repository_declares_no_blocked_dependency() -> None:
    names = check.dependency_names_from_pyproject(
        (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    ) | check.package_names_from_uv_lock((ROOT / "uv.lock").read_text(encoding="utf-8"))
    assert check.find_blocked_dependencies(names) == []


def test_check_dependencies_fails_on_blocked_name_in_lock(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\ndependencies = ["httpx"]\n', "utf-8")
    (tmp_path / "uv.lock").write_text('[[package]]\nname = "selenium"\n', "utf-8")
    lines, out = collect()
    assert check.check_dependencies(tmp_path, out=out) == 1
    assert lines == ["blocked dependencies found (RULES.md rule 10): selenium"]


def test_check_dependencies_passes_without_lock_and_without_blocked_names(
    tmp_path: Path,
) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\ndependencies = ["httpx"]\n', "utf-8")
    lines, out = collect()
    assert check.check_dependencies(tmp_path, out=out) == 0
    assert lines == ["1 dependency names checked against the blocklist, none blocked"]


# ---------------------------------------------------------------------------
# Compose configuration
# ---------------------------------------------------------------------------
def test_check_compose_is_skipped_without_docker(tmp_path: Path) -> None:
    lines, out = collect()
    assert check.check_compose(tmp_path, which=lambda _name: None, out=out) == 0
    assert lines == ["skipped: docker not found on PATH"]


def compose_argv(overlay: str) -> tuple[str, ...]:
    return (
        "/usr/bin/docker",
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


def test_check_compose_validates_the_dev_and_the_server_shape(tmp_path: Path) -> None:
    """Dev: compose.yaml plus the override; server: compose.yaml plus ops/compose.server.yaml."""
    seen: list[tuple[Sequence[str], Path]] = []

    def runner(argv: Sequence[str], cwd: Path) -> int:
        seen.append((tuple(argv), cwd))
        return 0

    lines, out = collect()
    code = check.check_compose(tmp_path, which=lambda _n: "/usr/bin/docker", runner=runner, out=out)
    assert code == 0
    assert lines == []
    assert seen == [
        (compose_argv("compose.override.yaml"), tmp_path),
        (compose_argv("ops/compose.server.yaml"), tmp_path),
    ]


def test_check_compose_fails_when_the_server_shape_is_invalid(tmp_path: Path) -> None:
    def runner(argv: Sequence[str], cwd: Path) -> int:
        return 1 if "ops/compose.server.yaml" in argv else 0

    _lines, out = collect()
    code = check.check_compose(tmp_path, which=lambda _n: "/usr/bin/docker", runner=runner, out=out)
    assert code == 1


# ---------------------------------------------------------------------------
# Steps and runner
# ---------------------------------------------------------------------------
def test_step_needs_exactly_one_of_argv_or_action() -> None:
    with pytest.raises(ValueError, match="exactly one"):
        check.Step("both", argv=("x",), action=lambda: 0)
    with pytest.raises(ValueError, match="exactly one"):
        check.Step("neither")


def test_run_steps_keeps_going_after_a_failure_and_reports_it() -> None:
    steps = [
        check.Step("ok", action=lambda: 0),
        check.Step("bad", action=lambda: 1),
        check.Step("ok-too", action=lambda: 0),
    ]
    lines, out = collect()
    results = check.run_steps(steps, out=out)
    assert [(r.step.name, r.returncode) for r in results] == [
        ("ok", 0),
        ("bad", 1),
        ("ok-too", 0),
    ]
    assert check.exit_code(results) == 1
    assert "--- bad: FAIL (exit 1)" in lines
    assert "--- ok-too: OK" in lines


def test_run_steps_passes_argv_and_cwd_to_the_runner(tmp_path: Path) -> None:
    seen: list[tuple[tuple[str, ...], Path]] = []

    def runner(argv: Sequence[str], cwd: Path) -> int:
        seen.append((tuple(argv), cwd))
        return 0

    steps = [check.Step("ruff", argv=("ruff", "check", "."), cwd=tmp_path)]
    results = check.run_steps(steps, runner=runner, out=lambda _line: None)
    assert seen == [(("ruff", "check", "."), tmp_path)]
    assert results[0].returncode == 0
    assert check.exit_code(results) == 0


def test_run_command_returns_the_exit_code_of_the_process(tmp_path: Path) -> None:
    assert check.run_command((sys.executable, "-c", "import sys; sys.exit(3)"), tmp_path) == 3
    assert check.run_command((sys.executable, "-c", "pass"), tmp_path) == 0


def test_run_command_reports_missing_executable_as_127(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert check.run_command(("definitely-not-an-executable-dispo",), tmp_path) == 127
    assert "executable not found" in capsys.readouterr().out


def test_resolve_tool_prefers_the_virtual_environment() -> None:
    resolved = Path(check.resolve_tool("python"))
    assert resolved.parent == Path(sys.executable).parent


def test_resolve_tool_falls_back_to_the_bare_name() -> None:
    assert check.resolve_tool("definitely-not-an-executable-dispo") == (
        "definitely-not-an-executable-dispo"
    )


def test_resolve_tool_uses_uv_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UV", "C:/somewhere/uv.exe")
    assert check.resolve_tool("uv") == "C:/somewhere/uv.exe"


def test_build_steps_contains_every_required_check_in_order() -> None:
    steps = check.build_steps(tool=lambda name: name)
    assert [step.name for step in steps] == REQUIRED_STEPS
    gitleaks_steps = [s for s in steps if s.name.startswith("gitleaks")]
    assert len(gitleaks_steps) == 2
    for step in gitleaks_steps:
        assert step.argv is not None
        assert "--redact" in step.argv
        assert "--config" in step.argv
        assert step.argv[step.argv.index("--config") + 1].endswith(".gitleaks.toml")


def test_select_steps_removes_named_steps_only() -> None:
    steps = check.build_steps(tool=lambda name: name)
    remaining = [s.name for s in check.select_steps(steps, skip={"gitleaks-history", "pytest"})]
    assert remaining == [n for n in REQUIRED_STEPS if n not in {"gitleaks-history", "pytest"}]


def test_summary_lists_each_step_and_the_verdict() -> None:
    steps = [check.Step("alpha", action=lambda: 0), check.Step("beta", action=lambda: 1)]
    results = check.run_steps(steps, out=lambda _line: None)
    lines, out = collect()
    check.summary(results, out=out)
    assert any(line.startswith("alpha") and "OK" in line for line in lines)
    assert any(line.startswith("beta") and "FAIL" in line for line in lines)
    assert lines[-1] == "some checks FAILED"


def test_summary_reports_success() -> None:
    results = check.run_steps([check.Step("alpha", action=lambda: 0)], out=lambda _line: None)
    lines, out = collect()
    check.summary(results, out=out)
    assert lines[-1] == "all checks passed"


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------
def test_main_list_prints_step_names() -> None:
    lines, out = collect()
    assert check.main(["--list"], out=out) == 0
    assert lines == REQUIRED_STEPS


def test_main_rejects_unknown_skip_names() -> None:
    lines, out = collect()
    assert check.main(["--skip", "nope"], out=out) == 2
    assert lines == ["unknown step(s): nope. Use --list to see the names."]


def test_coverage_core_demands_full_coverage_of_the_domain_core() -> None:
    (step,) = [s for s in check.build_steps(tool=lambda name: name) if s.name == "coverage-core"]
    assert step.argv is not None
    assert "--fail-under=100" in step.argv
    include = next(arg for arg in step.argv if arg.startswith("--include="))
    for module in (
        "tours",
        "search",
        "matching",
        "persons/permissions.py",
        "web/auth.py",
        "web/security.py",
        "web/passwords.py",
    ):
        assert module in include


def test_test_database_is_required_for_a_meaningful_gate() -> None:
    lines, out = collect()
    assert check.check_test_database({}, out=out) == 1
    assert "TEST_DATABASE_URL is not set" in lines[-1]
    assert check.check_test_database({"TEST_DATABASE_URL": "sqlite://"}, out=out) == 1
    url = "postgresql+psycopg://user:pw@127.0.0.1:5432/dispo_assistent_test"  # gitleaks:allow
    assert check.check_test_database({"TEST_DATABASE_URL": url}, out=out) == 0
    assert "pw" not in lines[-1]
