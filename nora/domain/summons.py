"""Parse each public Instagram summons once. Freeze its context before rendering so downstream
readers never reinterpret the bridge payload. Never into a log line or a span: a comment id, an
igid, a username, a shortcode, a caption or a comment's text; telemetry may carry only the
ledger's own uuid.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol, get_args
from uuid import UUID

from nora.domain.blocks import BlockKey, ContextBlock, assemble
from nora.domain.composed import compose_body
from nora.domain.framing import OwnCommentHead, SummonsHead
from nora.domain.prompt import escape

#: Staging ends dry runs. Fail expired claims and mark interrupted flushes ambiguous because
#: retrying an uncertain post risks a duplicate public reply.
SummonsState = Literal[
    "claimed", "unresolved", "ignored_summoner", "stale", "unreadable", "silent", "staged",
    "flushing", "published", "refused", "capped", "duplicate", "ambiguous", "failed",
]
#: The states `finish` may move a row OUT of.
OPEN_STATES: tuple[str, ...] = ("claimed", "staged", "flushing")
SUMMONS_STATES: tuple[str, ...] = get_args(SummonsState)

SummonsMode = Literal["dry_run", "live"]
SUMMONS_MODES: tuple[str, ...] = get_args(SummonsMode)

#: Count final run outcomes and lost claims separately. A claim alone proves no work finished.
ALREADY_CLAIMED = "already_claimed"
SUMMONS_OUTCOMES: tuple[str, ...] = (
    *(s for s in SUMMONS_STATES if s not in ("claimed", "flushing")), ALREADY_CLAIMED,
)

#: Distinguish a held follow-up from timeout or failure after invocation began.
FollowUpOutcome = Literal["replied", "silent", "timed_out", "failed"]
FOLLOW_UP_OUTCOMES: tuple[str, ...] = get_args(FollowUpOutcome)

#: Include evictions because a newer card can displace an accepted one from a full inbox.
IntakeOutcome = Literal["queued", "disabled", "malformed", "overflow"]
INTAKE_OUTCOMES: tuple[str, ...] = get_args(IntakeOutcome)

#: The longest reply the bridge accepts (its `MaxCommentRunes`, Instagram's
#: own comment limit). A Python `str`'s length is its code-point count, which
#: is what the bridge's `utf8.RuneCountInString` counts.
MAX_COMMENT_CHARS = 2200

#: Refuse oversized comments whole because clipping a fact-check can reverse its meaning.
PUBLIC_REPLY_MAX_CHARS = 320

#: Keep visible items within one wave of reads to bound latency. Count every omitted carousel
#: item.
MAX_ITEMS_SHOWN = 4

#: Distinguish unreadable items from readings withheld because they contain sensitive text.
ItemReadState = Literal[
    "seen", "withheld", "unreadable", "too_long", "unknown_length", "over_video_cap",
]
ITEM_READ_STATES: tuple[str, ...] = get_args(ItemReadState)

#: A reading's own ceiling in the render (`render._READING_MAX_CHARS`, the
#: same number `social_fetch` keeps): one reel's reading fits, and the
#: coverage sentence is never the part that is cut.
READING_MAX_CHARS = 1500

#: How many comments beside the summons are kept, nearest first.
NEAREST_COMMENTS = 3

#: How many comments she sees, newest first, before one of her own.
NEWEST_COMMENTS = 10


@dataclass(frozen=True)
class SummonsCard:
    """Cards omit comment ids, so match sender and mention on the post. An empty sender_igid
    matches nobody. With resolved=False the post is unknown, so record the card without
    answering.
    """

    message_id: str
    room_id: str
    sender_igid: str
    sender_username: str
    text: str
    shortcode: str
    media_id: str
    received_at: datetime
    resolved: bool


class SummonsSink(Protocol):
    """Never block or raise because the adapter submits cards inline on its event stream."""

    def offer(self, card: SummonsCard) -> None: ...

    def malformed(self) -> None: ...


@dataclass(frozen=True)
class ItemReading:
    """Only successful readings contain text. Render it inside the untrusted post block because
    strangers control the content.
    """

    state: ItemReadState
    text: str | None = None
    coverage: str | None = None

    def __post_init__(self) -> None:
        if self.state not in ITEM_READ_STATES:
            raise ValueError(f"unknown item reading state {self.state!r}")
        if (self.state == "seen") != bool(self.text and self.text.strip()):
            raise ValueError("a reading carries text exactly when it was seen")
        if self.coverage is not None and self.state != "seen":
            raise ValueError("only a reading that was seen carries a coverage sentence")


@dataclass(frozen=True)
class PostItem:
    """One image or video of the post. `reading` is `None` until the item has
    been looked at (`with_readings`); a context built with no reading at all
    renders each item as not read, never as if it had been."""

    kind: str
    url: str
    duration_seconds: float | None = None
    reading: ItemReading | None = None


@dataclass(frozen=True)
class SummonsPost:
    """`GET /posts/{shortcode}`, read field by field. `more` says the bridge
    sent more items than a carousel holds."""

    author: str | None
    caption: str | None
    taken_at: int | None
    items: tuple[PostItem, ...]
    more: bool = False


@dataclass(frozen=True)
class Comment:
    """Use author ids only to locate the summoner's comment. An invalid id becomes empty and no
    id reaches the model.
    """

    id: str
    parent_id: str | None
    author: str | None
    text: str
    at: datetime | None
    author_igid: str = ""


@dataclass(frozen=True)
class ThreadRow:
    author: str | None
    text: str
    at: datetime | None
    is_summons: bool


@dataclass(frozen=True)
class SummonsContext:
    """An empty question refers to the post itself, and `summoned_at` None means that nobody
    tagged her. Keep the username because public threads must not expose private identity
    mappings. Count omitted comments and items explicitly."""

    summons_id: str
    now: datetime
    question: str
    summoner: str | None
    summoned_at: datetime | None
    post_author: str | None
    caption: str | None
    post_taken_at: int | None
    items: tuple[PostItem, ...]
    elided_items: int
    thread: tuple[ThreadRow, ...]
    elided_comments: int


@dataclass(frozen=True)
class SummonsRow:
    """One ledger row, as the store reads it back. `comment_id` is `None`
    until the summoner's comment is found on the post (`bind_comment`); an
    `unresolved`, `stale` or `ignored_summoner` row never gets one."""

    id: UUID
    message_id: str
    comment_id: str | None
    media_id: str
    shortcode: str
    author_igid: str
    person_id: str | None
    mention_at: datetime | None
    seen_at: datetime
    state: str
    mode: str
    reply_text: str | None = None
    reply_comment_id: str | None = None
    bridge_code: str | None = None
    trace_id: str | None = None
    updated_at: datetime | None = None


class SummonsLedger(Protocol):
    """Claim by card id before running the model. None stops the losing handler. Bind the
    comment id uniquely too because two cards can name the same comment. Final states cannot be
    overwritten.
    """

    async def claim(
        self, *, message_id: str, media_id: str, shortcode: str,
        author_igid: str, mention_at: datetime | None, mode: str, now: datetime,
    ) -> UUID | None: ...

    async def bind_comment(
        self, summons_id: UUID, comment_id: str, *, now: datetime,
    ) -> bool: ...

    async def finish(
        self, summons_id: UUID, state: str, *, now: datetime,
        person_id: str | None = None, reply_text: str | None = None,
        reply_comment_id: str | None = None, bridge_code: str | None = None,
        trace_id: str | None = None, clear_reply: bool = False,
    ) -> bool:
        """Move the row to `state`. A field passed as None is left as it is;
        `clear_reply=True` sets `reply_text` to NULL instead, for a row whose
        staged text must not be kept (a refused disclosure)."""
        ...

    async def take_for_flush(self, summons_id: UUID, *, now: datetime) -> bool: ...

    async def awaiting_flush(self) -> SummonsRow | None: ...

    async def get(self, summons_id: UUID) -> SummonsRow | None: ...

    async def sweep_stale_claims(
        self, *, now: datetime, older_than: timedelta,
    ) -> dict[str, int]: ...


# ---- building the context -------------------------------------------------------


def _handle_pattern(handle: str) -> re.Pattern[str]:
    """Match whole ASCII handles because Unicode case folding can admit lookalikes."""
    return re.compile(
        rf"(?<![A-Za-z0-9._])@{re.escape(handle)}(?![A-Za-z0-9_]|\.[A-Za-z0-9_])",
        re.IGNORECASE | re.ASCII,
    )


def tags_handle(text: str, handle: str) -> bool:
    """Whether `text` tags `@handle` as a whole word (`_handle_pattern`)."""
    return bool(handle) and _handle_pattern(handle).search(text) is not None


def question_of(text: str, handle: str) -> str:
    """The summons comment with every `@handle` removed, whitespace collapsed.
    Case-insensitive, and only as a whole handle: `@noraexample2` is somebody
    else."""
    return " ".join(_handle_pattern(handle).sub(" ", text).split())


def summons_comment(
    comments: tuple[Comment, ...], *, igid: str, handle: str, text: str = "",
) -> Comment | None:
    """Require the sender and mention. Prefer equal normalized text, then newest, so replies
    land under the intended comment. Return None if no match is safe to answer.
    """
    if not igid:
        return None
    matches = [
        (i, c) for i, c in enumerate(comments)
        if c.author_igid == igid and tags_handle(c.text, handle)
    ]
    wanted = " ".join(text.split())
    exact = [pair for pair in matches if wanted and " ".join(pair[1].text.split()) == wanted]
    pool = exact or matches
    if not pool:
        return None
    return max(
        pool,
        key=lambda pair: (pair[1].at is not None,
                          pair[1].at or datetime.min.replace(tzinfo=UTC), pair[0]),
    )[1]


def _oldest_first(comments: tuple[Comment, ...]) -> list[Comment]:
    ordered = sorted(
        enumerate(comments),
        key=lambda pair: (pair[1].at is None, pair[1].at or datetime.min.replace(tzinfo=UTC),
                          pair[0]),
    )
    return [c for _, c in ordered]


def nearest_thread(
    comments: tuple[Comment, ...], summons_comment_id: str,
) -> tuple[tuple[ThreadRow, ...], int] | None:
    """The summons plus the `NEAREST_COMMENTS` comments nearest it, oldest
    first, and how many were left out. `None` when the summons is not on the
    page: she does not answer under a thread she cannot see."""
    rows = _oldest_first(comments)
    index = next((i for i, c in enumerate(rows) if c.id == summons_comment_id), None)
    if index is None:
        return None
    others = sorted(
        (i for i in range(len(rows)) if i != index),
        key=lambda i: (abs(i - index), i),
    )[:NEAREST_COMMENTS]
    kept = sorted([index, *others])
    thread = tuple(
        ThreadRow(author=rows[i].author, text=rows[i].text, at=rows[i].at,
                  is_summons=i == index)
        for i in kept
    )
    return thread, len(rows) - len(kept)


def build_context(
    *, summons_id: str, now: datetime, comment_id: str, summoner: str | None,
    summoned_at: datetime, handle: str, post: SummonsPost,
    comments: tuple[Comment, ...],
) -> SummonsContext | None:
    """Return None when the target comment is absent because a card alone cannot establish what
    to answer.
    """
    found = nearest_thread(comments, comment_id)
    if found is None:
        return None
    thread, elided = found
    summons = next(c for c in comments if c.id == comment_id)
    return _context(
        summons_id, now, post, thread, elided, question=question_of(summons.text, handle),
        summoner=summoner or summons.author, summoned_at=summoned_at,
    )


def own_comment_context(
    *, occasion_id: str, now: datetime, post: SummonsPost, comments: tuple[Comment, ...],
) -> SummonsContext:
    """The post and its newest comments, for a comment nobody asked for."""
    rows = _oldest_first(comments)
    thread = tuple(ThreadRow(author=c.author, text=c.text, at=c.at, is_summons=False)
                   for c in rows[-NEWEST_COMMENTS:])
    return _context(occasion_id, now, post, thread, len(rows) - len(thread),
                    question="", summoner=None, summoned_at=None)


def _context(
    summons_id: str, now: datetime, post: SummonsPost, thread: tuple[ThreadRow, ...],
    elided_comments: int, *, question: str, summoner: str | None, summoned_at: datetime | None,
) -> SummonsContext:
    shown = post.items[:MAX_ITEMS_SHOWN]
    return SummonsContext(
        summons_id=summons_id, now=now, question=question, summoner=summoner,
        summoned_at=summoned_at,
        post_author=post.author, caption=post.caption, post_taken_at=post.taken_at,
        items=shown,
        elided_items=len(post.items) - len(shown) + (1 if post.more else 0),
        thread=thread, elided_comments=elided_comments,
    )


def with_readings(
    ctx: SummonsContext, readings: tuple[ItemReading, ...], *, now: datetime,
) -> SummonsContext:
    """Require one reading per item in order because a shifted result would describe the wrong
    item. `now` moves to when reading ended: it can take minutes, and every age counts from it.
    """
    if len(readings) != len(ctx.items):
        raise ValueError(
            f"{len(readings)} reading(s) for {len(ctx.items)} item(s): one per item",
        )
    return replace(ctx, now=now, items=tuple(
        replace(item, reading=reading)
        for item, reading in zip(ctx.items, readings, strict=True)
    ))


# ---- rendering ------------------------------------------------------------------


def age(then: datetime | None, now: datetime) -> str:
    """An age a model can read without a now-anchor (`render._post_age`'s
    shape). Unknown is said as unknown; a time in the future (clock skew) is
    said as "just now" rather than as a negative."""
    if then is None:
        return "at an unknown time"
    delta = int((now - then).total_seconds())
    if delta < 60:
        return "just now"
    if delta < 3600:
        return f"{delta // 60}m ago"
    if delta < 86400:
        return f"{delta // 3600}h ago"
    if delta < 60 * 86400:
        return f"{delta // 86400}d ago"
    return "on " + then.strftime("%Y-%m-%d")


def _epoch(value: int | None) -> datetime | None:
    return None if value is None else datetime.fromtimestamp(value, tz=UTC)


def _one_line(text: str | None) -> str:
    return " ".join((text or "").split())


def _who(name: str | None) -> str:
    return f"@{name}" if name else "someone"


#: Explain missing readings as facts. Leave public reply instructions to doctrine.
_NOT_SEEN: dict[str, str] = {
    "withheld": "not shown: what it shows contains what looks like a phone number or ID",
    "unreadable": "could not be read",
    "too_long": "not read: longer than the automatic read limit",
    "unknown_length": "not read: a video of unknown length",
    "over_video_cap": "not read: past the number of videos read per post",
}


def _clip(text: str, limit: int) -> str:
    """Flatten brackets before clipping so outside text cannot forge media markers."""
    line = _one_line(text).replace("[", "(").replace("]", ")")
    return line if len(line) <= limit else line[:limit].rstrip() + " …"


def _reading_line(reading: ItemReading | None) -> str:
    """Keep coverage outside the clamp because a cut caveat makes partial video look complete."""
    if reading is None:
        return "not read"
    if reading.state == "seen" and reading.text:
        suffix = f" {_clip(reading.coverage, 240)}" if reading.coverage else ""
        return f"shows: {_clip(reading.text, READING_MAX_CHARS)}{suffix}"
    return _NOT_SEEN.get(reading.state, _NOT_SEEN["unreadable"])


#: Use source to distinguish post, thread and question because all three share the social_post
#: type. Declare their order explicitly so assembly preserves it. key="turn": no cached prefix.
_BLOCKS: tuple[tuple[str, int, BlockKey, str], ...] = (
    ("social_post", 10, "turn", "the instagram post"),
    ("social_post", 20, "turn", "comments under that post"),
    ("social_post", 30, "turn", "what the comment that tagged you asks"),
)

#: `source -> (order, key)`, derived so no call site restates a row `_BLOCKS`
#: already gives it.
_ROW: dict[str, tuple[int, BlockKey]] = {
    source: (order, key) for _name, order, key, source in _BLOCKS
}

#: What `assemble` puts between the head and the blocks, and between the blocks.
_SEP = "\n"


def _social_post(source: str, text: str) -> ContextBlock:
    """Retain empty wrappers when escaping strips all outside text."""
    order, key = _ROW[source]
    return ContextBlock(
        name="social_post", attrs=(("source", source),), body=compose_body(escape(text)),
        order=order, key=key, when_empty="render",
    )


def _head(ctx: SummonsContext) -> str:
    """Introduce the summoner and time separately from the untrusted post."""
    now = ctx.now
    if ctx.summoned_at is None:
        return OwnCommentHead(now=now, max_chars=PUBLIC_REPLY_MAX_CHARS).render()
    return SummonsHead(
        now=now, summoned_by=_who(ctx.summoner), summoned=age(ctx.summoned_at, now),
        max_chars=PUBLIC_REPLY_MAX_CHARS,
    ).render()


def render_summons(ctx: SummonsContext) -> str:
    """Wrap each outside contribution independently so strangers' words stay separate from
    trusted framing.
    """
    now = ctx.now
    post_lines = [
        f"posted by {_who(ctx.post_author)} "
        f"{age(_epoch(ctx.post_taken_at), now)}",
        f"caption: {_one_line(ctx.caption) or '(none)'}",
    ]
    # No "item N" label and no URL: "item 1" could be passed to media_fetch as
    # if it were a media code, and the pre-read has already looked at each
    # one, so a link invites a second, wrong look.
    for i, item in enumerate(ctx.items, 1):
        dur = (f", {item.duration_seconds:g} seconds" if item.duration_seconds is not None else "")
        post_lines.append(f"the post's {_ordinal(i)} {item.kind}{dur}:")
        post_lines.append(f"  {_reading_line(item.reading)}")
    if ctx.elided_items:
        post_lines.append(f"({ctx.elided_items} more item(s) not listed or read)")
    thread_lines = [
        "Oldest first; the last line is the newest.",
    ]
    if ctx.elided_comments:
        thread_lines.append(
            f"({ctx.elided_comments} other comment(s) on this post are not shown)"
        )
    for row in ctx.thread:
        mark = " [the comment that tagged you]" if row.is_summons else ""
        thread_lines.append(
            f"{_who(row.author)}, {age(row.at, now)}{mark}: {_one_line(row.text)}"
        )
    if not ctx.thread:
        thread_lines = ["No comments yet."]
    blocks = [
        _social_post("the instagram post", "\n".join(post_lines)),
        _social_post("comments under that post", "\n".join(thread_lines)),
    ]
    if ctx.summoned_at is not None:
        question = ctx.question or "(nothing but the tag: they mean the post above)"
        blocks.append(_social_post("what the comment that tagged you asks", question))
    return f"{_head(ctx)}{_SEP}{assemble(blocks, sep=_SEP)}"


@dataclass(frozen=True)
class SummonsOutcome:
    """Report ledger state and bridge outcome separately because only a received bridge answer
    can clear transport backoff.
    """

    state: str
    bridge_code: str | None = None
    reached_bridge: bool = False


def _ordinal(n: int) -> str:
    """1 -> "first" ... a word, never a number that reads like a code."""
    words = ("first", "second", "third", "fourth", "fifth", "sixth")
    return words[n - 1] if 0 < n <= len(words) else f"number {n}"
