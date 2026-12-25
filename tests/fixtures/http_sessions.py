"""Close the HTTP sessions a test's clients keep open for their next request."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import aiohttp
import pytest


@pytest.fixture(autouse=True)
async def close_http_sessions(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    """One left open logs an error whenever it is collected, inside whichever test runs then."""
    opened: list[aiohttp.ClientSession] = []
    start = aiohttp.ClientSession.__init__

    def remember(self: aiohttp.ClientSession, *args: Any, **kwargs: Any) -> None:
        start(self, *args, **kwargs)
        opened.append(self)

    monkeypatch.setattr(aiohttp.ClientSession, "__init__", remember)
    yield
    for session in opened:
        await session.close()
