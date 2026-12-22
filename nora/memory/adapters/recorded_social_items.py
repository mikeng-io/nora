"""Verify that a graph item is a member's post or reel this unit recorded and may still read."""

from __future__ import annotations

from collections.abc import Callable, Set
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.instagram_links import shortcode_of
from nora.domain.social_actions import ResolvedSocialItem
from nora.memory.adapters.query_engine import open_mechanical_graph
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime
from nora.memory.domain.retrieval import RetrievalUnavailableError


class SqlRecordedSocialItems:
    def __init__(
        self, engine: AsyncEngine, clock: Callable[[], datetime],
        *, opted_out: Set[str] = frozenset(),
    ) -> None:
        self._engine, self._clock, self._opted_out = engine, clock, opted_out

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
            if person and person not in self._opted_out and code is not None:
                return ResolvedSocialItem("instagram", f"post:{code}", person)
        return None
