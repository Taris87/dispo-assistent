"""Pages load each of their parts on its own (OPEN_QUESTIONS J70).

If a part cannot be loaded, the page still shows: in place of the part a short German note and
a reload symbol (`parts.html`, `load_failed`). The technical details go to the log, never onto
the page. Values that are simply unknown (`None`, RULES.md rule 3) are no load failure; they
show as "unbekannt" where they belong (`parts.html`, `unknown`).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from dispo_assistent.core.logging import get_logger

log = get_logger("dispo_assistent.web")


@dataclass(frozen=True)
class Section[T]:
    value: T | None
    failed: str | None  # the note for the page, None when the part loaded

    @property
    def ok(self) -> bool:
        return self.failed is None


async def load_section[T](name: str, label: str, loader: Callable[[], Awaitable[T]]) -> Section[T]:
    """Load one part of a page; any error becomes a note, the page goes on."""
    try:
        return Section(value=await loader(), failed=None)
    except Exception:
        log.exception("page part failed", section=name)
        return Section(value=None, failed=f"{label} konnten gerade nicht geladen werden.")
