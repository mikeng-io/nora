"""Verify that a graph item is a member's post, reel or story that this unit recorded and may
still read."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Set
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.instagram_links import shortcode_of
from nora.domain.social_actions import STORY_ID_RE, ResolvedSocialItem
from nora.domain.social_consent import SocialOff
from nora.memory.adapters.query_engine import open_mechanical_graph
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime
from nora.memory.domain.retrieval import RetrievalUnavailableError
from nora.memory.domain.time_trigger import aware_instant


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
            ):
                continue
            item = _target(image)
            if item is not None and not await self._is_off(item.author_person_id):
                return item
        return None

    async def _is_off(self, person: str) -> bool:
        """Raises when the person's live choice cannot be read: the item is then unreadable."""
        off = self._opted_out if self._social_off is None else await self._social_off((person,))
        return person in off


def _target(image: Mapping[str, Any]) -> ResolvedSocialItem | None:
    """What a recorded item is on Instagram. A story needs its account's id and its end."""
    person, media = str(image.get("person") or ""), str(image.get("item_id"))
    code, kind = shortcode_of(media), image.get("source_kind")
    if not person or code is None:
        return None
    if kind in ("post", "reel"):
        return ResolvedSocialItem("instagram", f"post:{code}", person)
    story, ends = f"{media}_{image.get('account')}", aware_instant(image.get("expires_at"))
    if kind == "story_frame" and ends is not None and STORY_ID_RE.fullmatch(story):
        return ResolvedSocialItem("instagram", f"story:{story}", person, expires_at=ends)
    return None
