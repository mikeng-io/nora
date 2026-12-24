"""Verify that a graph item is a member's post or reel this unit recorded and may still read."""

from __future__ import annotations

from collections.abc import Callable, Set
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.instagram_links import shortcode_of
from nora.domain.social_actions import ResolvedSocialItem
from nora.domain.social_consent import SocialOff
from nora.memory.adapters.query_engine import open_mechanical_graph
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime
from nora.memory.domain.retrieval import RetrievalUnavailableError


class SqlRecordedSocialItems:
    def __init__(
        self, engine: AsyncEngine, clock: Callable[[], datetime],
        *, opted_out: Set[str] = frozenset(), social_off: SocialOff | None = None,
    ) -> None:
        self._engine, self._clock, self._opted_out = engine, clock, opted_out
        self._social_off = social_off

    async def recorded_item(self, *, graph_id: str, unit: str) -> ResolvedSocialItem | None:
        """None is a row that may not be acted on; an unreadable graph raises."""
        budget = GraphReadBudget(
            anchors=1, candidates=1, revision_hops=1, edges=1, rows=1, seconds=2.0)
        async with open_mechanical_graph(
            self._engine, unit, GraphReadTime(self._clock()), budget,
        ) as graph:
            read = await graph.open_rows((graph_id,))
        if read.cause == "revoked_content":
            return None
        if read.status != "ok":
            raise RetrievalUnavailableError(read.cause or "recorded_item_unavailable")
        for row in read.values:
            image = row.image or {}
            if (
                row.source != "social_item" or row.state != "live" or row.revoked
                or row.deleted_source
                or image.get("network") != "instagram"
                or image.get("source_kind") not in ("post", "reel")
            ):
                continue
            person, code = str(image.get("person") or ""), shortcode_of(str(image.get("item_id")))
            if person and code is not None and not await self._is_off(person):
                return ResolvedSocialItem("instagram", f"post:{code}", person)
        return None

    async def _is_off(self, person: str) -> bool:
        """Raises when the person's live choice cannot be read: the item is then unreadable."""
        off = self._opted_out if self._social_off is None else await self._social_off((person,))
        return person in off
