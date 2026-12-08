"""Protocol seams the phases plug into. Declarations only: the concrete classes that satisfy
these shapes live elsewhere.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal, Protocol, runtime_checkable
from uuid import UUID

from nora.domain.computer import BrowseOutcome as BrowseOutcome
from nora.domain.computer import BytesResult as BytesResult
from nora.domain.computer import FileResult as FileResult
from nora.domain.computer import ListResult as ListResult
from nora.domain.computer import OpResult as OpResult
from nora.domain.computer import RunResult as RunResult
from nora.domain.computer import StateResult as StateResult
from nora.domain.decision_log import DecisionRow as DecisionRow
from nora.domain.external_files import ExternalFile as ExternalFile
from nora.domain.external_files import ExternalFileRef as ExternalFileRef
from nora.domain.external_files import FileBytes as FileBytes
from nora.domain.external_files import FilePart as FilePart
from nora.domain.identity import PlatformIdentity as PlatformIdentity
from nora.domain.media import GifCandidate as GifCandidate
from nora.domain.media import MediaBlob as MediaBlob
from nora.domain.media import MediaBytes as MediaBytes
from nora.domain.media import MediaObject as MediaObject
from nora.domain.media import MediaRef as MediaRef
from nora.domain.media import TranscriptKind as TranscriptKind
from nora.domain.media import VideoReadingKey as VideoReadingKey
from nora.domain.models import (
    ConversationTarget,
    DeliveryStatus,
    EditedMessage,
    EditTarget,
    NormalizedMessage,
    TagContext,
    TranscriptRow,
    UnattributedRow,
    WeatherObservation,
)
from nora.domain.observations import Observation as Observation
from nora.domain.observations import ObservationHead as ObservationHead
from nora.domain.observations import SourceScope as SourceScope
from nora.domain.observations import StoredObservation as StoredObservation
from nora.domain.parking import StreetParking as StreetParking
from nora.domain.rollup import HealthRow as HealthRow
from nora.domain.social_stream import Account as Account
from nora.domain.social_stream import Cap as Cap
from nora.domain.social_stream import Failed as Failed
from nora.domain.social_stream import ItemRef as ItemRef
from nora.domain.social_stream import Page as Page
from nora.domain.social_stream import Probe as Probe
from nora.domain.social_stream import SocialItem as SocialItem
from nora.domain.social_stream import StorySnapshot as StorySnapshot
from nora.domain.source_health import HealthTransition as HealthTransition
from nora.domain.standing import Standing as Standing
from nora.domain.stimuli import NewStimulus, NewWake, UnitView, WakeGuard, WakeRow
from nora.domain.utf16 import utf16_len

# `PlatformIdentity` is re-exported, not declared here: it lives next to
# `Identifier` in `nora.domain.identity`. The `X as X` above is not a typo: it
# is PEP 484's explicit re-export marker, which mypy's `no_implicit_reexport`
# requires before another module may import the name through here. `__all__`
# would satisfy mypy too, but would also narrow `from nora.domain.ports import *` to that one name.


@dataclass(frozen=True)
class SendResult:
    """Outcome of a send attempt. See module docstring for why this is not `bool`."""

    ok: bool
    retryable: bool = False
    retry_after: float | None = None
    timestamp: int | None = None
    uncertain: bool = False
    platform_message_id: str | None = None
    platform_message_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class OutboundQuote:
    """The message an outbound reply is threaded onto — resolved, never model-supplied."""

    ts: int
    author_id: str
    platform_message_id: str | None = None


@dataclass(frozen=True)
class OutboundAttachment:
    """Verified bytes a platform may include with one outbound message."""

    content: bytes
    media_type: str
    filename: str


@runtime_checkable
class GifSource(Protocol):
    """Provider boundary for finding and retrieving reaction GIFs."""

    async def search(self, *, query: str) -> tuple[GifCandidate, ...]: ...

    async def fetch(self, *, candidate: GifCandidate) -> OutboundAttachment | None: ...


@dataclass(frozen=True)
class ReactionResult:
    """Outcome of a reaction attempt. `supported` is a separate axis from `ok` —
    see module docstring."""

    ok: bool
    supported: bool = True


@dataclass(frozen=True)
class Mention:
    """One outbound @-mention: a RANGE over the message text, plus who it names."""

    start: int
    length: int
    recipient: str
    handle: str | None = None


class Style(StrEnum):
    """A Signal text style, spelled exactly as signal-cli's parser accepts it."""

    BOLD = "BOLD"
    ITALIC = "ITALIC"


@dataclass(frozen=True)
class TextStyle:
    """One styled RANGE over the message text — the sibling of `Mention`."""

    start: int
    length: int
    style: Style


@dataclass(frozen=True)
class Styled:
    """A message's FINAL text together with the ranges that index it."""

    text: str
    styles: tuple[TextStyle, ...] = ()

    def __post_init__(self) -> None:
        if not self.styles:
            return
        limit = utf16_len(self.text)
        for style in self.styles:
            if style.start < 0 or style.length <= 0 or style.start + style.length > limit:
                raise ValueError(
                    f"style range {style.start}:{style.length} does not fit a "
                    f"{limit}-unit message"
                )


@dataclass(frozen=True)
class LinkPreview:
    """The sender-generated preview card for one URL in the message."""

    url: str
    title: str
    description: str = ""
    image_data_uri: str | None = None


@dataclass(frozen=True)
class AdapterHealth:
    """What one platform's transport can say about itself right now."""

    platform: str
    connected: bool
    last_event_age_seconds: float | None = None
    degraded: bool = False
    detail: str = ""


@dataclass(frozen=True)
class EngageDecision:
    """See module docstring for why `rationale` and `threshold` ride along with `confidence`
    instead of a bare bool or a bare number.
    """

    engage: bool
    reason: str
    rationale: str | None = None
    confidence: float | None = None
    threshold: float | None = None
    allow_episode: bool = False
    relevance_gate: bool = False


@dataclass(frozen=True)
class EngagementRequest:
    message: NormalizedMessage
    decision: EngageDecision
    tag_id: str
    # Recovery is occasion-specific. An ordinary tag can recover its draft.
    occasion: str = "tag"
    message_row_id: int | None = None


@dataclass(frozen=True)
class Roster:
    """Who a platform says is currently in one conversation."""

    available: bool
    members: tuple[frozenset[str], ...] = ()


@dataclass(frozen=True)
class RoomActivity:
    """How busy one conversation is, read from the stored messages
    (`RecordStore.room_activity`).
    """

    count: int
    last_ts: int | None = None
    # Distinct PEOPLE who spoke at or after the same cutoff as `count`. A
    # resolved `person_id` is the person; the raw sender id stands in only for a
    # row nobody resolved. A message count lets one person account for twenty
    # lines, so "which group has the most people talking" needs heads.
    speakers: int = 0


@runtime_checkable
class ChannelDirectory(Protocol):
    """What a platform knows about a guild-space's channels, read live."""

    def guild_channels(self, *, guild_id: str) -> Mapping[str, str] | None:
        """`channel_id -> name` for every ROOM channel of the guild: text, announcement and
        forum channels — the channels that can hold an ordinary message, which is the set
        a server entry expands into. Voice/stage channels are surfaces, not rooms; threads
        are never in this map (a thread belongs to its parent channel's room).
        """
        ...

    def parent_channel(self, *, channel_id: str) -> str | None:
        """The channel `channel_id` is a thread OF, or `None` when it is not
        a thread (or is unknown). A forum post is a thread by this contract:
        its parent is the forum channel."""
        ...


@runtime_checkable
class RosterSource(Protocol):
    """Current membership of a conversation, read from the platform."""

    platform: str

    async def roster(self, *, conversation_id: str) -> Roster: ...


@runtime_checkable
class PlatformAdapter(Protocol):
    """No `parse()` — see module docstring."""

    platform: str

    async def resolve_identity(self) -> PlatformIdentity: ...

    async def listen(
        self, *, on_message: Callable[[NormalizedMessage], Awaitable[None]]
    ) -> None: ...

    # `mentions`/`styles`/`preview` are DEFAULTED, and that is the only
    # defaulting on this port's send path. They are DECORATION on a message
    # that must go out regardless (R-5): a platform with no mention concept
    # ignores them, and every failure upstream of here — an unresolvable name,
    # an unreadable roster, a preview that would not fetch, a markdown render
    # that raised — degrades to the empty default and the plain message, never
    # to a refusal. The defaults are also what keeps a future adapter honest
    # without a flag day: it satisfies the port the day it is written, and
    # adding real support is a change to that adapter alone. See
    # `Mention`/`TextStyle`/`LinkPreview` for the wire facts each carries, and
    # `nora.agent.outbound` for who is allowed to build them.
    #
    # `styles` is passed as a bare tuple here even though it is INSEPARABLE
    # from the text upstream (`Styled`), because this is the boundary where the
    # message stops being one value and becomes a JSON-RPC payload of parallel
    # fields. The invariant is held on the near side of this call, by
    # `Outbound` reading both halves off one `Styled`; asking every adapter to
    # accept a `Styled` would put a domain composite in the signature of a
    # method whose whole job is to flatten it.
    async def send(
        self,
        *,
        target: ConversationTarget,
        text: str,
        mentions: tuple[Mention, ...] = (),
        styles: tuple[TextStyle, ...] = (),
        preview: LinkPreview | None = None,
        attachments: tuple[OutboundAttachment, ...] = (),
        quote: OutboundQuote | None = None,
    ) -> SendResult: ...

    async def react(
        self,
        *,
        target: ConversationTarget,
        emoji: str,
        to_author: str,
        to_timestamp: int,
        to_message_id: str = "",
        remove: bool = False,
    ) -> ReactionResult: ...
    # `to_message_id` is DEFAULTED and additive beside `(to_author,
    # to_timestamp)` because platforms genuinely disagree about what names a
    # message: Signal addresses one by who sent it and when, Discord by a
    # snowflake, and neither can be derived from the other. An adapter uses
    # whichever its platform speaks and ignores the rest.

    async def health(self) -> AdapterHealth: ...


@runtime_checkable
class RecordStore(Protocol):
    """No `prune`, no per-call `max_per_conversation` — see module docstring."""

    async def append(
        self,
        *,
        message: NormalizedMessage,
        is_nora: bool = False,
        delivery_status: DeliveryStatus = DeliveryStatus.PENDING,
        person_id: str | None = None,
        tx_hook: Any = None,
    ) -> int: ...

    async def recent(
        self, *, conversation_id: str, limit: int,
        as_of_ms: int | None = None, kind: TranscriptKind = "all",
    ) -> list[TranscriptRow]: ...

    async def media_rows(
        self, *, conversation_id: str, since_ts: int, limit: int,
        as_of_ms: int | None = None,
    ) -> list[TranscriptRow]:
        """The rows of ONE conversation that carry media Nora holds, sent by somebody other
        than her, with `ts >= since_ts`, NEWEST first, at most `limit`. Not a window read:
        a photo that has scrolled out of `recent` is still a row here, which is the reason
        it exists (`media_search`'s room scope).
        """
        ...

    async def external_file_rows(
        self, *, conversation_id: str, since_ts: int, limit: int,
        as_of_ms: int | None = None,
    ) -> list[TranscriptRow]:
        """`media_rows` for shared file links: the rows of ONE conversation whose
        `external_files_json` is set, sent by somebody other than her, with `ts >=
        since_ts`, NEWEST first, at most `limit`. Raises when the database cannot be read;
        a non-positive `limit` answers `[]` without a query.
        """
        ...

    async def recent_before(
        self, *, conversation_id: str, before_ts: int, limit: int,
        as_of_ms: int | None = None, kind: TranscriptKind = "all",
    ) -> list[TranscriptRow]:
        """`recent`, ending before a moment: the newest `limit` rows with `ts < before_ts`,
        returned oldest-first, with the same over-fetch, edit fold and `limit <= 0` rule
        as `recent`. `as_of_ms` bounds the edit and reaction folds at the caller's instant
        (the same bound `SqlRecordQuery.by_refs` carries): an earlier `before_ts` stays
        the window's own end.
        """
        ...

    async def depth_to(self, *, conversation_id: str, ts: int) -> int | None:
        """How many of this conversation's rows are `ts DESC` at-or-newer than `ts` — i.e.
        the `recent(limit=...)` size that would just reach the row carrying this
        timestamp. `None` if no row in this conversation carries it (pruned,
        pre-migration, or a foreign conversation).
        """
        ...

    async def since(
        self, *, conversation_id: str, after_id: int, limit: int
    ) -> list[TranscriptRow]:
        """Human rows with `id > after_id`, ASCENDING, at most `limit`."""
        ...

    async def since_including_nora(
        self, *, conversation_id: str, after_id: int, limit: int
    ) -> list[TranscriptRow]:
        """All rows with `id > after_id`, ASCENDING, at most `limit`."""
        ...

    async def by_ids(
        self, *, platform: str, conversation_id: str, ids: Sequence[int],
        as_of_ms: int | None = None,
    ) -> tuple[dict[int, TranscriptRow], frozenset[int]]:
        """The messages these row ids name, as `(rows by id, deleted ids)` — ONE bounded
        batched read for resolving a known reference (a source event's
        `target_message_id`), never a room scan and never a lookup of another room's row.
        `as_of_ms` bounds the edit/reaction/delete folds at the caller's instant; the row
        set is the named ids.
        """
        ...

    async def set_delivery_outcome(
        self, *, row_id: int, status: DeliveryStatus, ts: int | None = None,
        platform_message_id: str | None = None,
        platform_message_ids: tuple[str, ...] | None = None,
    ) -> None: ...

    async def find_edited(
        self, *, conversation_id: str, target: EditTarget, sender_id: str,
    ) -> EditedMessage | None:
        """The recorded message an edit targets, or None if it was never recorded."""
        ...

    async def quoted_ts_of(self, *, conversation_id: str, ts: int) -> int:
        """The `ts` a reply's quote should point at. Signal quotes an edited message by the
        timestamp of the REVISION the replier saw, while the transcript keeps the message
        at its original `ts`; so a `ts` no message carries but one of its edits does
        resolves to that message's own `ts` when both are visible.
        """
        ...

    async def append_edit(self, *, message_id: int, message: NormalizedMessage) -> None:
        """Record one edit of the `messages` row `message_id`. Append-only:
        the row it edits is never updated (A9); the transcript reads fold the
        newest edit onto it instead."""
        ...

    async def append_reaction(
        self, *, message_id: int, message: NormalizedMessage, person_id: str | None,
    ) -> int:
        """Record one reaction (or its removal) on the `messages` row `message_id`, from
        `message.touch`; returns the new row's id. Append-only: a removal is its own row,
        never an update or a delete of the reaction it takes back.
        """
        ...

    async def append_delete(
        self, *, message_id: int, message: NormalizedMessage, person_id: str | None,
    ) -> int:
        """Record that the `messages` row `message_id` was deleted or unsent
        on its platform; returns the new row's id. This write does NOT hide
        the row: the touch stage calls `hide_message` right after it."""
        ...

    async def hide_message(self, *, message_id: int, now_ms: int) -> bool:
        """Hide the `messages` row `message_id` (`hidden_at`): a platform delete or unsend of
        it. Every replay and render reads through `transcript_select`, which excludes a
        hidden row.
        """
        ...

    async def unattributed(self, *, limit: int) -> list[UnattributedRow]: ...

    async def set_person_id(self, *, row_id: int, person_id: str) -> None: ...

    async def room_activity(
        self, *, conversation_id: str, since_ts: int,
        platform: str | None = None, as_of_ms: int | None = None,
    ) -> RoomActivity:
        """People's messages in this conversation at or after `since_ts`, how many distinct
        people sent them, and the newest person's `ts` at any time (`RoomActivity`). One
        indexed read, for `room_list`: a count over `recent()` would cap at the fetch size
        and report a busy room as exactly as busy as the limit.
        """
        ...

    async def stats(self) -> dict[str, Any]: ...  # Physical counts and schema revision.

    async def aclose(self) -> None: ...


@runtime_checkable
class StimulusStore(Protocol):
    """The per-unit `stimulus` table and the wake log (`nora.domain.stimuli`)."""

    async def append(self, *, stimulus: NewStimulus, recorded_at_ms: int) -> int | None:
        """Append one stimulus and return its id. A `time`, `rollup` or `social` stimulus is
        unique on `(unit, ref)`: appending one already on record returns None and writes
        nothing, which is what lets the evaluator raise a daily floor on every tick, the
        Rollup raise a co-location start on every run it is still starting (or a rebuild
        recompute it), and the social stream announce a read once however often it finds
        it, without counting any of them twice.
        """
        ...

    async def existing_id(self, *, unit: str, kind: str, ref: str) -> int | None:
        """The id of a stimulus already on record for `(unit, kind, ref)`, or None.
        `kind='message'` stimuli carry no unique index, so a durable caller whose append
        attempt may already have committed uses this to prove whether the effect exists
        instead of blind-retrying a second row in.
        """
        ...

    async def view(
        self, *, unit: str, mode: str, now_ms: int, limit: int,
        stale_before_ms: int | None = None,
    ) -> UnitView:
        """One tick's read for one unit: its newest wake in `mode`, the stimuli pending by
        `now_ms` (ascending id, at most `limit`) — pending is a per-row fact: live,
        eligible, and NOT claimed by a wake that did not fail (`stimulus_claim`), read
        through `stimulus_pending`, the materialized «not permanently consumed» set per
        `(unit, mode)`, so the walk visits the backlog itself and never consumed history —
        plus the stimuli a closed session returned with a strike (`UnitView.carry`,
        delivered `waits` when a person's wait closed them), and the `recorded_at` of its
        newest person-authored item (a `message` stimulus, `waits` included). A `self`
        stimulus that was retracted (`retract`) is never pending.
        """
        ...

    async def record_wake(
        self, *, wake: NewWake, recorded_at_ms: int, guard: WakeGuard | None = None,
    ) -> int | None:
        """Append one wake row; it is the unit's new watermark in its mode unless it fails or
        expires (see `view`). Its `claimed_ids` are written as `stimulus_claim` rows — the
        append-only consumption fact `view` reads.
        """
        ...

    async def record_outcome(
        self, *, outcome: NewWakeOutcome, carries: Sequence[NewCarry] = (),
        recorded_at_ms: int,
    ) -> RecordedOutcome:
        """Record how a tracked wake ended, and for `closed` the carry rows its session
        returned to the next agenda, in ONE transaction under the unit's lock: either all
        of it is written or none. One outcome per wake, and the first stands: a second
        writes nothing (and no carry) and answers the first.
        """
        ...

    async def open_wakes(self, *, recorded_before_ms: int) -> Sequence[WakeRow]:
        """Every TRACKED wake recorded before `recorded_before_ms` that has no outcome row,
        oldest first, whatever its age: a wake no session of the asking process can own
        because the asking process started after it (`WakeEvaluator.reclaim_orphans`
        passes its own start). Expired ones are included: reading them as failed is the
        clock's rule, and a process that no longer exists failed nothing.
        """
        ...

    async def retract(
        self, *, unit: str, stimulus_id: int, reason: str, recorded_at_ms: int,
    ) -> bool:
        """Mark one stimulus retracted so no read ever counts it (pending,
        carried or a pending self-wake). Append-only: the stimulus row stays.
        False when it was already retracted."""
        ...

    async def retract_self(
        self, *, unit: str, wake_ref: str, keep: int | None, reason: str,
        recorded_at_ms: int,
    ) -> int:
        """Retract every `self` stimulus of the unit standing for `wake_ref` (its `item`)
        except `keep`, in one statement; the number retracted. By ref, not by the one id
        the ledger last recorded, so a stimulus a failed earlier write left behind is
        taken back too.
        """
        ...

    async def aclose(self) -> None: ...


@dataclass(frozen=True)
class NewCarry:
    """An unseen stimulus deferred by a closed wake, committed with its outcome."""

    unit: str
    stimulus_id: int
    strike: int
    state: str
    session_id: int | None = None
    waits: bool = False


CARRY_STATES: tuple[str, ...] = ("carried", "released", "struck")


@dataclass(frozen=True)
class NewWakeOutcome:
    """How one tracked wake ended (`cognition_wake_outcome`), with the session
    that ran for it when one was recorded (None: it ended before a session
    row existed, or its agenda was empty)."""

    wake_id: int
    unit: str
    outcome: str
    at_ms: int
    detail: str = ""
    session_id: int | None = None
    #: Why a `failed`/`timeout` outcome happened (`nora.domain.stimuli.
    #: FAILURE_CAUSES`, `classify_failure`); ignored for `closed`/`cancelled`.
    #: Defaults to `infra`, the side that never strikes a stimulus.
    cause: str = "infra"


@dataclass(frozen=True)
class RecordedOutcome:
    """The outcome that STANDS for the wake after a `record_outcome` call, and
    whether this call wrote it (False: an earlier one stood)."""

    outcome: str
    written: bool


@runtime_checkable
class ObservationStore(Protocol):
    """The typed platform-observation Record (docs/design/platform/observations.md 02):
    `platform_observation` history plus the `platform_object_state` fold head. One fold —
    `nora.domain.observations.fold_observation` — backs the incremental head update, the
    as-of replay and the fake, so both implementations agree by construction.
    """

    async def append(
        self,
        *,
        observation: Observation,
        event_id: str,
        source_digest: str,
        target_message_id: int | None = None,
        delivered_message_id: int | None = None,
        tx_hook: Any = None,
    ) -> int | None:
        """Record one source observation and fold it into the object's head, atomically.
        Returns the observation's `id`; returns None when this `(platform, account_key,
        source_digest)` is already recorded — a replayed source event changes nothing
        (`StimulusStore.append`'s contract).
        """
        ...

    async def current(
        self, *, scope: SourceScope, kind: str, object_ref: str,
    ) -> ObservationHead | None:
        """The object's folded head, or None when nothing is recorded for
        it — «nothing recorded», never a fabricated empty state."""
        ...

    async def heads(
        self, *, scope: SourceScope, kind: str | None = None,
        limit: int = 100,
    ) -> list[ObservationHead]:
        """The objects with recorded state in this scope, bounded — the
        discovery read (a room's polls, its pin set)."""
        ...

    async def head_for_handle(
        self, *, scope: SourceScope, handle: str,
    ) -> ObservationHead | None:
        """The one head `handle` names, or None — the EXACT resolution of the handle a
        discovery read handed out (`kind:<digest>`), scope and all. Never a scan of a
        bounded head page: an object older than the page is a hit, not a `nothing_found`.
        """
        ...

    async def history(
        self, *, scope: SourceScope, kind: str, object_ref: str,
        after_id: int = 0, limit: int = 1000,
    ) -> list[StoredObservation]:
        """The object's retained observations with `id > after_id`,
        ASCENDING — the replay input `rebuild_head`/`as_of` fold."""
        ...

    async def as_of(
        self, *, scope: SourceScope, kind: str, object_ref: str,
        through_id: int, limit: int = 1000,
    ) -> tuple[ObservationHead | None, bool]:
        """The object's state folded through observation `through_id` — what the head held at
        that point in retained arrival history. The same fold `current` uses, so the two
        agree by construction.
        """
        ...

    async def recent(
        self, *, scope: SourceScope, since_ms: int = 0, limit: int = 50,
        before_ms: int | None = None,
    ) -> list[StoredObservation]:
        """The scope's newest retained observations at/after `since_ms` (their own
        `occurred_ms`/`received_ms` clock), bounded — the transcript-window read.
        `before_ms` bounds the window at the caller's instant, so a read replaying an
        earlier time sees only what the source had recorded by then.
        """
        ...

    async def by_ids(
        self, *, scope: SourceScope, ids: tuple[int, ...], limit: int = 200,
    ) -> list[StoredObservation]:
        """The rows `ids` names within `scope`, ascending by id, bounded — the batch read a
        grounder makes for the stimuli its agenda names. Scope is the read boundary: an id
        of another scope never resolves.
        """
        ...

    async def resolve_targets(
        self, *, scope: SourceScope, target_key: str, message_id: int,
    ) -> int:
        """Re-link retained observations whose `target` is `target_key` to
        the `messages.id` that just arrived — idempotent, returns how many
        rows gained a link this call."""
        ...

    async def unresolved_targets(
        self, *, scope: SourceScope, limit: int = 200,
    ) -> list[StoredObservation]:
        """Observations whose target the Record still cannot point at —
        retained evidence, linkable, never dropped."""
        ...

    async def aclose(self) -> None: ...


#: How a source's health row came about: a `poll` it made, or a `transition`
#: of an adapter's state observed by the sampler.
SourceHealthEvent = Literal["poll", "transition"]


@runtime_checkable
class SourceHealthLog(Protocol):
    """Source health as Record: every collector poll and every platform adapter's up and down
    transitions are recorded, so "every source healthy for the interval" is a query, not
    an assumption. Append-only.
    """

    async def record(
        self, *, source: str, scope: str, event: SourceHealthEvent, outcome: str,
        at_ms: int, detail: str = "",
    ) -> bool:
        """Append one row; False when it could not be written (logged)."""
        ...

    async def transitions(
        self, *, source: str, since_ms: int,
    ) -> tuple[HealthTransition, ...] | None:
        """`source`'s `transition` rows at or after `since_ms`, oldest first:
        what a poller that has just started rebuilds its halt and back-off
        from. `None` when they could not be read (logged)."""
        ...


@runtime_checkable
class MediaSource(Protocol):
    """One platform's attachment bytes. Never raises — see module docstring."""

    platform: str

    async def fetch(self, *, ref: MediaRef) -> MediaBytes: ...


#: What `BlobStore.delete` did: removed the bytes, found none, or kept them
#: because they were put too recently.
BlobDeletion = Literal["deleted", "absent", "kept"]


@runtime_checkable
class BlobStore(Protocol):
    """Content-addressed byte custody. `put` returns the key it computed."""

    async def put(self, *, data: bytes) -> str: ...

    async def get(self, *, key: str) -> bytes | None: ...

    async def delete(self, *, key: str, idle_seconds: float) -> BlobDeletion:
        """Drop the bytes of `key` unless they were `put` within the last `idle_seconds` by
        the store's own clock: `deleted`, `absent` (nothing was held; a retried deletion
        answers this) or `kept` (a recent `put`).
        """
        ...


@dataclass(frozen=True)
class MediaLookup:
    """Many objects by content address, with an AVAILABILITY axis."""

    available: bool
    objects: Mapping[str, MediaObject] = field(default_factory=dict)
    reason: str = ""
    revoked: frozenset[str] = frozenset()


@runtime_checkable
class MediaObjectStore(Protocol):
    """The unified media index (DEC-138): metadata for every byte Nora holds — inbound
    photos, generated images, fetched attachments — keyed by the same content address the
    `BlobStore` uses. `source` is an attribute; generated objects carry
    prompt/title/description in provenance.
    """

    async def save(self, *, obj: MediaObject) -> bool: ...

    async def comprehend(
        self, *, sha256: str, title: str, description: str, content: str,
        model: str, provenance: dict[str, object] | None = None,
    ) -> bool: ...

    async def search(
        self, *, query: str, limit: int = 20,
        sources: tuple[str, ...] = (), since_ms: int = 0,
    ) -> tuple[MediaObject, ...]: ...

    async def lookup_search(
        self, *, query: str, limit: int = 20,
        sources: tuple[str, ...] = (), since_ms: int = 0,
    ) -> MediaLookup:
        """`search` with the availability axis `lookup` and `lookup_prefix` have: the matches
        newest first (the mapping keeps that order), or `available=False` and no objects
        when the index could not be read. `search` collapses the two into `()`, so a tool
        built on it would say «nothing matched» for a database that was down.
        """
        ...

    async def get(self, *, sha256: str) -> MediaObject | None: ...

    async def lookup(self, *, sha256s: tuple[str, ...]) -> MediaLookup: ...

    async def by_prefix(self, *, handle: str, limit: int = 20) -> tuple[MediaObject, ...]: ...

    async def lookup_prefix(self, *, handle: str, limit: int = 100) -> MediaLookup:
        """`by_prefix` with the availability axis `lookup` has: every object whose sha256
        starts with `handle`, or `available=False` (and no objects) when the index could
        not be read. For a caller that must say «I couldn't check» rather than «there is
        no such picture» (`resolve_room_media`).
        """
        ...


@runtime_checkable
class Transcriber(Protocol):
    """Local speech-to-text for voice notes."""

    async def transcribe(
        self, *, data: bytes, media_type: str, language: str = ""
    ) -> SttResult: ...


@dataclass(frozen=True)
class SttResult:
    """Outcome of one transcription call. `available` is the single truth a caller reads:
    `False` means «could not transcribe», and `reason` names why (`error`, `timeout`,
    `unsupported`, `empty` — an ERROR is never a PASS, R-27).
    """

    available: bool
    text: str = ""
    reason: str = ""


@runtime_checkable
class Speaker(Protocol):
    """Text to speech audio (voice-channel TTS)."""

    async def speak(self, *, text: str, voice: str = "") -> SpeakResult: ...


@dataclass(frozen=True)
class SpeakResult:
    """Outcome of one synthesis call. `available` is the single truth a caller reads."""

    available: bool
    audio: bytes = b""
    media_type: str = ""
    reason: str = ""


_URL_RUN = re.compile(
    r"https?://|www\.|[\w-]+\.(?:com|net|org|io|dev|app|gg|me|co|hk|cn|xyz)(?:/\S*)?",
    re.IGNORECASE,
)
_HANDLE_RUN = re.compile(r"@\S+")
_HEX_RUN = re.compile(r"\b[0-9a-fA-F]{16,}\b")
# A base64-ish run long enough to be a token, required to carry a digit or a
# base64-only character so an ordinary long WORD («antidisestablishment…»)
# is not misread as one. A UUID is mostly dashes and short hex groups, which
# `_HEX_RUN` alone would miss.
_B64_RUN = re.compile(r"\b(?=[A-Za-z0-9+/]*[0-9+/])[A-Za-z0-9+/]{24,}={0,2}\b")
_UUID_RUN = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)


def speakable(text: str) -> bool:
    """The fail-closed content gate for TTS: is this text fit to be READ ALOUD?"""

    return not (
        _URL_RUN.search(text)
        or _HANDLE_RUN.search(text)
        or _UUID_RUN.search(text)
        or _HEX_RUN.search(text)
        or _B64_RUN.search(text)
    )


@runtime_checkable
class VideoReadingStore(Protocol):
    """Durable cache of question-less VIDEO readings, keyed on everything the reading depends
    on (`VideoReadingKey`). Never raises.
    """

    async def get(self, *, key: VideoReadingKey) -> str | None: ...

    async def put(self, *, key: VideoReadingKey, reading: str) -> None: ...


@runtime_checkable
class MediaDescriptionStore(Protocol):
    """The durable half of media dedup. Never raises."""

    async def resolve(self, *, platform: str, token: str) -> MediaBlob | None: ...

    async def describe(self, *, sha256: str) -> str | None: ...

    async def remember(
        self, *, platform: str, token: str, blob: MediaBlob,
        description: str, model: str,
    ) -> None: ...


@dataclass(frozen=True)
class MediaDescription:
    """What an interpreter made of some bytes. Two axes, like `MediaBytes` and `Roster`:
    "could not describe" must stay distinguishable from "described nothing", or a wedged
    model and a blank image become the same value and the counter that says interpretation
    is failing sits at zero.
    """

    available: bool
    text: str = ""
    reason: str = ""
    # Defaulted, so a describer that only produces a sentence (and every
    # existing construction site) stays valid and simply comprehends less.
    title: str = ""
    content: str = ""
    # What the READ itself left worth recording, e.g. for a chunked video: how
    # long the clip was, how much of it actually reached a model, and whether
    # the ceiling is why the rest did not. The caller merges it into
    # `media_objects.provenance` beside the birth record.
    #
    # **RETURNED, not stashed on the adapter.** The comprehension job spawns
    # ONE TASK PER SUBJECT, so a message carrying a video and a photo runs two
    # `describe` calls concurrently on one adapter; state kept on the adapter
    # would race (single-flight is per-sha256, not per-instance), and the chunk
    # record, the RECORDED half of DEC-161, could be lost or land on the wrong
    # row. A value that travels with its result cannot race.
    provenance: dict[str, object] | None = None
    # WHICH MODEL wrote this text. Returned rather than asked of the adapter
    # afterwards, for `provenance`'s reason and one more: the answer is not a
    # function of the MODALITY. A voice note's title and description come from
    # the TEXT model (`comprehension_text_model`), not from the audio
    # describer, so a caller deriving it from the media type would be wrong.
    # Empty means the implementation does not track it and the caller
    # records nothing, which is honest; it never means "the image model".
    model: str = ""


@runtime_checkable
class MediaInterpreter(Protocol):
    """Bytes to a comprehension — title, description, content. Never raises."""

    async def describe(
        self, *, data: bytes, media_type: str, label: str = "", context: str = "",
    ) -> MediaDescription:
        """`context` is a sentence saying what the bytes are (a social item's
        kind and when it was posted), put before the question. Like `label`,
        it is built by code from system facts, never from text anyone typed."""
        ...

    async def summarize(self, *, text: str) -> MediaDescription: ...


class JobStatus(StrEnum):
    """A compute job's current state, as `ComputeBackend.poll` reports it."""

    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


@dataclass(frozen=True)
class JobResult:
    """What `ComputeBackend.poll` returns. `url`/`summary` are populated only
    when `status is SUCCEEDED`; `error` only when `status is FAILED` — never
    both, and `RUNNING` carries neither (there is nothing to report yet)."""

    status: JobStatus
    url: str | None = None
    summary: str | None = None
    error: str | None = None
    # The worker's own account, and the ids of the documents it published. Code reads each id
    # back before delivery (R-100); the prose never names a document the ids do not.
    report: str | None = None
    document_ids: tuple[str, ...] = ()
    # Why a FAILED job failed, as a short name (a limit stop, a timeout); `error` is the text.
    failure_reason: str | None = None
    # The worker's trace, when it has one: written to the row so a finished job links to
    # every model and tool call it made.
    trace_id: str | None = None
    # The worker's checkpoint as `nora.domain.checkpoint.row_payload` shapes it (its lists, and
    # the files code saw it keep), so a delivery can say where a job that stopped had got to.
    checkpoint: Mapping[str, Any] | None = None
    checkpoint_at: datetime | None = None
    # The finished artifact's own bytes, when the backend fetched them (a video clip, from the
    # provider's expiring link): the poller keeps them in the blob store and the media index
    # and the delivery carries them as an attachment, so `url` never reaches the room.
    media: bytes | None = field(default=None, repr=False)
    media_type: str | None = None


@dataclass(frozen=True)
class LaunchRequest:
    """Everything `ComputeBackend.launch` is given."""

    task: str
    platform: str
    conversation_id: str
    conversation_type: str
    requester_person_id: str
    tag_id: str | None = None
    artifact_id: str | None = None
    context: list[dict[str, Any]] | None = None
    payload: Any = None


@runtime_checkable
class ComputeBackend(Protocol):
    """A compute job's execution environment. `launch` returns immediately with a `job_id`;
    the job itself runs out-of-band.
    """

    async def launch(self, *, request: LaunchRequest) -> str: ...

    async def poll(self, *, job_id: str) -> JobResult: ...

    async def cancel(self, *, job_id: str) -> None:
        """Stop a running job. A job already finished, or unknown, is a no-op."""
        ...


@runtime_checkable
class BrowserRunner(Protocol):
    """A whole browser task done for Nora by a sub-agent in this unit's browser: one call in,
    one `BrowseOutcome` out, however many page actions happen in between. `scope` is
    `computer_unit_scope(...)`, chosen by Nora's code.
    """

    async def browse(self, *, scope: str, objective: str,
                     start_url: str | None = None,
                     task_id: UUID | None = None,
                     record: Callable[..., Awaitable[None]] | None = None,
                     ) -> BrowseOutcome: ...


@runtime_checkable
class SandboxRuntime(Protocol):
    """Nora's computer: a persistent, less-trusted machine the computer-use tools execute on.
    `ComputerdRuntime` (`nora.infra.computer.client`) talks to `computerd` in an sbx
    microVM; `FakeSandboxRuntime` is its in-memory twin, and both pass
    `tests/contract/test_sandbox_runtime_contract.py`.
    """

    async def run(
        self, *, scope: str, command: str, timeout_s: float,
        limits: Mapping[str, int] | None = None,
    ) -> RunResult:
        """`limits` is the RESERVED per-command resource slot (`[computer]
        limits`): sent only when it names at least one limit, and ignored by
        computerd (the computer is semi-trusted, so no limits are applied)."""
        ...

    async def read(
        self, *, scope: str, path: str, offset: int = 0, limit: int | None = None,
    ) -> FileResult: ...

    async def write_text(self, *, scope: str, path: str, content: str) -> OpResult: ...

    async def edit(self, *, scope: str, path: str, old: str, new: str) -> OpResult: ...

    async def files(self, *, scope: str, pattern: str = "**/*") -> ListResult: ...

    async def fetch(self, *, scope: str, path: str, max_bytes: int) -> BytesResult: ...

    async def put(self, *, scope: str, path: str, data: bytes) -> OpResult: ...

    async def state(self, *, scope: str) -> StateResult:
        """What the computer holds for `scope` now: its newest files and its tmux sessions.
        Read fresh on every call; a caller may keep it for seconds
        (`ComputerContextReader`).
        """
        ...


@runtime_checkable
class ReverseGeocoder(Protocol):
    """coordinate → a human place name, or None. The presence collector's optional address
    source.
    """

    async def address_for(self, *, lat: float, lng: float) -> str | None: ...


@dataclass(frozen=True)
class PlaceArea:
    """The areas a place lies in, named by a geocoder's structured address components and
    joined «中文 / English» like the address: `district` the neighbourhood (旺角 / Mong Kok),
    `city` the locality or first-level area that holds it (九龍 / Kowloon). Either may be
    None.
    """

    district: str | None = None
    city: str | None = None

    def __bool__(self) -> bool:
        return bool(self.district or self.city)


def join_bilingual(zh: str | None, en: str | None) -> str | None:
    """«中文 / English» when both are given and differ, else whichever is: the
    one join every geocoder answer is stored in (an address, a district)."""
    zh, en = (zh or "").strip() or None, (en or "").strip() or None
    if zh and en and zh != en:
        return f"{zh} / {en}"
    return zh or en


@runtime_checkable
class GeocodeCacheStore(Protocol):
    """The durable half of `CachingBilingualGeocoder`'s cache. NEVER raises — a store failure
    costs a re-geocode next time, never the caller's answer.
    """

    async def get(self, *, lat_rounded: float, lng_rounded: float) -> str | None: ...
    async def put(
        self, *, lat_rounded: float, lng_rounded: float, address: str,
        area: PlaceArea | None = None,
    ) -> None: ...
    async def nearest_within(
        self, *, lat: float, lng: float, radius_m: float
    ) -> str | None: ...
    async def area_within(
        self, *, lat: float, lng: float, radius_m: float
    ) -> PlaceArea | None: ...


@runtime_checkable
class WeatherProvider(Protocol):
    """Current weather for a place, as a `WeatherObservation`, or None. NEVER raises — a
    failure is a missing reading, and the `weather` tool says so rather than the loop
    paying for an exception (R-5, the grounding discipline).
    """

    async def current(
        self, *, place: str | None = None, forecast: bool = False,
    ) -> WeatherObservation | None: ...


@runtime_checkable
class ParkingProvider(Protocol):
    """Real-time parking vacancy for a named HK car park, or None. NEVER raises — a failure
    is a missing reading, and the `parking_status` tool reports `unavailable` rather than
    the loop paying for an exception (R-5, the same grounding discipline as
    `WeatherProvider`).
    """

    async def vacancy(
        self, *, name: str, strict: bool = False,
    ) -> dict[str, Any] | None: ...


@runtime_checkable
class StreetParkingProvider(Protocol):
    """Metered on-street parking near a point — the street row `find_parking` appends. NEVER
    raises — `None` is a missing reading and the tool reports `unavailable` (R-5), never a
    confident zero.
    """

    async def near(
        self, *, lat: float, lng: float, radius_m: float = ...,
    ) -> StreetParking | None: ...


@runtime_checkable
class SearchProvider(Protocol):
    """`query -> {status, results}` web search, and `url -> {status, content}` page
    extraction, behind the `web_search`/`web_fetch` tools (DEC-73, DEC-116). NEVER raises
    — a transport/auth failure is `{"status": "unavailable"}`, never an exception into the
    loop (R-5).
    """

    async def search(self, *, query: str) -> dict[str, Any]: ...

    async def fetch(self, *, url: str, max_chars: int | None = None) -> dict[str, Any]: ...


@dataclass(frozen=True)
class SteamPlayerState:
    """One Steam account's live player summary, as the `online_now` tool reads it.
    `personastate` is Steam's own integer (0 offline, 1 online, 2 busy, 3 away, 4 snooze,
    5 looking-to-trade, 6 looking-to-play) — carried RAW, never flattened to a bool,
    because "away" and "snooze" are answers the model must be able to give.
    """

    steam_id: str
    personastate: int
    profile_public: bool
    game: str | None = None
    game_id: str | None = None


@runtime_checkable
class SteamPresenceProvider(Protocol):
    """Live Steam player summaries behind the `online_now` tool NEVER raises — `None` is the
    WHOLE READ being unavailable (transport failure, auth failure, a body that is not
    Steam's envelope), and the tool reports `unavailable` (R-5), never a confident
    "everyone is offline". A request the server answered fine simply omits the ids it does
    not know, so an ABSENT KEY is that account's `nothing_found` — the two never share a
    shape.
    """

    async def summaries(
        self, *, steam_ids: frozenset[str],
    ) -> dict[str, SteamPlayerState] | None: ...


@runtime_checkable
class SocialProvider(Protocol):
    """`{platform, what, target, limit} -> {status, ...}` social reads, behind the `x_read`,
    `x_search` (DEC-201), `instagram_read` and `instagram_search` tools. NEVER raises — a
    transport failure of the bridge call is `{"status": "unavailable"}`, never an
    exception into the loop (R-5), and the R-27 three states apply end to end: an error is
    never a `nothing_found`.
    """

    async def read(
        self, *, platform: str, what: str, target: str, limit: int,
    ) -> dict[str, Any]: ...


@runtime_checkable
class SocialSubjectIndex(Protocol):
    """`person_id -> the network id Nora may read, and whether she may`."""

    async def igids_for(self, *, person_id: str) -> frozenset[str] | None: ...

    async def is_tier_zero(self, *, person_id: str) -> bool: ...

    async def person_for_igid(self, *, igid: str) -> str | None: ...

    async def members(self) -> frozenset[str] | None:
        """Every person `is_tier_zero` answers True for, less anyone whose `identity.toml`
        block sets `social = false`: the social stream's membership
        (docs/design/cognition/loop.md), or `None` when the index could not be read.
        """
        ...


@dataclass(frozen=True)
class UsernameLookup:
    """The answer to «which igid holds this Instagram username?»."""

    status: Literal["found", "none", "unavailable"]
    igid: str = ""


@runtime_checkable
class InstagramAccountLookup(Protocol):
    """`username -> igid`, over the instagram-bridge's exact lookup (`GET
    /accounts?username=`).
    """

    async def igid_for_username(self, *, username: str) -> UsernameLookup: ...


@runtime_checkable
class SocialSource(Protocol):
    """One network's social output, read for the social stream: `probe` is the cheap look
    that decides whether `story` or `list_items` runs, `read_item` opens one listed post
    or reel. The poller and the Record never name a network; each implements this.
    """

    network: str
    capabilities: frozenset[Cap]
    probe_cost: int

    async def probe(self, *, account: Account) -> Probe | Failed: ...

    async def story(self, *, account: Account) -> StorySnapshot | Failed: ...

    async def list_items(
        self, *, account: Account, after: str | None,
    ) -> Page | Failed: ...

    async def read_item(self, *, ref: ItemRef) -> SocialItem | Failed: ...

    async def healthy(self) -> bool:
        """True only when the login's session is known to be able to read;
        False when it is not, or when that cannot be told."""
        ...


@runtime_checkable
class LinkPreviewSource(Protocol):
    """`url -> LinkPreview | None` — the OpenGraph read behind an outbound preview card.
    **NEVER raises**, and `None` is the only failure value.
    """

    async def preview_for(self, *, url: str) -> LinkPreview | None: ...


@runtime_checkable
class ExternalFilesSource(Protocol):
    """One file provider, read-only."""

    name: str

    def recognise(self, *, url: str) -> ExternalFileRef | None: ...

    async def describe(self, *, ref: ExternalFileRef) -> ExternalFile: ...

    async def read(self, *, ref: ExternalFileRef, part: int) -> FilePart: ...

    async def fetch_bytes(
        self, *, ref: ExternalFileRef, accept: tuple[str, ...] = (),
    ) -> FileBytes: ...


@runtime_checkable
class EngagePolicy(Protocol):
    """Async by design — see module docstring."""

    async def should_engage(self, *, message: NormalizedMessage) -> EngageDecision: ...


@runtime_checkable
class ContextAssembler(Protocol):
    async def assemble(self, *, request: EngagementRequest) -> TagContext: ...


@dataclass(frozen=True)
class Proposal:
    """One validated result an adaptor wants written, with the provenance that says what
    produced it.
    """

    payload: object
    instruction_sha256: str
    model: str
    established_by: str
    # The candidate row this proposal SETTLES, when the adaptor knows it —
    # adaptor-supplied, never model-authored, and never round-tripped through a
    # prompt (it is a uuid, and `dream_screen` drops any envelope item carrying
    # one). `None` for an adaptor with no candidate tier behind it.
    #
    # It lets a sink join back to the candidate by IDENTITY rather than by
    # re-deriving it from the payload's words: a model rewording a claim by one
    # character would make a words-based join miss and report a WIRING GAP, and
    # a triple match against the whole table could donate a settled candidate's
    # provenance to an unrelated later fact.
    candidate_id: str | None = None


#: Legacy Dreamer config defaults still accepted by the configuration schema.
DEFAULT_DREAM_STORE_TIMEOUT_SECONDS = 15.0
DREAM_MAX_STORE_CALLS_PER_TICK = 20


@dataclass(frozen=True)
class ResolvedTrack:
    """What `TrackSource.resolve` hands back — enough to start playback and enough to persist
    as a `music_queue` row. `stream_url` points at the underlying host's own CDN, not
    anything Nora serves — short-lived by that host's own policy, never persisted past the
    row's `url` column, which stores `locator` — a resolve INPUT to re-derive from, not a
    cache of `stream_url`.
    """

    title: str
    stream_url: str
    duration_seconds: int | None
    source: str
    source_id: str
    locator: str


@runtime_checkable
class TrackSource(Protocol):
    """A query or URL, resolved to zero or more `ResolvedTrack`s — an empty sequence, never
    `None`, when nothing resolves. NEVER raises, matching
    `WeatherProvider`/`SearchProvider`'s discipline in this file rather than
    `ComputeBackend`'s: this resolves a fixed, deterministic lookup, it does not launch a
    job.
    """

    async def resolve(self, *, query_or_url: str) -> Sequence[ResolvedTrack]: ...

    async def related(self, *, locator: str) -> Sequence[ResolvedTrack]:
        """Tracks to autoplay after `locator` finishes with nothing queued behind it —
        YouTube's own "Mix"/autoplay-radio recommendations seeded from that one track, in
        `YtDlpSource`. An empty sequence (never an exception, same discipline as
        `resolve`) covers every reason there is nothing to offer: the source has no notion
        of recommendations at all, the seed track has none, or the lookup failed — the
        caller's only correct response to an empty sequence is to fall through to its
        ordinary "queue is empty" behaviour, never to retry or guess a track.
        """
        ...

    async def refresh_session(self) -> None:
        """Throw away whatever per-source session state the implementation holds, so the NEXT
        `resolve` negotiates a new one. Called when a stream this source resolved turned
        out to be unplayable, before the retry re-resolves it.
        """
        ...


@dataclass(frozen=True)
class MusicToolOutcome:
    """What a Nora agent music tool hands back — this file's R-27 three-state discipline:
    `ok` / `nothing_found` / `unavailable`, never conflated. `title`/`url` are only
    meaningful on `ok`; `queued` distinguishes "started playing" from "added to the queue
    behind something already playing" (same distinction `/music play`'s reply carries as
    `Now playing` vs `Queued`).
    """

    status: Literal["ok", "nothing_found", "unavailable"]
    title: str | None = None
    url: str | None = None
    queued: bool = False
    note: str = ""


@runtime_checkable
class MusicToolBridge(Protocol):
    """What a Nora agent tool needs to control Discord music without `nora.agent` ever
    importing `discord.py` directly — `nora.agent` and `nora.platform` are PEERS in this
    repo's layered-architecture contract, neither may import the other, so this port is
    the seam. NEVER raises, matching `TrackSource`/`WeatherProvider`'s discipline in this
    file.
    """

    async def play(
        self, *, conversation_id: str, sender_ids: frozenset[str], query_or_url: str,
    ) -> MusicToolOutcome: ...

    async def skip(self, *, conversation_id: str) -> MusicToolOutcome: ...

    async def top(self, *, conversation_id: str, position: int) -> MusicToolOutcome: ...

    async def stop(self, *, conversation_id: str) -> MusicToolOutcome: ...

    async def status(self, *, conversation_id: str) -> MusicToolOutcome: ...

    async def set_volume(
        self, *, conversation_id: str, percent: int,
    ) -> MusicToolOutcome: ...


@dataclass(frozen=True)
class VoiceChannelRef:
    """A live voice-channel membership, as the `online_now` tool reports it.
    `channel_id` is the platform's own snowflake and `channel_name` is
    what the model actually says; either may be all the platform exposes."""

    channel_id: str
    channel_name: str | None = None


@runtime_checkable
class VoicePresenceSource(Protocol):
    """Who is in a Discord voice channel RIGHT NOW, behind the `online_now` tool — a
    READ-ONLY seam so `nora.agent` never imports `discord.py` (same layered-architecture
    argument `MusicToolBridge`'s docstring gives). NEVER raises — `None` is "no live
    client / the read failed", and the tool reports `unavailable` (R-5), never "nobody is
    in voice".
    """

    async def in_voice(
        self, *, member_ids: frozenset[str],
    ) -> dict[str, VoiceChannelRef] | None: ...


@dataclass(frozen=True)
class DiscordPresenceState:
    """One member's per-person Discord presence, as the `online_now` tool reports it:
    Discord's own status word plus rich presence. `status` is whatever `member.status`
    gives (`online` / `idle` / `dnd` / `offline` — an invisible member presents to the bot
    as `offline`, so `offline` stays honest: checked-and-offline, never a guess).
    """

    status: str
    game: str | None = None
    listening: str | None = None
    custom_status: str | None = None


@runtime_checkable
class DiscordPresenceSource(Protocol):
    """Per-person Discord presence — status + rich presence — behind `online_now`'s `online`
    arm (presence, NOT voice-channel membership, is what "Discord online" means). A
    READ-ONLY seam so `nora.agent` never imports `discord.py` (same layered-architecture
    argument `VoicePresenceSource`'s docstring gives).
    """

    async def presence(
        self, *, member_ids: frozenset[str],
    ) -> dict[str, DiscordPresenceState] | None: ...


@dataclass(frozen=True)
class ImageReference:
    """A reference image for editing/conditioning: a Nora-held custody handle."""

    marker_code: str


# Resolves a marker code to bytes — the custody check. The CALLER (the tool
# closure) supplies it per turn: it reads the caller's own conversation store,
# so a code from another conversation resolves to nothing — except the one
# canonical self row (DEC-193, `ImageReference` above). Domain keeps the
# alias so the port can type the per-call resolver.
ReferenceResolver = Callable[[str], Awaitable[bytes | None]]


@dataclass(frozen=True)
class ImageSize:
    """A resolution tier + aspect ratio, mapped per-provider."""

    tier: Literal["small", "medium", "large"] = "medium"
    aspect_ratio: Literal["1:1", "16:9", "9:16", "3:2", "2:3"] = "1:1"


@dataclass(frozen=True)
class ImageResult:
    """Outcome of an image-generation attempt — this file's R-27 three-state discipline: `ok`
    / `nothing_found` / `unavailable`, never conflated.
    """

    status: Literal["ok", "nothing_found", "unavailable"]
    artifact: str | None = None
    provider: str = ""
    reason: str = ""
    raw: bytes | None = None
    media_type: str = ""


@runtime_checkable
class ImageGenerator(Protocol):
    """Provider boundary for generating images from text prompts."""

    @property
    def max_reference_images(self) -> int: ...
    @property
    def max_gif_frames(self) -> int: ...

    async def generate(
        self,
        *,
        prompt: str,
        reference_images: Sequence[ImageReference] | None = None,
        size: ImageSize | None = None,
        quality: Literal["standard", "quality"] | None = None,
        reference_resolver: ReferenceResolver | None = None, gif_frames: int | None = None,
    ) -> ImageResult: ...

    async def health(self) -> bool: ...


@runtime_checkable
class StandingStore(Protocol):
    """Where the debrief's per-conversation position is read and revised."""

    async def read(
        self, *, platform: str, conversation_id: str
    ) -> Standing | None:
        """This conversation's current position, or `None` if it has none."""
        ...

    async def write(self, *, standing: Standing, source: str = "fold") -> None:
        """Revise the row in place, keyed `(platform, conversation_id)`."""
        ...


@runtime_checkable
class DecisionLogStore(Protocol):
    """Where every ambient decision is written, and where the NEXT decider reads what the
    others already did.
    """

    async def append(self, *, row: DecisionRow) -> None:
        """Write one decision. Raises if the `id` already exists."""
        ...

    async def recent(
        self, *, conversation_id: str, since_ms: int, limit: int = ...,
    ) -> Sequence[DecisionRow]:
        """This room's decisions at or after `since_ms`, the NEWEST `limit` of them, returned
        OLDEST-FIRST.
        """
        ...

    async def recent_for_unit(
        self, *, unit: str, since_ms: int,
        writers: Sequence[str] = ..., limit: int = ...,
    ) -> Sequence[DecisionRow]:
        """The same read across every room of one unit, narrowed to `writers`. Same bounds,
        same order, same tie-break.
        """
        ...
# Retained citation: R-12
# Retained citation: R-17
# Retained citation: DEC-13
# Retained citation: DEC-43
# Retained citation: R-20
# Retained citation: R-5
# Retained citation: DEC-34
# Retained citation: DEC-82
# Retained citation: R-18
# Retained citation: R-18
# Retained citation: R-17
# Retained citation: DEC-82
# Retained citation: R-5
# Retained citation: R-27
# Retained citation: DEC-138
# Retained citation: R-27
# Retained citation: DEC-161
# Retained citation: R-100
# Retained citation: R-27
# Retained citation: R-5
# Retained citation: DEC-24
# Retained citation: R-5
# Retained citation: R-27
# Retained citation: R-5
# Retained citation: DEC-73
# Retained citation: R-5
# Retained citation: DEC-157
# Retained citation: DEC-73
# Retained citation: DEC-87
# Retained citation: R-5
# Retained citation: DEC-201
# Retained citation: R-5
# Retained citation: R-27
