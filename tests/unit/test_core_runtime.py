"""Command-line coroutine runner: selector loop everywhere, result passed through."""

import asyncio

from dispo_assistent.core.runtime import run_async, use_selector_loop_policy


async def _loop_kind_and_value(value: int) -> tuple[bool, int]:
    loop = asyncio.get_running_loop()
    return isinstance(loop, asyncio.SelectorEventLoop), value


def test_run_async_uses_a_selector_loop_and_returns_the_result() -> None:
    assert run_async(_loop_kind_and_value(7)) == (True, 7)


def test_selector_policy_is_idempotent() -> None:
    use_selector_loop_policy()
    use_selector_loop_policy()
    assert run_async(_loop_kind_and_value(1)) == (True, 1)
