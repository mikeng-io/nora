"""The one turn Nora takes in public, for a summons and for a comment of her own. It has no room,
person or memory to read, and it holds what she writes: whoever asked for the turn publishes it.
Use only the occasion's own id in telemetry so comment text and account ids stay private."""

from __future__ import annotations

import logging
import re
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from nora.agent.egress import LeakGuard, scan_reply
from nora.agent.ports import ToolSpec
from nora.agent.registry import ToolRegistry
from nora.agent.room import Room
from nora.agent.toolkit.media import media_look
from nora.doctrine.loader import DoctrineStore
from nora.domain.audience import COMMENT, SUMMONS
from nora.domain.models import ConversationTarget, NormalizedMessage, TagContext
from nora.domain.summons import (
    MAX_ITEMS_SHOWN,
    PUBLIC_REPLY_MAX_CHARS,
    ItemReading,
    SummonsContext,
    render_summons,
    with_readings,
)
from nora.engagement.stages import deliver, invoke
from nora.infra.social.readings import read_view
from nora.infra.social.views import ItemKind, ItemView, PostView, Reading
from nora.obs.metrics import Metrics
from nora.obs.tracing import annotate, span
from nora.persons import Persons

log = logging.getLogger("nora.app.public_turn")

# Public social reads retain the X-only permit at network dispatch. Public comments
# cannot carry images.
PUBLIC_GRANT: frozenset[str] = frozenset({
    "message_send",
    "web_search", "web_fetch",
    "social_fetch", "social_search",
    "media_fetch",
    "clock_read", "math_run",
})

#: A comment nobody asked for checks no claim, so it looks nothing up.
OWN_COMMENT_GRANT: frozenset[str] = frozenset({"message_send"})

#: The synthetic conversation type a public turn's target and tool log carry. Not
#: `group` or `dm`: nothing that keys on those may mistake this for a room.
CONVERSATION_TYPE = "public"

# One budget for all items together and for each: a single look can take 120 s of vision, 25 s of
# download and 5 s of ffmpeg. Timed-out items stay unreadable.
MEDIA_READ_SECONDS = 150.0

# Match per-look and overall limits in production while keeping their timeout sources
# distinguishable.
MEDIA_ITEM_SECONDS = 150.0

# Raise web search capacity only here because each public claim needs its own check.
SUMMONS_WEB_SEARCHES = 16

# Allow at most one continuation when the model ends with prose alone.
UNSENT_REPLY_FOLLOW_UP = (
    "You wrote a reply but did not send it. If you mean to post it, call "
    "message_send with it. To stay silent, end without sending."
)

#: `invoke.run`'s blank-trace outcomes for an invocation that died, as the
#: follow-up outcome word they become (`nora_summons_follow_ups_total`).
_FOLLOW_UP_FAILURES: Mapping[str, str] = {"timeout": "timed_out", "llm_error": "failed"}

# Reject mentions anywhere because untrusted captions could cause unwanted notifications.
_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_.])[@\uff20][A-Za-z0-9._]+")


class _NoRoom:
    """The staging deliverer's store and adapter. A public turn has no room:
    nothing may be audited into one or sent to one, so any use at all is a
    wiring bug and fails loudly rather than writing a row somewhere."""

    def __init__(self, what: str) -> None:
        self._what = what

    def __getattr__(self, name: str) -> Any:
        raise RuntimeError(f"a public turn has no {self._what} ({name} was reached)")


class _NoTranscript:
    """The message store the tools close over. A public turn has no transcript, so
    `media_fetch(code=...)` finds no marker and says so; anything else a tool
    reaches for is a wiring bug and raises (the tool reports `unavailable`)."""

    async def recent(self, **_: Any) -> list[Any]:
        return []

    def __getattr__(self, name: str) -> Any:
        raise RuntimeError(f"a public turn has no transcript ({name} was reached)")


#: A post item's kind as `readings` types it. The client already narrows it
#: to these, with `media` for anything else.
_ITEM_KINDS: Mapping[str, ItemKind] = {"image": "image", "video": "video"}

#: `readings.Reading` states that mean the look did not come back with what
#: the item shows: she is told it could not be read.
_UNREADABLE: frozenset[str] = frozenset({"failed", "timed_out", "not_started"})


def _item_reading(reading: Reading | None) -> ItemReading:
    """Treat None as unreadable because the item was never seen. Keep deliberate exclusions."""
    if reading is None or reading.state in _UNREADABLE:
        return ItemReading("unreadable")
    if reading.state == "seen":
        return ItemReading("seen", reading.text, reading.coverage)
    if reading.state in ("withheld", "too_long", "unknown_length", "over_video_cap"):
        return ItemReading(reading.state)
    return ItemReading("unreadable")


def unfit(body: str) -> str | None:
    """Why this text may not stand under a post for its form alone, or None."""
    return (
        "empty" if not body
        else "too_long" if len(body) > PUBLIC_REPLY_MAX_CHARS
        else "mention" if _MENTION_RE.search(body)
        else None
    )


@dataclass(frozen=True, slots=True)
class PublicTurned:
    """What one public turn left: the texts it holds, whether she ended it without trying to send
    any, and how a follow-up ended, None where none ran."""

    held_texts: tuple[str, ...]
    silent: bool
    follow_up_end: str | None


class PublicTurn:
    """Run the model over a post and its thread, and hold what it writes."""

    def __init__(
        self,
        *,
        persons: Persons,
        doctrine_store: DoctrineStore,
        registry: ToolRegistry,
        runner: invoke.AgentRunner,
        metrics: Metrics,
        canary: str,
        limits: Mapping[str, Any],
        timeout_seconds: float,
        clock: Callable[[], datetime],
        media_read_seconds: float = MEDIA_READ_SECONDS,
        media_item_seconds: float = MEDIA_ITEM_SECONDS,
        content_checks: bool = True,
    ) -> None:
        self._persons = persons
        self._doctrine_store = doctrine_store
        self._registry = registry
        self._runner = runner
        self._metrics = metrics
        self._canary = canary
        self._limits = dict(limits)
        self._timeout_seconds = timeout_seconds
        self._clock = clock
        self._media_read_seconds = media_read_seconds
        self._media_item_seconds = media_item_seconds
        self._content_checks = content_checks

    async def run(self, summons_id: UUID, *, context: SummonsContext) -> PublicTurned:
        """Stage one text after media reads. Whether somebody tagged her, or the comment is her
        own, is the context's to say."""
        question = context.question
        audience = SUMMONS if context.summoned_at is not None else COMMENT
        doctrine = self._doctrine_store.get(applies_to=audience)
        conversation_id = f"{audience}:{summons_id}"
        target = ConversationTarget("instagram", conversation_id, CONVERSATION_TYPE)
        handle = deliver.build(
            store=_NoRoom("audit store"), adapter=_NoRoom("room adapter"),
            target=target, doctrine=doctrine, canary=self._canary,
            tag_id=str(summons_id), nora_sender_id="",
            conversation_id=conversation_id,
            # One staged text answer. The tool refuses room, media and reaction on
            # this surface.
            budgets={
                **self._registry.budgets(), "message_send": 1,
                # Each claim its own check (`SUMMONS_WEB_SEARCHES`).
                "web_search": SUMMONS_WEB_SEARCHES,
            },
            terminal=frozenset({"message_send"}),
            metrics=self._metrics, audience=audience,
            content_checks=self._content_checks,
            # No roster and no preview: a comment tags nobody.
            composer=None,
            # THE STAGING SWITCH. Every guard runs; the text is held.
            send_permitted=False,
            param_names=self._registry.tool_param_names(),
        )
        room = Room(
            platform="", conversation_id=conversation_id, roster_source=None,
            persons=self._persons,
        )
        turn_tools: dict[str, Any] = {
            "store": _NoTranscript(), "conversation_id": conversation_id,
            "conversation_type": CONVERSATION_TYPE, "persons": self._persons,
            "deliverer": handle.deliverer, "metrics": self._metrics,
            "room": room, "question": question, "transcript": (),
            # Not a tag: `reply_send` asks no reaction picker for a GIF.
            "fire_turn": True, "links": handle.links,
        }
        surface = self._registry.surface(**turn_tools, grant=(
            PUBLIC_GRANT if audience == SUMMONS else OWN_COMMENT_GRANT))
        # Build pre-turn media reads with the same registry arguments as the turn itself.
        context = await self._read_items(
            summons_id, context, self._registry.specs(**turn_tools),
        )
        context_text = render_summons(context)
        message = NormalizedMessage(
            platform="instagram", conversation_id=conversation_id,
            conversation_type=CONVERSATION_TYPE, sender_id="", sender_name=None,
            timestamp=int(context.now.timestamp() * 1000), body=question, raw={},
        )
        ctx = TagContext(
            tag_id=str(summons_id), message=message, tagger=None,
            transcript=(), started_at=time.perf_counter(),
        )
        followed_up = False

        def follow_up(final_text: str) -> str | None:
            # Never continue after a send attempt, even if refused, because the one-call budget may
            # be spent.
            nonlocal followed_up
            if (
                followed_up or handle.deliverer.held_texts
                or handle.guard.counts.get("message_send", 0) > 0
                or not final_text.strip()
            ):
                return None
            followed_up = True
            return UNSENT_REPLY_FOLLOW_UP

        ok, _elapsed, _stop, _text, trace = await invoke.run(
            runner=self._runner, doctrine=doctrine, tools=surface.tools,
            pre_fill=[], guard=handle.guard, tool_call_log=handle.tool_call_log,
            reasoning_watch=handle.reasoning_watch, tool_hooks=surface.hooks,
            tag_message=context_text, limits=surface.limits(self._limits),
            ctx=ctx, timeout_seconds=self._timeout_seconds,
            metrics=self._metrics, audience=audience,
            follow_up=follow_up,
        )
        # How the follow-up ended, when there was one: the invocation's own
        # failure outcome (`invoke.run`'s blank trace) if it died after the
        # follow-up began, so a timeout there is never read as her silence.
        follow_up_end = (
            None if not followed_up
            else _FOLLOW_UP_FAILURES.get(trace.outcome, "ended")
        )
        return PublicTurned(
            handle.deliverer.held_texts, ok and not handle.guard.counts.get("message_send", 0),
            follow_up_end)

    # ---- reading the post: what each item SHOWS, before the turn -----------

    async def _read_items(
        self, summons_id: UUID, context: SummonsContext, specs: Iterable[ToolSpec],
    ) -> SummonsContext:
        """Attach a reading to each visible item within the shared deadline."""
        if not context.items:
            return context
        fetch = next((spec.call for spec in specs if spec.name == "media_fetch"), None)
        if fetch is None:  # pragma: no cover — media_fetch is always registered
            return with_readings(
                context, tuple(ItemReading("unreadable") for _ in context.items),
                now=self._clock(),
            )
        look = media_look(
            fetch, caller="summons", persist=False,
        )
        # Only what a look needs: kind, url, a video's length. No author, no
        # caption: the view carries nothing a stranger wrote.
        view = PostView(
            author=None, caption=None, taken_at=None,
            items=tuple(
                ItemView(
                    kind=_ITEM_KINDS.get(item.kind, "media"),
                    url=item.url, duration_seconds=item.duration_seconds,
                )
                for item in context.items
            ),
        )
        # Counts and states only: never a url, an id or any text.
        with span("summons.read_items", **{"nora.items": len(view.items)}):
            try:
                read = await read_view(
                    view, look, max_items=MAX_ITEMS_SHOWN,
                    item_timeout=self._media_item_seconds,
                    total_timeout=self._media_read_seconds,
                )
                readings = tuple(_item_reading(item.reading) for item in read.items)
            except Exception as exc:  # noqa: BLE001 — a reading never ends a summons
                # The type only: an exception's message can carry the url.
                log.error(
                    "public turn %s: reading the post's items raised %s",
                    summons_id, type(exc).__name__,
                )
                readings = tuple(ItemReading("unreadable") for _ in context.items)
            annotate(**{
                f"nora.items_{state}": count
                for state, count in Counter(r.state for r in readings).items()
            })
        return with_readings(context, readings, now=self._clock())

    def disclosure(self, body: str, audience: str) -> str | None:
        """Return any public disclosure violation or None after doctrine and privacy checks."""
        doctrine = self._doctrine_store.get(applies_to=audience)
        return LeakGuard(doctrine, self._canary).check(body) or scan_reply(
            body, content_checks=self._content_checks
        )
