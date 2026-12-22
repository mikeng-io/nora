"""Store whole pages for local slicing and search without repeated egress. Keep them separate
from memory and documents because their words belong to third parties.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

#: How long a fetched page answers reads in its conversation. A conversation
#: is a short-lived context: within it, «the page» is the copy that was
#: fetched, which is also what makes a repeated fetch free.
FETCHED_PAGE_TTL = timedelta(hours=24)


@dataclass(frozen=True)
class FetchedPage:
    """One conversation's materialized copy of one url."""

    conversation_id: str
    url: str
    blob_key: str
    fetched_at: datetime
    expires_at: datetime
    #: Provider-side facts the served slices keep: `provider`, `saved_copy`,
    #: `truncated` (the provider's own cut, not a serve-side clamp) and
    #: `images` (links only, for `media_fetch`).
    provenance: dict[str, Any]
    #: The conversation's platform. Without it the copy names no room and joins no unit.
    platform: str | None = None


class FetchedPageStore(Protocol):
    """The `fetched_pages` index, seen by `web_fetch`."""

    async def get(
        self, *, conversation_id: str, url: str, now: datetime
    ) -> FetchedPage | None:
        """The live row for `(conversation_id, url)`, or `None` — including
        for an expired row, which reads exactly as a miss."""
        ...

    async def put(self, *, page: FetchedPage) -> None:
        """Insert or replace the row for `(conversation_id, url)`."""
        ...

    async def purge_expired(self, *, now: datetime, limit: int = 20) -> list[str]:
        """Delete up to `limit` rows past their expiry and return the blob keys
        of those rows that no other row names any more — the bytes the caller
        may delete. A key still named elsewhere is not returned."""
        ...
