"""The ordered fetch backends behind `web_fetch`: the next one is asked only when a backend
cannot answer, and the result names the one that did.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from ...domain.ports import PageFetcher
from ._shared import UNAVAILABLE_FETCH

log = logging.getLogger("nora.search")


class FetchChain:
    """`(name, backend)` pairs, tried first to last."""

    def __init__(self, backends: Sequence[tuple[str, PageFetcher]]) -> None:
        self.backends = tuple(backends)

    def first(self) -> FetchChain:
        """The primary backend alone, for a reader that compares one read with the next: another
        extractor's text of an unchanged page would read as a change.
        """
        return FetchChain(self.backends[:1])

    async def fetch(self, *, url: str, max_chars: int | None = None) -> dict[str, Any]:
        """One backend's answer, named. `fallback` says why an earlier one could not answer."""
        out = dict(UNAVAILABLE_FETCH)
        missed = None
        for name, backend in self.backends:
            out = await backend.fetch(url=url, max_chars=max_chars)
            reason = out.pop("reason", "error")
            # A page found missing, refused, empty, erroring or not reached is the answer.
            if out.pop("final", False) or out.get("status") != "unavailable":
                return {**out, "backend": name, **({"fallback": missed} if missed else {})}
            missed = reason
            log.warning("fetch backend %s is unavailable", name)
        return out
