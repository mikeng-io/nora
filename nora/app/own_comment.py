"""A comment of Nora's own: the public occasion without a summoner. It is given a post's code and
nothing else, and runs in a context of its own, so neither the pass that asked for it nor what that
pass knows reaches the model that writes. It hands the words back and publishes nothing."""

from __future__ import annotations

import asyncio
import contextvars
import logging
import re
from collections.abc import Callable
from datetime import datetime
from uuid import uuid4

from nora.agent.punctuation import undash
from nora.app.public_turn import PublicTurn, unfit
from nora.domain.audience import COMMENT
from nora.domain.social_actions import PublicWords
from nora.domain.summons import own_comment_context
from nora.domain.turn_deadline import seconds_left
from nora.infra.social.summons_client import InstagramSummonsClient
from nora.obs.tracing import TRACE_KIND, annotate, root_span

log = logging.getLogger("nora.app.own_comment")

#: What the asking pass keeps of its own time to post the words and to record the act.
POSTING_SECONDS = 40.0

_SILENT = PublicWords(missing="silent")
_UNWRITTEN = PublicWords(missing="unwritten")

# Nobody asked for this text, so it names no address: a dotted name under a label of letters counts
# as a domain («evil.example», «t.me/x»), which «3.5», «e.g.» and «wow...nice» are not.
_ADDRESS_RE = re.compile(
    r"://|(?:[A-Za-z0-9-]+\.)+(?:xn--[A-Za-z0-9-]+|[A-Za-z]{2,})(?![A-Za-z0-9])")


class OwnComments:
    """`PublicWriter` over the instagram-bridge's reads and the shared public turn."""

    def __init__(
        self, *, client: InstagramSummonsClient, turn: PublicTurn, handle: str,
        clock: Callable[[], datetime],
    ) -> None:
        self._client = client
        self._turn = turn
        self._handle = handle.strip().removeprefix("@").casefold()
        self._clock = clock

    async def __call__(self, shortcode: str) -> PublicWords:
        """One guarded text for this post, or why there is none. Ends in time for the pass that
        waits for it."""
        left = seconds_left()
        written = asyncio.create_task(self._occasion(shortcode), context=contextvars.Context())
        try:
            return await asyncio.wait_for(
                written, None if left is None else max(0.0, left - POSTING_SECONDS))
        except TimeoutError:
            log.warning("a comment of her own was not written in the time its pass had")
            return _UNWRITTEN

    async def _occasion(self, shortcode: str) -> PublicWords:
        occasion_id = uuid4()
        with root_span("own_comment", links=(), parent=None, **{
            TRACE_KIND: "generation", "nora.loop": "engagement", "nora.pass_kind": "comment",
            "nora.occasion": "comment", "nora.platform": "instagram",
        }):
            post = await self._client.post(shortcode)
            comments = await self._client.comments(shortcode) if post.ok else None
            if post.value is None or comments is None or comments.value is None:
                annotate(**{"nora.outcome": "unreadable"})
                return _UNWRITTEN
            if any((c.author or "").casefold() == self._handle for c in comments.value):
                annotate(**{"nora.outcome": "already_there"})
                return _SILENT
            turned = await self._turn.run(occasion_id, context=own_comment_context(
                occasion_id=str(occasion_id), now=self._clock(), post=post.value,
                comments=comments.value))
            if not turned.held_texts:
                annotate(**{"nora.outcome": "silent" if turned.silent else "failed"})
                return _SILENT if turned.silent else _UNWRITTEN
            body = undash(turned.held_texts[0]).strip()
            refusal = (unfit(body) or ("link" if _ADDRESS_RE.search(body) else None)
                       or self._turn.disclosure(body, COMMENT))
            annotate(**{"nora.outcome": refusal or "written"})
            return PublicWords(body) if refusal is None else _UNWRITTEN


__all__ = ["OwnComments"]
