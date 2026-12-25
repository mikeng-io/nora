"""Classify social reads by the recovery action required because login failures and isolated
read failures need different handling. The story marker is the probe's own value, never a
frame's taken_at, so the detector does not depend on the two sharing a clock.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from enum import StrEnum
from typing import Literal, get_args

#: A story lives 24 hours; a frame that arrives without an expiry of its own is
#: given the platform's bound.
STORY_LIFETIME_SECONDS = 86_400

#: The longest tagged place kept, in characters. A place's name is a few
#: words; anything longer is not one, and is cut rather than stored whole.
LOCATION_MAX_CHARS = 120


#: The states that hide a recorded item (`social_item_state`) from every
#: reader and the memory index.
ItemState = Literal["gone", "hidden"]
HIDING_STATES: tuple[str, ...] = get_args(ItemState)
#: A null place records removal of the tag while leaving the item visible.
PLACE_STATE = "place"


def published_location(value: object) -> str | None:
    """Treat published place names as untrusted data even after normalization because authors
    control the text.
    """
    if not isinstance(value, str):
        return None
    flat = " ".join("".join(c if c.isprintable() else " " for c in value).split())
    return flat[:LOCATION_MAX_CHARS].rstrip() or None


class Cap(StrEnum):
    """What a network can do. A capability a network lacks is absent from its
    `capabilities`, not an error: Threads has no stories, so it never exposes
    `STORY`."""

    PROBE = "probe"
    STORY = "story"
    LIST_ITEMS = "list_items"
    READ_ITEM = "read_item"


class FailureKind(StrEnum):
    """What the caller does about a failed read."""

    #: The login needs a human (checkpoint, logout): every poll for it stops,
    #: and nothing retries on the tick.
    HALT = "halt"
    #: The platform pushed back (rejected, rate limited): pause the login and
    #: double the pause until a clean probe.
    BACK_OFF = "back_off"
    #: The query document rotated: that read halts for everyone, the login is
    #: fine.
    STALE_QUERY = "stale_query"
    #: The bridge has no mechanism for this read; retrying will not help.
    UNSUPPORTED = "unsupported"
    #: Platform answered that the account or item does not exist.
    NOT_FOUND = "not_found"
    #: The bridge is healing, or the call or its answer was unusable: skip this
    #: call, count nothing against the login.
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class Failed:
    """A read that did not complete. `detail` is a short, non-identifying
    reason for logs and the poll row (an error code, never a message)."""

    kind: FailureKind
    detail: str = ""


@dataclass(frozen=True)
class Account:
    """One member's account on one network. `username` is optional context a
    source may use to skip a lookup; the id is what is addressed."""

    id: str
    username: str | None = None


@dataclass(frozen=True)
class Probe:
    """Zero means no live story. Failed counts stay None with counts_available false so missing
    data cannot imply zero activity. Preserve rate limiting separately.
    """

    latest_reel_media: int | None
    media_count: int | None
    total_clips_count: int | None
    counts_available: bool
    rate_limited: bool = False
    #: Access flags are None when the bridge did not say, never assumed false.
    is_private: bool | None = None
    following: bool | None = None


@dataclass(frozen=True)
class StoryFrame:
    """One frame of a story, with its own expiry."""

    item_id: str
    taken_at: datetime
    expires_at: datetime
    kind: Literal["image", "video"]
    url: str
    thumbnail_url: str | None = None
    caption: str | None = None
    alt_text: str | None = None
    #: The place a location sticker tags it with (`published_location`).
    location: str | None = None
    #: False when the source could not read its place: `location` is then
    #: None without meaning "no tag".
    location_known: bool = True
    #: Handles its tags and its mention stickers name, empty also when unknown.
    tagged: tuple[str, ...] = ()
    mentioned: tuple[str, ...] = ()


@dataclass(frozen=True)
class StorySnapshot:
    """A story read. `found` False is a complete read: no story is up, or none
    the agent may see."""

    found: bool
    frames: tuple[StoryFrame, ...] = ()


@dataclass(frozen=True)
class ItemRef:
    """One post or reel named by its shortcode: what `read_item` reads a single
    post by."""

    account: str
    item_id: str
    shortcode: str
    kind: Literal["post", "reel"]
    taken_at: datetime
    caption: str
    collab: bool
    carousel_count: int = 0


@dataclass(frozen=True)
class Page:
    """A page of a listing, newest first, each item complete enough to record
    (its media included). `next_cursor` is None at the end."""

    items: tuple[SocialItem, ...]
    next_cursor: str | None


@dataclass(frozen=True)
class MediaItem:
    """One image or video of an item, as the platform serves it.
    `duration_seconds` is a video's length when the platform sent one."""

    kind: Literal["image", "video"]
    url: str
    duration_seconds: float | None = None


ItemKind = Literal["story_frame", "post", "reel"]

#: Distinguish history, relisting and count refreshes so each page advances the appropriate
#: work.
PollStage = Literal["probe", "story", "items", "item", "backfill", "relist", "recount"]
POLL_STAGES: tuple[str, ...] = get_args(PollStage)

#: An unavailable backfill page on a tick with no answered calls does not count against its
#: cursor because the bridge may be recovering.
PollOutcome = Literal[
    "unchanged", "story_due", "items_due", "partial", "count_fell",
    "read_ok", "halted", "backed_off", "error", "abandoned", "unavailable",
]
POLL_OUTCOMES: tuple[str, ...] = get_args(PollOutcome)

#: A private unfollowed grid is settled until access changes. Keep that distinct from exhausting
#: the grid.
BackfillEnd = Literal[
    "grid_end", "max_items", "max_days", "bad_cursor", "unreadable", "private_not_followed",
]
BACKFILL_ENDS: tuple[str, ...] = get_args(BackfillEnd)

#: A back-fill cursor is judged bad once the pages sent at it were refused
#: upstream this many times in a row: each refusal backs the login off, and
#: the next try at the same cursor would cost another.
BAD_CURSOR_REJECTIONS = 2
#: Bound repeated failures because an unreadable cursor could otherwise be requested every tick.
BAD_CURSOR_FAILURES = 3


def cursor_is_bad(*, rejected: int, failures: int) -> bool:
    """Whether a back-fill cursor whose pages have failed `failures` times in
    a row, `rejected` of them refused upstream, is to be given up."""
    return rejected >= BAD_CURSOR_REJECTIONS or failures >= BAD_CURSOR_FAILURES


#: What became of one item on a back-fill page: `recorded` new, already
#: `known`, or `past_limit` (older than the day limit, or past the item
#: limit), not recorded.
BackfillItemOutcome = Literal["recorded", "known", "past_limit"]
BACKFILL_ITEM_OUTCOMES: tuple[str, ...] = get_args(BackfillItemOutcome)

#: Distinguish blocked logins from a missing bridge response, which stops backfill for this
#: tick.
SkipReason = Literal[
    "halted", "backed_off", "budget", "roster_unavailable", "bridge_unavailable",
]
SKIP_REASONS: tuple[str, ...] = get_args(SkipReason)

#: What became of one media item's bytes: `stored` in custody, custody
#: `not_configured`, `store_failed`, or the fetch's own reason
#: (`nora.domain.media.MediaBytes.reason`, the media sources' closed set).
CustodyOutcome = Literal[
    "stored", "not_configured", "store_failed", "not_supported", "no_id",
    "bad_token", "bad_payload", "unreachable", "not_found", "too_large",
]
CUSTODY_OUTCOMES: tuple[str, ...] = get_args(CustodyOutcome)


@dataclass(frozen=True)
class Member:
    """One member's account on the network a poller reads: the person the
    rows are recorded under, and the account that is probed."""

    person: str
    account: Account


@dataclass(frozen=True)
class ItemCounts:
    """Suppress likes whenever hidden, even if supplied. None for the visibility switch means
    unknown.
    """

    likes: int | None = None
    comments: int | None = None
    reposts: int | None = None
    likes_hidden: bool | None = None

    def __post_init__(self) -> None:
        if self.likes_hidden and self.likes is not None:
            object.__setattr__(self, "likes", None)

    @property
    def known(self) -> bool:
        """Whether the read carried anything to record: a count, or that the
        author hid the likes. A read with nothing known writes no row."""
        return self.likes_hidden is True or any(
            n is not None for n in (self.likes, self.comments, self.reposts)
        )


@dataclass(frozen=True)
class RecordedCounts:
    """An item's latest `social_item_count` row as a reader is shown it, with
    when it was read (`recorded_at`)."""

    likes: int | None
    comments: int | None
    reposts: int | None
    likes_hidden: bool
    read_at: datetime


def counts_changed(read: ItemCounts, latest: RecordedCounts | None) -> bool:
    """Append changed known counts only because loss of visibility cannot establish a count
    change.
    """
    if not read.known:
        return False
    if latest is None:
        return True
    if read.likes_hidden is not None and read.likes_hidden != latest.likes_hidden:
        return True
    return any(
        now is not None and now != before
        for now, before in (
            (read.likes, latest.likes), (read.comments, latest.comments),
            (read.reposts, latest.reposts),
        )
    )


@dataclass(frozen=True)
class SocialItem:
    """Preserve account authorship independently of person resolution. Only story frames expire
    and collaborators need not own the post.
    """

    network: str
    item_id: str
    account: str
    kind: ItemKind
    taken_at: datetime
    expires_at: datetime | None
    caption: str | None
    alt_text: str | None
    media: tuple[MediaItem, ...]
    collab: bool = False
    #: The place the item is tagged with (`published_location`), None when it
    #: carries none.
    location: str | None = None
    #: False when the source could not read its place (an unknown shape, or a
    #: bridge too old to say): `location` is then None without meaning "no
    #: tag", and no place change is recorded from it.
    location_known: bool = True
    #: What its audience did, as the read carried it; all unknown for a story
    #: frame and a post read alone, which carry no count.
    counts: ItemCounts = ItemCounts()
    #: Handles the item tags and its mention stickers name, empty also when
    #: unknown.
    tagged: tuple[str, ...] = ()
    mentioned: tuple[str, ...] = ()


def frame_item(*, network: str, account: str, frame: StoryFrame) -> SocialItem:
    """A story frame as the item it is recorded as."""
    return SocialItem(
        network=network, item_id=frame.item_id, account=account, kind="story_frame",
        taken_at=frame.taken_at, expires_at=frame.expires_at, caption=frame.caption,
        alt_text=frame.alt_text, media=(MediaItem(kind=frame.kind, url=frame.url),),
        location=frame.location, location_known=frame.location_known,
        tagged=frame.tagged, mentioned=frame.mentioned,
    )


@dataclass(frozen=True)
class Counts:
    """The last recorded item counts; either is None when never recorded."""

    media_count: int | None
    total_clips_count: int | None


@dataclass(frozen=True)
class Due:
    """Missing counts suppress only count comparisons. Story checks remain valid and decreases
    are recorded separately.
    """

    story_due: bool
    items_due: bool
    partial: bool
    count_fell: bool

    @property
    def outcome(self) -> str:
        """The `social_poll` outcome for the probe. A read being due outranks
        the observations beside it, which the row's own counts still carry."""
        if self.story_due:
            return "story_due"
        if self.items_due:
            return "items_due"
        if self.count_fell:
            return "count_fell"
        if self.partial:
            return "partial"
        return "unchanged"


def decide(
    probe: Probe, *, marker: int | None, last_counts: Counts | None,
) -> Due:
    """Zero means no live story. Even an empty story read advances the marker to avoid repeat
    reads. First or increased counts trigger a list read. Missing counts mean partial coverage.
    """
    value = probe.latest_reel_media
    story_due = value is not None and value != 0 and value != marker
    if not probe.counts_available or probe.media_count is None \
            or probe.total_clips_count is None:
        return Due(story_due=story_due, items_due=False, partial=True, count_fell=False)
    rose = fell = False
    if last_counts is None:
        rose = True
    else:
        for now, before in (
            (probe.media_count, last_counts.media_count),
            (probe.total_clips_count, last_counts.total_clips_count),
        ):
            if before is None or now > before:
                rose = True
            elif now < before:
                fell = True
    return Due(story_due=story_due, items_due=rose, partial=False, count_fell=fell)


# -- perception and the stimulus (§5, §7) --------------------------------------

#: Exhausted attempts end retries. Exhausted daily capacity defers work to another day.
PerceptionOutcome = Literal["ok", "nothing_found", "unavailable", "failed", "capped"]
PERCEPTION_OUTCOMES: tuple[str, ...] = get_args(PerceptionOutcome)

#: Where a perceived item came from: the label vocabulary of
#: `nora_perception_total{source}`.
PerceptionSource = Literal["social"]
PERCEPTION_SOURCES: tuple[str, ...] = get_args(PerceptionSource)

Origin = Literal["poll", "backfill"]

#: An item whose read failed this many times is recorded `failed`.
MAX_PERCEPTION_ATTEMPTS = 3

#: Comprehension reasons no retry can change (the bytes, the custody, the
#: configured describers): the item is recorded `failed` at once.
_TERMINAL = frozenset({
    "unsupported_format", "too_large", "unsupported_payload", "blob", "no_index", "ffmpeg",
})
#: Begins the reason of an attempt that failed for some of an item's media and read another.
PARTLY_READ = "partly_read:"
#: Reasons a read ended on before any model was called.
_NO_CALL = _TERMINAL | {"store", "in_flight", "unreadable", "already_read"}


def is_terminal(reason: str) -> bool:
    """A failed read no later day can change (a describer not configured for
    the type counts: that is the deployment, not a hiccup)."""
    return reason in _TERMINAL or (reason.startswith("no_") and reason.endswith("_describer"))


def has_read(outcome: str, reason: str | None) -> bool:
    """Whether an attempt read an item, or some of its media though it failed for another."""
    return outcome == "ok" or (reason or "").startswith(PARTLY_READ)


def made_no_call(reason: str) -> bool:
    """Whether a read that ended on `reason` called no model."""
    return reason in _NO_CALL or is_terminal(reason)


def vision_calls(
    *, top: str, duration_seconds: float | None, chunk_seconds: int, chunk_max: int,
) -> int:
    """The model calls one medium's read makes at most: one for an image; for a
    video, one per window of `chunk_seconds` up to `chunk_max` (all of them
    when its length is unknown), plus the text pass that titles it."""
    if top != "video":
        return 1
    if duration_seconds is None or duration_seconds <= 0:
        return chunk_max + 1
    windows = -(-int(duration_seconds) // max(chunk_seconds, 1)) or 1
    return min(windows, chunk_max) + 1


def perception_allowance(
    *, cap: int, poll_used: int, backfill_used: int, origin: Origin,
) -> int:
    """Subtract prior backfill spend because repeated passes must share the same daily allowance
    and leave room for new items.
    """
    left = cap - poll_used - backfill_used
    if origin == "backfill":
        left = min(left, (cap - poll_used) // 2 - backfill_used)
    return max(left, 0)


_KIND_WORDS: dict[str, tuple[str, str]] = {
    "story_frame": ("story frame", "story frames"),
    "post": ("post", "posts"),
    "reel": ("reel", "reels"),
    "thread_post": ("thread post", "thread posts"),
}


def read_item(items: Sequence[tuple[str, bool]]) -> str:
    """A `social` stimulus's `item`: what the read recorded, one
    `[collab:]<kind>` per item in the read's order (`collab:post`, `reel`)."""
    return ",".join(f"collab:{kind}" if collab else kind for kind, collab in items)


def perception_context(
    *, network: str, kind: str, collab: bool, taken_at: datetime, tz: tzinfo,
) -> str:
    """Use absolute times because relative ages would go stale in stored descriptions."""
    platform = network.capitalize()
    when = taken_at.astimezone(tz).strftime("%Y-%m-%d %H:%M")
    if kind == "story_frame":
        what = (
            f"one frame of a story on {platform}, posted {when} (a story "
            "disappears a day after it is posted)"
        )
    else:
        noun = _KIND_WORDS.get(kind, (kind.replace("_", " "), ""))[0]
        what = f"a {noun} on {platform}, posted {when}"
    if collab:
        what += ", made together with another account"
    return f"This is {what}, from a member of the group the agent is in."


# -- a story frame's bytes (§5) -------------------------------------------------

#: Keep deletion reasons aligned with tombstones so readers can distinguish completed embedding
#: from forced expiry.
ByteDeletionReason = Literal["embedded", "hard_limit"]
BYTE_DELETION_REASONS: tuple[str, ...] = get_args(ByteDeletionReason)


def bytes_due(
    *, expires_at: datetime, now: datetime, perceived: bool, embedded: bool,
    keep_days: int, max_days: int,
) -> ByteDeletionReason | None:
    """None retains bytes through expiry plus keep_days. Then require both perception and
    embedding because only their outputs persist. At max_days after expiry discard even
    unfinished frames.
    """
    if now >= expires_at + timedelta(days=max_days):
        return "embedded" if perceived and embedded else "hard_limit"
    if now >= expires_at + timedelta(days=keep_days) and perceived and embedded:
        return "embedded"
    return None


@dataclass(frozen=True)
class RecordedItem:
    """Show recorded content and available readings without revealing account handles, alt text
    or media addresses.
    """

    network: str
    kind: ItemKind
    collab: bool
    taken_at: datetime
    expires_at: datetime | None
    caption: str | None
    location: str | None
    perception: tuple[Reading, ...] = ()
    #: Its latest counts, None while it was never counted.
    counts: RecordedCounts | None = None


@dataclass(frozen=True)
class Reading:
    """What perception made of one medium of an item: the three comprehension
    fields `media_objects` holds for its bytes, empty when nothing read them."""

    title: str = ""
    description: str = ""
    content: str = ""
    caveat: str = ""


@dataclass(frozen=True)
class PersonSocialItem:
    """A recorded social item with its caption and media readings."""

    network: str
    item_id: str
    kind: str
    collab: bool
    taken_at: datetime
    origin: Origin
    caption: str | None
    readings: tuple[Reading, ...] = ()
    #: When it was recorded, in microseconds since the epoch.
    recorded_us: int = 0


#: A list page's items, as the web client asks for them (the bridge's
#: `timelinePageSize`).
LIST_PAGE_ITEMS = 12
#: The re-walk's pages per member beyond what the back-fill can have recorded
#: (`relist_max_pages`): one page of news recorded on top of it.
RELIST_EXTRA_PAGES = 1


def relist_max_pages(backfill_max_items: int) -> int:
    """The re-walk's last page per member: the pages the back-fill's items
    fill, and `RELIST_EXTRA_PAGES` more. No walk is longer, whatever an old
    pinned post makes their oldest recorded item."""
    return math.ceil(backfill_max_items / LIST_PAGE_ITEMS) + RELIST_EXTRA_PAGES
