"""Keep result ownership while only the history sidecar is temporarily unavailable."""

import asyncio
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import ParamSpec, TypeVar

from firefly_projects import ProjectHistoryUnavailable

P = ParamSpec('P')
T = TypeVar('T')
image_candidate_timeout: ContextVar[asyncio.Timeout | None] = ContextVar('image_candidate_timeout', default=None)


async def settle_with_readable_history(write: Callable[P, Awaitable[T]], *args: P.args, **kwargs: P.kwargs) -> T:
    # Only a blocked local Store write suspends this candidate's deadline. Other
    # candidates and outbound provider/download requests keep their own budgets.
    delay = 0.1
    timeout = image_candidate_timeout.get()
    remaining = None
    try:
        while True:
            try:
                return await write(*args, **kwargs)
            except ProjectHistoryUnavailable:
                if timeout is not None and (deadline := timeout.when()) is not None and not timeout.expired():
                    remaining = max(0.0, deadline - asyncio.get_running_loop().time())
                    timeout.reschedule(None)
                await asyncio.sleep(delay)
                delay = min(1.0, delay * 2)
    finally:
        if remaining is not None and timeout is not None:
            timeout.reschedule(asyncio.get_running_loop().time() + remaining)
