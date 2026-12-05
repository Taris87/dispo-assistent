"""Running coroutines from the command line on every platform.

psycopg's async mode needs a selector-based event loop. Linux uses one by default; Windows
defaults to the proactor loop, so entry points go through `run_async` instead of `asyncio.run`.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Coroutine
from typing import Any

WINDOWS = os.name == "nt"


def _loop_factory() -> Callable[[], asyncio.AbstractEventLoop] | None:
    return asyncio.SelectorEventLoop if WINDOWS else None


def run_async[T](coroutine: Coroutine[Any, Any, T]) -> T:
    """Like `asyncio.run`, with a selector loop on Windows."""
    return asyncio.run(coroutine, loop_factory=_loop_factory())


def use_selector_loop_policy() -> None:
    """Make every new event loop a selector loop on Windows (for servers that create their own)."""
    if WINDOWS:
        policy = getattr(asyncio, "WindowsSelectorEventLoopPolicy", None)
        if policy is not None:
            asyncio.set_event_loop_policy(policy())
