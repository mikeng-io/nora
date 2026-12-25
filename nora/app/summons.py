"""Claim the card before reading and bind the comment uniquely. Stage only guarded text without
writing a room audit. Publish the first held send through the bridge, never raw follow-up prose. Use
only the ledger UUID to identify the occasion in telemetry so comment text and account IDs stay
private."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any, Protocol
from uuid import UUID

from nora.agent.punctuation import undash
from nora.agent.registry import ToolRegistry
from nora.app.public_turn import (
    MEDIA_ITEM_SECONDS,
    MEDIA_READ_SECONDS,
    PublicTurn,
    unfit,
)
from nora.doctrine.loader import DoctrineStore
from nora.domain.audience import SUMMONS
from nora.domain.summons import (
    ALREADY_CLAIMED,
    SummonsCard,
    SummonsContext,
    SummonsLedger,
    SummonsOutcome,
    SummonsRow,
    build_context,
    summons_comment,
)
from nora.engagement.stages import invoke
from nora.infra.social.summons_client import BridgeResult, InstagramSummonsClient
from nora.obs.metrics import Metrics
from nora.obs.tracing import TRACE_KIND, annotate, current_trace_id, failed, span
from nora.persons import Persons

log = logging.getLogger("nora.app.summons")

# Unrecognized or unanswered writes may already exist, so ambiguous outcomes cannot be retried.
_WRITE_STATES: Mapping[str, str] = {
    "writes_disabled": "refused",
    "invalid_text": "refused",
    # The bridge's guard 3: it re-reads the post's comments itself and finds
    # no served summons whose sender wrote `reply_to_comment_id` tagging her.
    "not_a_summons": "failed",
    "writes_blocked": "failed",
    "needs_human": "failed",
    "invalid_id": "failed",
    "already_replied": "duplicate",
    "daily_cap": "capped",
}

# Retry only the staged flush until expiry. Even an unavailable response after claim is safe because
# the bridge claims before posting and suppresses repeats.
_RETRY_CODES: frozenset[str] = frozenset({"too_soon"})
_RETRY_503: frozenset[str] = frozenset({"unavailable", "ledger_unavailable", "http_503"})


def without_address(text: str, summoner: str | None) -> str:
    """Remove the opening summoner mention because the thread already addresses them. Only that
    handle, only at the start: any other @handle still reaches the mention check."""
    if not summoner:
        return text
    address = rf"^\s*[@\uff20]{re.escape(summoner)}(?:[\s,:\uff0c\uff1a]+|$)"
    return re.sub(address, "", text, flags=re.IGNORECASE)


class SummonerIndex(Protocol):
    """The one question the summoner gate asks: whose igid is this? The
    production answer is `nora.infra.social.PersonsSubjectIndex`, kind-checked
    against `identity.toml`'s `[[persons.<id>.instagram]]` igids."""

    async def person_for_igid(self, *, igid: str) -> str | None: ...


def _write_state(result: BridgeResult[Any], *, prior_code: str | None) -> str:
    if result.ok:
        return "published"
    if result.code in _RETRY_CODES or result.code in _RETRY_503:
        return "staged"
    if result.code == "already_replied" and prior_code in _RETRY_503:
        # The attempt before this one got a 503 and was claimed after all: it
        # may have posted. Unknown, not a duplicate.
        return "ambiguous"
    return _WRITE_STATES.get(result.code, "ambiguous")


class SummonsOccasion:
    """One summons, from a card to a ledger row. `run` and `flush_staged`
    NEVER raise into the consumer for a reason a bridge or a model can cause;
    an exception there is a bug and the consumer counts it."""

    def __init__(
        self,
        *,
        client: InstagramSummonsClient,
        ledger: SummonsLedger,
        summoners: SummonerIndex,
        persons: Persons,
        doctrine_store: DoctrineStore,
        registry: ToolRegistry,
        runner: invoke.AgentRunner,
        metrics: Metrics,
        canary: str,
        handle: str,
        mode: str,
        max_age: timedelta,
        limits: Mapping[str, Any],
        timeout_seconds: float,
        clock: Callable[[], datetime],
        media_read_seconds: float = MEDIA_READ_SECONDS,
        media_item_seconds: float = MEDIA_ITEM_SECONDS,
        content_checks: bool = True,
    ) -> None:
        self._client = client
        self._ledger = ledger
        self._summoners = summoners
        self._metrics = metrics
        self._handle = handle
        self._mode = mode
        self._max_age = max_age
        self._clock = clock
        self._public = PublicTurn(
            persons=persons, doctrine_store=doctrine_store, registry=registry, runner=runner,
            metrics=metrics, canary=canary, limits=limits, timeout_seconds=timeout_seconds,
            clock=clock, media_read_seconds=media_read_seconds,
            media_item_seconds=media_item_seconds, content_checks=content_checks,
        )

    @property
    def mode(self) -> str:
        """`dry_run` or `live`, fixed at composition."""
        return self._mode

    # ---- one summons -------------------------------------------------------

    def _count(self, outcome: SummonsOutcome) -> None:
        """Count only final outcomes because staged rows may retry."""
        if outcome.state == "staged" and self._mode == "live":
            return
        self._metrics.inc("nora_summons_total", outcome=outcome.state, mode=self._mode)

    async def run(self, card: SummonsCard) -> SummonsOutcome:
        outcome = await self._run(card)
        self._count(outcome)
        return outcome

    async def _run(self, card: SummonsCard) -> SummonsOutcome:
        now = self._clock()
        # Resolved BEFORE the claim, so a stranger's igid is never stored: an
        # ignored row carries `author_igid = ''` (its key is the message id).
        person_id = (
            await self._summoners.person_for_igid(igid=card.sender_igid)
            if card.sender_igid else None
        )
        # Claimed on the CARD's message id, before anything else: of any
        # number of deliveries of one card (an SSE reconnect, two processes
        # during a recreate), exactly one is worked.
        summons_id = await self._ledger.claim(
            message_id=card.message_id, media_id=card.media_id,
            shortcode=card.shortcode,
            author_igid=card.sender_igid if person_id is not None else "",
            mention_at=card.received_at, mode=self._mode, now=now,
        )
        if summons_id is None:
            return SummonsOutcome(ALREADY_CLAIMED)
        # The cheap gates: no bridge call, no model call.
        if not card.resolved:
            # The bridge could not name the post the card points at: there is
            # nothing she could answer under. Recorded, never answered.
            await self._ledger.finish(summons_id, "unresolved", now=now, person_id=person_id)
            return SummonsOutcome("unresolved")
        if person_id is None:
            # Counted and ignored. Nothing is read and
            # nothing is said: a stranger tagging her costs one row.
            await self._ledger.finish(summons_id, "ignored_summoner", now=now)
            return SummonsOutcome("ignored_summoner")
        if now - card.received_at > self._max_age:
            # A card replayed long after it arrived (a bridge buffer, a
            # backlog behind a checkpoint) is filed, never answered late.
            await self._ledger.finish(summons_id, "stale", now=now, person_id=person_id)
            return SummonsOutcome("stale")
        # Use a single generation trace even when reading fails before the model call.
        with span(
            "summons",
            **{TRACE_KIND: "generation", "nora.loop": "engagement",
               "nora.pass_kind": "summons", "nora.occasion": "summons",
               "nora.platform": "instagram", "nora.mode": self._mode,
               "nora.summons_id": str(summons_id)},
        ):
            outcome = await self._answer(summons_id, card, person_id, now)
            annotate(**{"nora.outcome": outcome.state})
            if outcome.state in ("failed", "refused", "ambiguous", "unreadable"):
                failed(outcome.state)
            return outcome

    async def _answer(
        self, summons_id: UUID, card: SummonsCard, person_id: str, now: datetime,
    ) -> SummonsOutcome:
        trace_id = current_trace_id()
        post = await self._client.post(card.shortcode)
        comments = await self._client.comments(card.shortcode) if post.ok else None
        if post.value is None or comments is None or comments.value is None:
            # Either read failing is silence: she never
            # answers a post, or under a thread, she has not seen.
            code = post.code if not post.ok else (comments.code if comments else None)
            await self._ledger.finish(
                summons_id, "unreadable", now=now, person_id=person_id,
                bridge_code=code, trace_id=trace_id,
            )
            return SummonsOutcome("unreadable", bridge_code=code, reached_bridge=True)
        # Cards lack comment IDs. Require the sender's ID and mention, preferring matching text and
        # then the newest eligible comment.
        found = summons_comment(
            comments.value, igid=card.sender_igid, handle=self._handle, text=card.text,
        )
        if found is None:
            await self._ledger.finish(
                summons_id, "unreadable", now=now, person_id=person_id,
                bridge_code="not_on_page", trace_id=trace_id,
            )
            return SummonsOutcome(
                "unreadable", bridge_code="not_on_page", reached_bridge=True,
            )
        if not await self._ledger.bind_comment(summons_id, found.id, now=now):
            # Another row already answers this comment (a second card for one
            # comment): one comment, one reply.
            await self._ledger.finish(
                summons_id, "duplicate", now=now, person_id=person_id,
                bridge_code="comment_claimed", trace_id=trace_id,
            )
            return SummonsOutcome(
                "duplicate", bridge_code="comment_claimed", reached_bridge=True,
            )
        context = build_context(
            summons_id=str(summons_id), now=now, comment_id=found.id,
            summoner=card.sender_username or None, summoned_at=card.received_at,
            handle=self._handle, post=post.value, comments=comments.value,
        )
        if context is None:  # pragma: no cover — `found` is on the page by construction
            await self._ledger.finish(
                summons_id, "unreadable", now=now, person_id=person_id,
                bridge_code="not_on_page", trace_id=trace_id,
            )
            return SummonsOutcome(
                "unreadable", bridge_code="not_on_page", reached_bridge=True,
            )

        held, follow_up_end = await self._turn(summons_id, context=context, now=now)
        # `timed_out` / `failed`: the follow-up began and the invocation died
        # before it ended, which is not her choosing silence.
        broke = follow_up_end if follow_up_end in ("timed_out", "failed") else None
        if follow_up_end is not None:
            # Fixed words and the ledger uuid only (the telemetry rule above).
            after = "replied" if held else (broke or "silent")
            log.info("summons %s: follow_up %s", summons_id, after)
            annotate(**{"nora.follow_up": after})
            self._metrics.inc(
                "nora_summons_follow_ups_total", outcome=after, mode=self._mode,
            )
        if not held:
            # The row's state stays `silent` (its CHECK constraint names no
            # other end for a turn that held nothing); a follow-up that died
            # says so in `bridge_code`, `follow_up_timed_out` / `_failed`.
            code = f"follow_up_{broke}" if broke else None
            await self._ledger.finish(
                summons_id, "silent", now=now, person_id=person_id, trace_id=trace_id,
                bridge_code=code,
            )
            return SummonsOutcome("silent", bridge_code=code, reached_bridge=True)
        return await self._flush(
            summons_id, shortcode=card.shortcode, comment_id=found.id,
            text=held[0], person_id=person_id, trace_id=trace_id, now=now,
            summoner=card.sender_username or None,
        )

    async def _turn(
        self, summons_id: UUID, *, context: SummonsContext, now: datetime,
    ) -> tuple[tuple[str, ...], str | None]:
        """Stage a reply after media reads. None for the outcome means no follow-up ran."""
        turned = await self._public.run(summons_id, context=context)
        return turned.held_texts, turned.follow_up_end

    # ---- the flush: the ONE place a comment is written ----------------------

    async def _flush(
        self, summons_id: UUID, *, shortcode: str, comment_id: str, text: str,
        person_id: str | None, trace_id: str | None, now: datetime,
        prior_code: str | None = None, summoner: str | None = None,
    ) -> SummonsOutcome:
        """Store dry runs without posting and stage only the first live reply before sending."""
        # Public comments require additional punctuation cleanup even when model inputs were
        # normalized.
        body = without_address(undash(text), summoner).strip()
        # Check the final body after all transformations because edits can expose previously hidden
        # text. A disclosure is never kept in the ledger, even when refused.
        disclosure = self._public.disclosure(body, SUMMONS)
        refusal = unfit(body) or disclosure
        if refusal is not None:
            # A prior 503 may have been claimed and posted (`_RETRY_503`), so a
            # refusal now does not prove it never posted: the outcome stays
            # `ambiguous`, as `_write_state` keeps it after a 503 and a retry.
            state = "ambiguous" if prior_code in _RETRY_503 else "refused"
            code = prior_code if state == "ambiguous" else refusal
            if state == "ambiguous" and disclosure is not None:
                # The kind only, never the text: an operator sees why it was refused.
                log.error(
                    "summons %s: a %s disclosure refused a row whose prior write got a "
                    "503; it stays ambiguous", summons_id, disclosure,
                )
            await self._ledger.finish(
                summons_id, state, now=now, person_id=person_id,
                reply_text=None if disclosure else body, clear_reply=disclosure is not None,
                bridge_code=code, trace_id=trace_id,
            )
            return SummonsOutcome(state, bridge_code=code, reached_bridge=True)
        await self._ledger.finish(
            summons_id, "staged", now=now, person_id=person_id, reply_text=body,
            trace_id=trace_id,
        )
        if self._mode != "live":
            return SummonsOutcome("staged", reached_bridge=True)
        # Take the row (staged to flushing) atomically before the POST: exactly one flush writes,
        # and a row left flushing becomes ambiguous and never posts.
        if not await self._ledger.take_for_flush(summons_id, now=now):
            # Another flush holds it, or it is already final: nothing posts.
            return SummonsOutcome(ALREADY_CLAIMED, reached_bridge=True)
        result = await self._client.post_comment(
            shortcode, text=body, reply_to_comment_id=comment_id,
        )
        state = _write_state(result, prior_code=prior_code)
        if result.code == "writes_disabled":
            log.error(
                "summons %s: live mode, but the bridge's comment writes are off "
                "(INSTAGRAM_COMMENT_WRITES); nothing was posted", summons_id,
            )
        if result.code == "writes_blocked":
            log.error(
                "summons %s: the bridge latched comment writes off after an "
                "action block; an operator must clear it", summons_id,
            )
            self._metrics.gauge("nora_summons_writes_blocked", 1)
        if result.ok:
            self._metrics.gauge("nora_summons_writes_blocked", 0)
        await self._ledger.finish(
            summons_id, state, now=self._clock(),
            reply_comment_id=result.value if result.ok else None,
            bridge_code=None if result.ok else result.code,
        )
        return SummonsOutcome(
            state, bridge_code=None if result.ok else result.code, reached_bridge=True,
        )

    async def flush_staged(self, row: SummonsRow) -> SummonsOutcome:
        """Retry a staged live reply without another model call because the guarded text already
        exists."""
        now = self._clock()
        expired = (
            row.mention_at is None or now - row.mention_at > self._max_age
            or not row.reply_text or not row.comment_id
        )
        if expired or self._mode != "live" or row.comment_id is None:
            # Abandon stale or newly disabled live replies so they cannot post against the current
            # mode.
            code = "expired_staged" if expired else "mode_changed"
            await self._ledger.finish(row.id, "failed", now=now, bridge_code=code)
            outcome = SummonsOutcome("failed", bridge_code=code)
        else:
            outcome = await self._flush(
                row.id, shortcode=row.shortcode, comment_id=row.comment_id,
                text=row.reply_text or "", person_id=None, trace_id=None, now=now,
                prior_code=row.bridge_code,
            )
        self._count(outcome)
        return outcome
