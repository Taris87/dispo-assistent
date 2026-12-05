"""Generate docs/REASON_CODES.md from the reason-code catalogue (DATA_MODEL 4.4).

Usage:
    uv run python scripts/generate_reason_codes.py           # write the file
    uv run python scripts/generate_reason_codes.py --check   # exit 1 if the file is out of date
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from dispo_assistent.matching.reasons import catalogue_markdown

DEFAULT_OUTPUT = Path(__file__).resolve().parent.parent / "docs" / "REASON_CODES.md"


def main(argv: Sequence[str] | None = None, out: Callable[[str], None] = print) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--check", action="store_true", help="only compare, do not write")
    args = parser.parse_args(argv)
    target: Path = args.output
    content = catalogue_markdown()
    current = target.read_text(encoding="utf-8") if target.is_file() else None
    if args.check:
        if current != content:
            out(f"{target} is out of date; run scripts/generate_reason_codes.py")
            return 1
        out(f"{target} is up to date")
        return 0
    target.write_text(content, encoding="utf-8", newline="\n")
    out(f"wrote {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
