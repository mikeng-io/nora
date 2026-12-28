"""Domain ports and their value types. Keep parameters keyword-only so callers can survive added
options. Live reads distinguish unavailable sources from successful empty results."""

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
from nora.domain.image_models import ImageReference as ImageReference
from nora.domain.image_models import ImageResult as ImageResult
from nora.domain.image_models import ImageSize as ImageSize
from nora.domain.image_models import ReferenceResolver as ReferenceResolver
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
)
from nora.domain.observations import Observation as Observation
from nora.domain.observations import ObservationHead as ObservationHead
from nora.domain.observations import SourceScope as SourceScope
from nora.domain.observations import StoredObservation as StoredObservation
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

# Check every PlatformIdentity alias for self messages because a sender can appear as a
# phone number or UUID. Re-export explicitly to retain wildcard imports.


@dataclass(frozen=True)
class SendResult:
    """Only confirmed sends carry native IDs. Signal uses the platform timestamp. Respect
    retry_after for rate limits, but never retry an uncertain send because it may have landed."""

    ok: bool
    retryable: bool = False
    retry_after: float | None = None
    timestamp: int | None = None
    uncertain: bool = False
    platform_message_id: str | None = None
    platform_message_ids: tuple[str, ...] = ()
    supported: bool = True  # False when the platform has no such effect: nothing was sent
    never_left: bool = False  # refused before anybody was asked, so it may be tried again


@dataclass(frozen=True)
class OutboundQuote:
    """Thread replies only onto recorded rows. Neither the model nor a sender-supplied quote proves
    the parent. Send unthreaded if the platform cannot represent it."""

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
    """Distinguish an unsupported reaction from a failed attempt. Only a failure
    on a supported platform warrants an alert."""

    ok: bool
    supported: bool = True


@dataclass(frozen=True)
class Mention:
    """A resolved mention in UTF-16 code units over the final text. Non-BMP characters occupy two
    units. Preserve the authored span when no platform username is available."""

    start: int
    length: int
    recipient: str
    # Instagram only: its chip renders only when the span reads literally "@" + username.
    handle: str | None = None


class Style(StrEnum):
    """Exact signal-cli wire spellings. An unsupported style rejects the entire send."""

    BOLD = "BOLD"
    ITALIC = "ITALIC"


@dataclass(frozen=True)
class TextStyle:
    """Style range in UTF-16 code units. Drop unrepresentable ranges because
    signal-cli rejects the whole message."""

    start: int
    length: int
    style: Style


@dataclass(frozen=True)
class Styled:
    """Keep styles with the final text because subsequent edits invalidate UTF-16 offsets."""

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
    """Signal requires sender-generated previews. A data URI lets signal-cli read
    the thumbnail without sharing a filesystem."""

    url: str
    title: str
    description: str = ""
    image_data_uri: str | None = None


@dataclass(frozen=True)
class AdapterHealth:
    """Transport health; a degraded adapter may still be connected, so it says why."""

    platform: str
    connected: bool
    last_event_age_seconds: float | None = None
    degraded: bool = False
    detail: str = ""
    #: Events Nora refused that the bridge keeps as evidence, and the oldest's age; None when
    #: the bridge does not say, as a bridge on the queue does not: Nora keeps those.
    set_aside: int | None = None
    set_aside_oldest_seconds: float | None = None
    signed_out: bool = False  # Her account there stays shut until a person mends it.


@dataclass(frozen=True)
class EngageDecision:
    """Keep rationale and threshold with confidence for prefill. Only engage admits
    explicit engagement. Ambient records the room grant."""

    engage: bool
    reason: str
    rationale: str | None = None
    confidence: float | None = None
    threshold: float | None = None
    allow_episode: bool = False
    ambient: bool = False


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
    """Who is in a room, or an unavailable read. One member's id forms stay grouped."""

    available: bool
    members: tuple[frozenset[str], ...] = ()
    member_names: Mapping[str, tuple[str, ...]] = field(default_factory=dict, hash=False)
    outside: frozenset[str] = frozenset()  # ids of `members`, on a server's list, not in the room
    room_name: str = field(default="", compare=False)
    server_name: str = field(default="", compare=False)

    @property
    def readers(self) -> tuple[frozenset[str], ...]:  # who is in the room: ask it, not `members`
        return tuple(account for account in self.members if not account & self.outside)


@dataclass(frozen=True)
class RoomActivity:
    """Human activity since the cutoff, never Nora's own. None: nobody spoke, not the epoch."""

    count: int
    last_ts: int | None = None
    # Distinct people over the same window, by sender ID where a speaker is unresolved.
    speakers: int = 0


@runtime_checkable
class ChannelDirectory(Protocol):
    """Live guild directory for policy expansion; no access when a guild cannot be listed."""

    def guild_channels(self, *, guild_id: str) -> Mapping[str, str] | None:
        """Map text, announcement and forum room IDs to names; None if they cannot be listed."""

    def guild_categories(self, *, guild_id: str) -> Mapping[str, str] | None:
        """The category name of each room ID that stands in one; None when that is not known."""

    def listing_age(self, *, guild_id: str) -> float:
        """At least how many seconds ago the listing `guild_channels` gives now was read from
        its source, counted from before that read; asked only when it gives one."""

    def parent_channel(self, *, channel_id: str) -> str | None:
        """The channel `channel_id` is a thread OF, or `None` when it is not a thread (or is
        unknown). A forum post is a thread by this contract: its parent is the forum channel."""


@runtime_checkable
class RosterSource(Protocol):
    """Optional live membership: a failed read is an unavailable roster, so the turn goes on."""

    platform: str

    async def roster(self, *, conversation_id: str) -> Roster: ...


@runtime_checkable
class PlatformAdapter(Protocol):
    """Parses its own wire events. One platform key serves identity, health and routing."""

    platform: str

    async def resolve_identity(self) -> PlatformIdentity: ...

    async def listen(
        self, *, on_message: Callable[[NormalizedMessage], Awaitable[None]]
    ) -> None: ...

    # Decorations are optional so an adapter can still deliver plain text.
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
    # Signal addresses reactions by author and timestamp, Discord by message ID.
    # Neither identifies the other.

    async def health(self) -> AdapterHealth: ...


@runtime_checkable
class RecordStore(Protocol):
    """The store owns retention limits and the runtime schedules pruning.
    Callers only need message access and attribution."""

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
        self, *, platform: str, conversation_id: str, since_ts: int, limit: int,
        as_of_ms: int | None = None,
    ) -> list[TranscriptRow]:
        """Visible non-Nora media in this platform's room since the cutoff, newest first, beyond
        the transcript window too. Bound rows and folds by as_of_ms. Raise on read failure."""
        ...

    async def external_file_rows(
        self, *, platform: str, conversation_id: str, since_ts: int, limit: int,
        as_of_ms: int | None = None,
    ) -> list[TranscriptRow]:
        """Apply media_rows visibility and replay bounds to shared file links."""
        ...

    async def recent_before(
        self, *, conversation_id: str, before_ts: int, limit: int,
        as_of_ms: int | None = None, kind: TranscriptKind = "all",
    ) -> list[TranscriptRow]:
        """Return the newest rows strictly before before_ts in chronological order.
        A replay cutoff also bounds revisions."""
        ...

    async def depth_to(self, *, conversation_id: str, ts: int,
                       as_of_ms: int | None = None) -> int | None:
        """Rows at or after ts up to `as_of_ms`, ties included: the `recent` limit reaching ts."""
        ...

    async def since(
        self, *, conversation_id: str, after_id: int, limit: int
    ) -> list[TranscriptRow]:
        """Human rows after the cursor in ascending ID order. Exclude Nora at source
        so derivation cannot learn from her own output."""
        ...

    async def since_including_nora(
        self, *, conversation_id: str, after_id: int, limit: int
    ) -> list[TranscriptRow]:
        """Page forward by ID including Nora, because the conversation fold needs both sides."""
        ...

    async def by_ids(
        self, *, platform: str, conversation_id: str, ids: Sequence[int],
        as_of_ms: int | None = None,
    ) -> tuple[dict[int, TranscriptRow], frozenset[int]]:
        """Batch resolve known IDs into visible rows and deleted IDs. Empty input needs no query."""
        ...

    async def set_delivery_outcome(
        self, *, row_id: int, status: DeliveryStatus, ts: int | None = None,
        platform_message_id: str | None = None,
        platform_message_ids: tuple[str, ...] | None = None,
    ) -> None: ...

    async def find_edited(
        self, *, conversation_id: str, target: EditTarget, sender_id: str,
    ) -> EditedMessage | None:
        """Return the current revision or None. A native handle can identify the
        target without a sender on Instagram."""
        ...

    async def quoted_ts_of(self, *, conversation_id: str, ts: int) -> int:
        """Resolve a visible edit timestamp to the original for Signal quotes. Exact
        message timestamps win. Leave unknown timestamps unchanged."""
        ...

    async def append_edit(
        self, *, message_id: int, message: NormalizedMessage, tx_hook: Any = None,
    ) -> None:
        """Record one edit of the `messages` row `message_id`. Append-only: the row it edits is
        never updated (A9); the transcript reads fold the newest edit onto it instead."""
        ...

    async def append_reaction(
        self, *, message_id: int, message: NormalizedMessage, person_id: str | None,
    ) -> int:
        """Append reactions and withdrawals as events on the message. Never rewrite
        history or add transcript lines."""
        ...

    async def append_delete(
        self, *, message_id: int, message: NormalizedMessage, person_id: str | None,
    ) -> int:
        """Record that the `messages` row `message_id` was deleted or unsent
        on its platform; returns the new row's id. This write does NOT hide
        the row: the touch stage calls `hide_message` right after it."""
        ...

    async def hide_message(self, *, message_id: int, now_ms: int) -> bool:
        """Hide a message from replay and rendering once, preserving the first
        timestamp and derived data. Return whether visibility changed."""
        ...

    async def unattributed(self, *, limit: int) -> list[UnattributedRow]: ...

    async def set_person_id(self, *, row_id: int, person_id: str) -> None: ...

    async def room_activity(
        self, *, conversation_id: str, since_ts: int,
        platform: str | None = None, as_of_ms: int | None = None,
    ) -> RoomActivity:
        """Aggregate human messages, distinct speakers and latest activity directly,
        because a transcript window caps the count."""
        ...

    async def stats(self) -> dict[str, Any]: ...  # Physical counts and schema revision.

    async def aclose(self) -> None: ...


@runtime_checkable
class StimulusStore(Protocol):
    """Append-only stimuli and wake history with independent progress per unit and mode."""

    async def append(self, *, stimulus: NewStimulus, recorded_at_ms: int) -> int | None:
        """Return the new ID or None on duplicate time, rollup or social references
        within a unit, preventing repeated wakeups on recomputation."""
        ...

    async def existing_id(self, *, unit: str, kind: str, ref: str) -> int | None:
        """Check whether an uncertain append committed before attempting another
        write. Message references need not be unique."""
        ...

    async def view(
        self, *, unit: str, mode: str, now_ms: int, limit: int,
        stale_before_ms: int | None = None,
    ) -> UnitView:
        """Read the latest wake, pending stimuli in ID order, carries and latest
        human activity per unit and mode. Failed or expired claims release work.
        Unclaimed items stay pending independently."""
        ...

    async def record_wake(
        self, *, wake: NewWake, recorded_at_ms: int, guard: WakeGuard | None = None,
    ) -> int | None:
        """Atomically record the wake and claims if the guarded wake and outcome
        still match. Return None on conflict so the next tick reads afresh."""
        ...

    async def record_outcome(
        self, *, outcome: NewWakeOutcome, carries: Sequence[NewCarry] = (),
        recorded_at_ms: int,
    ) -> RecordedOutcome:
        """Commit the first outcome with its carries under the unit lock. Only
        closed wakes may carry work. A superseded close records timeout without
        carries to prevent double processing."""
        ...

    async def open_wakes(self, *, recorded_before_ms: int) -> Sequence[WakeRow]:
        """List tracked wakes before the cutoff without outcomes, oldest first. Age
        alone cannot establish failure."""
        ...

    async def retract(
        self, *, unit: str, stimulus_id: int, reason: str, recorded_at_ms: int,
    ) -> bool:
        """Mark one stimulus retracted so no read ever counts it (pending, carried or a pending
        self-wake). Append-only: the stimulus row stays. False when it was already retracted."""
        ...

    async def retract_self(
        self, *, unit: str, wake_ref: str, keep: int | None, reason: str,
        recorded_at_ms: int,
    ) -> int:
        """Retract self stimuli by wake reference except keep, including orphaned
        writes the ledger never recorded."""
        ...

    async def aclose(self) -> None: ...


@dataclass(frozen=True)
class NewCarry:
    """An unseen stimulus deferred by a closed wake, committed with its outcome. `strike` is a
    legacy storage column, always zero for new carries. `waits` retains unreadable input without
    starting a wake by itself."""

    unit: str
    stimulus_id: int
    strike: int
    state: str
    session_id: int | None = None
    waits: bool = False


CARRY_STATES: tuple[str, ...] = ("carried", "released", "struck")


@dataclass(frozen=True)
class NewWakeOutcome:
    """How one tracked wake ended (`cognition_wake_outcome`), with the session that ran for it when
    one was recorded (None: it ended before a session row existed, or its agenda was empty)."""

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
    """Scoped observation history and folded heads; `before_ms` keeps rows known by then."""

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
        """Atomically record, fold and await the transaction hook. Replayed source digests return
        None. Only the affected target can be relinked, independently of the delivered utterance."""
        ...

    async def current(
        self, *, scope: SourceScope, kind: str, object_ref: str,
    ) -> ObservationHead | None:
        """The object's folded head, or None when nothing is recorded for
        it — «nothing recorded», never a fabricated empty state."""
        ...

    async def heads(
        self, *, scope: SourceScope, kind: str | None = None,
        limit: int = 100, before_ms: int | None = None,
    ) -> list[ObservationHead]:
        """The objects with recorded state in this scope, bounded — the
        discovery read (a room's polls, its pin set)."""
        ...

    async def head_for_handle(
        self, *, scope: SourceScope, handle: str, before_ms: int | None = None,
    ) -> ObservationHead | None:
        """Resolve the exact scoped handle across the entire retained history,
        including objects outside the discovery page."""
        ...

    async def history(
        self, *, scope: SourceScope, kind: str, object_ref: str,
        after_id: int = 0, limit: int = 1000, before_ms: int | None = None,
    ) -> list[StoredObservation]:
        """The object's retained observations with `id > after_id`,
        ASCENDING — the replay input `rebuild_head`/`as_of` fold."""
        ...

    async def as_of(
        self, *, scope: SourceScope, kind: str, object_ref: str,
        through_id: int | None, limit: int = 1000, before_ms: int | None = None,
    ) -> tuple[ObservationHead | None, bool]:
        """Fold history through `through_id` (None: all of it); a head ending earlier is partial."""
        ...

    async def recent(
        self, *, scope: SourceScope, since_ms: int = 0, limit: int = 50,
        before_ms: int | None = None,
    ) -> list[StoredObservation]:
        """Read the newest retained observations since the cutoff, bounded by replay
        time. An empty account key selects the room."""
        ...

    async def by_ids(
        self, *, scope: SourceScope, ids: tuple[int, ...], limit: int = 200,
        before_ms: int | None = None,
    ) -> list[StoredObservation]:
        """Resolve scoped IDs in ascending order. An empty account key spans
        accounts within the same platform, conversation and thread."""
        ...

    async def resolve_targets(
        self, *, scope: SourceScope, target_key: str, message_id: int,
    ) -> int:
        """Re-link retained observations whose `target` is `target_key` to the `messages.id` that
        just arrived — idempotent, returns how many rows gained a link this call."""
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
    """Append poll and adapter transitions so gaps are observable. Recording
    failures must never interrupt collection."""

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
    """Optional attachment reads must distinguish unavailable bytes from an empty
    result without raising."""

    platform: str

    async def fetch(self, *, ref: MediaRef) -> MediaBytes: ...


#: What `BlobStore.delete` did: removed the bytes, found none, or kept them
#: because they were put too recently.
BlobDeletion = Literal["deleted", "absent", "kept"]


@runtime_checkable
class BlobStore(Protocol):
    """Content-addressed storage. Check other references before deletion because
    several rows can share a key."""

    # No key argument: a store where the caller chooses the key is not content-addressed.
    async def put(self, *, data: bytes) -> str: ...

    async def get(self, *, key: str) -> bytes | None: ...

    async def delete(self, *, key: str, idle_seconds: float) -> BlobDeletion:
        """Check idle age and remove atomically against put. Even duplicate puts
        protect pending references. Raise if deletion cannot be confirmed."""
        ...


@dataclass(frozen=True)
class MediaLookup:
    """Distinguish unavailable storage, absent objects and requested keys revoked for privacy."""

    available: bool
    objects: Mapping[str, MediaObject] = field(default_factory=dict)
    reason: str = ""
    revoked: frozenset[str] = frozenset()


@runtime_checkable
class MediaObjectStore(Protocol):
    """Shared media metadata. Preserve creation provenance separately from subsequent readings."""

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
        """Search newest first, preserving the distinction between unavailable
        storage and no matches. A since_ms of 0 is no bound."""
        ...

    async def get(self, *, sha256: str) -> MediaObject | None: ...

    async def lookup(self, *, sha256s: tuple[str, ...]) -> MediaLookup: ...

    async def by_prefix(self, *, handle: str, limit: int = 20) -> tuple[MediaObject, ...]: ...

    async def lookup_prefix(self, *, handle: str, limit: int = 100) -> MediaLookup:
        """Find all matching SHA-256 prefixes or report unavailable if the read fails."""
        ...


@runtime_checkable
class Transcriber(Protocol):
    """Local voice transcription. Disabled or unconfigured speech recognition leaves
    the capability absent. Never raises into ingest: a failure is an unavailable result
    and the voice note is still recorded."""

    async def transcribe(
        self, *, data: bytes, media_type: str, language: str = ""
    ) -> SttResult: ...


@dataclass(frozen=True)
class SttResult:
    """Transcription availability distinguishes a failed read from successful silence."""

    available: bool
    # Traditional Chinese: the endpoint applies OpenCC s2t.
    text: str = ""
    reason: str = ""


@runtime_checkable
class Speaker(Protocol):
    """Voice-channel synthesis, optional when disabled or unconfigured. Never raises into
    a turn: a failure is an unavailable result and the turn proceeds text-only."""

    async def speak(self, *, text: str, voice: str = "") -> SpeakResult: ...


@dataclass(frozen=True)
class SpeakResult:
    """Synthesis availability determines success. The reason explains an unavailable result."""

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
# Require a digit or base64 punctuation so long ordinary words are still speakable.
_B64_RUN = re.compile(r"\b(?=[A-Za-z0-9+/]*[0-9+/])[A-Za-z0-9+/]{24,}={0,2}\b")
_UUID_RUN = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)


def speakable(text: str) -> bool:
    """Reject opaque token-like text before reading it aloud. A false negative costs one reply
    its voice; a false positive reads a token aloud in a shared channel."""

    return not (
        _URL_RUN.search(text)
        or _HANDLE_RUN.search(text)
        or _UUID_RUN.search(text)
        or _HEX_RUN.search(text)
        or _B64_RUN.search(text)
    )


@runtime_checkable
class VideoReadingStore(Protocol):
    """Cache question-free video readings by all inputs that affect interpretation.
    Cache failures must not interrupt the read."""

    async def get(self, *, key: VideoReadingKey) -> str | None: ...

    async def put(self, *, key: VideoReadingKey, reading: str) -> None: ...


@runtime_checkable
class MediaDescriptionStore(Protocol):
    """Resolve sticker identity before fetching bytes to avoid repeat RPCs. Deduplicate descriptions
    by content across packs and platforms. Cache failures never raise."""

    async def resolve(self, *, platform: str, token: str) -> MediaBlob | None: ...

    async def describe(self, *, sha256: str) -> str | None: ...

    async def remember(
        self, *, platform: str, token: str, blob: MediaBlob,
        description: str, model: str,
    ) -> None: ...


@dataclass(frozen=True)
class MediaDescription:
    """Distinguish an unavailable interpreter from a successful reading with no content."""

    available: bool
    text: str = ""
    reason: str = ""
    # Defaulted, so a describer that only produces a sentence (and every
    # existing construction site) stays valid and simply comprehends less.
    title: str = ""
    content: str = ""
    # Record coverage because a chunked read may only describe part of the clip.
    provenance: dict[str, object] | None = None
    # Capture the actual model at read time because a later adapter lookup can name a
    # different model.
    model: str = ""


@runtime_checkable
class MediaInterpreter(Protocol):
    """Interpret media bytes without raising. Preserve availability independently of
    the resulting text."""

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
    # Verify each document ID before delivery. Worker prose alone cannot establish publication.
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
    """Code binds the destination to the launching turn. Pass a distilled task and separate typed
    context to avoid forwarding a transcript or paraphrasing tool results."""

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
    """Return a job ID immediately. Report even launch failures through poll so
    backend errors cannot interrupt the initiating turn."""

    async def launch(self, *, request: LaunchRequest) -> str: ...

    async def poll(self, *, job_id: str) -> JobResult: ...

    async def cancel(self, *, job_id: str) -> None:
        """Stop a running job. A job already finished, or unknown, is a no-op."""
        ...


@runtime_checkable
class BrowserRunner(Protocol):
    """Run a complete delegated browser task within the unit's browser."""

    async def browse(self, *, scope: str, objective: str,
                     start_url: str | None = None,
                     task_id: UUID | None = None,
                     record: Callable[..., Awaitable[None]] | None = None,
                     ) -> BrowseOutcome: ...


@runtime_checkable
class SandboxRuntime(Protocol):
    """Persistent, less-trusted computer scoped to the owning unit. The scope is derived by
    Nora's code from the turn, never chosen by the model. Never raises. No method ends a tmux
    session or deletes a file: nothing on Nora's side destroys work."""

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
        """Read current files and tmux sessions afresh for this scope."""
        ...


@runtime_checkable
class ReverseGeocoder(Protocol):
    """Optional place lookup. Return None on failure so location collection
    continues without an address."""

    async def address_for(self, *, lat: float, lng: float) -> str | None: ...


@dataclass(frozen=True)
class PlaceArea:
    """Structured place areas with bilingual names joined as 中文 / English. Never a street,
    an address or a coordinate."""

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
    """Cache bilingual geocoding without raising. A failed write only costs a future
    lookup. Only a real location question writes a row; analytics only reads it and never
    calls the geocoder, so a place nobody asked about stays unlabeled."""

    async def get(self, *, lat_rounded: float, lng_rounded: float) -> str | None: ...
    async def put(
        self, *, lat_rounded: float, lng_rounded: float, address: str,
        area: PlaceArea | None = None,
    ) -> None: ...
    async def nearest_within(self, *, lat: float, lng: float, radius_m: float) -> str | None: ...
    async def area_within(
        self, *, lat: float, lng: float, radius_m: float
    ) -> PlaceArea | None: ...
    async def held(self) -> GeocodeCacheStore: ...


@runtime_checkable
class PageFetcher(Protocol):
    """Page extraction with explicit status. The page is requested by the backend or through the
    egress gateway, never directly from Nora's network."""

    async def fetch(self, *, url: str, max_chars: int | None = None) -> dict[str, Any]: ...


@runtime_checkable
class SearchProvider(Protocol):
    """Search and page extraction with explicit status so upstream failure cannot appear as an empty
    result. The provider fetches a URL from its own servers, never from Nora's network."""

    async def search(self, *, query: str) -> dict[str, Any]: ...

    async def fetch(self, *, url: str, max_chars: int | None = None) -> dict[str, Any]: ...


@dataclass(frozen=True)
class SteamPlayerState:
    """Live Steam summary retaining Steam's numeric presence state."""

    steam_id: str
    # Steam's raw integer, never a bool: "away" and "snooze" are answers.
    personastate: int
    profile_public: bool
    # On a private profile, None means cannot see, never not playing.
    game: str | None = None
    game_id: str | None = None


@runtime_checkable
class SteamPresenceProvider(Protocol):
    """Return None for an unavailable batch. Missing accounts in a successful read
    are a separate outcome. One round trip: GetPlayerSummaries takes up to 100 ids."""

    async def summaries(
        self, *, steam_ids: frozenset[str],
    ) -> dict[str, SteamPlayerState] | None: ...


@runtime_checkable
class SocialProvider(Protocol):
    """Scoped social reads with explicit status so a failed lookup cannot imply
    absence. Read-only by construction: the backend re-enforces its own allowlist outside
    the model's process, and `target` is identifier-screened at the tool layer first."""

    async def read(
        self, *, platform: str, what: str, target: str, limit: int,
    ) -> dict[str, Any]: ...


@runtime_checkable
class SocialSubjectIndex(Protocol):
    """Resolve a person's network account and read permission together. An unreadable index
    answers None or False, which can withhold access but never grant it."""

    async def igids_for(self, *, person_id: str) -> frozenset[str] | None: ...

    async def is_tier_zero(self, *, person_id: str) -> bool: ...

    async def person_for_igid(self, *, igid: str) -> str | None: ...

    async def members(self) -> frozenset[str] | None:
        """Return tier-zero people except those who opted out of social reads."""

    async def listed_in_unit(self, *, person_id: str, unit: str) -> bool: ...


@dataclass(frozen=True)
class UsernameLookup:
    """Resolve exactly one ASCII case-insensitive username. Keep its ID internal and
    distinguish no match from unavailable or malformed evidence."""

    status: Literal["found", "none", "unavailable"]
    igid: str = ""


@runtime_checkable
class InstagramAccountLookup(Protocol):
    """Exact username resolution via the Instagram bridge's accounts endpoint. Never
    raises; fails closed; found only for an account whose username is the one asked."""

    async def igid_for_username(self, *, username: str) -> UsernameLookup: ...


@runtime_checkable
class SocialSource(Protocol):
    """Probe a network cheaply before fetching social content for the stream."""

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
        """Whether the login's session is known to be able to read."""

    async def own_account(self) -> Account | None:
        """The login's own account, without a call to the network, while its session can read."""


@runtime_checkable
class LinkPreviewSource(Protocol):
    """Read OpenGraph metadata without raising. None leaves the original message
    deliverable. An implementation inherits an SSRF obligation: Nora's own network fetches
    this URL, unlike a search provider's fetch."""

    async def preview_for(self, *, url: str) -> LinkPreview | None: ...


@runtime_checkable
class ExternalFilesSource(Protocol):
    """Read-only file provider. Recognition runs during ingest and must be local and non-throwing.
    The source file is never changed; only bytes leave the adapter, never the credential."""

    name: str

    def recognise(self, *, url: str) -> ExternalFileRef | None: ...

    async def describe(self, *, ref: ExternalFileRef) -> ExternalFile: ...

    async def read(self, *, ref: ExternalFileRef, part: int) -> FilePart: ...

    async def fetch_bytes(
        self, *, ref: ExternalFileRef, accept: tuple[str, ...] = (),
    ) -> FileBytes: ...


@runtime_checkable
class EngagePolicy(Protocol):
    """Classifiers may need I/O even when text matching is synchronous."""

    async def should_engage(self, *, message: NormalizedMessage) -> EngageDecision: ...


@runtime_checkable
class ContextAssembler(Protocol):
    async def assemble(self, *, request: EngagementRequest) -> TagContext: ...


@dataclass(frozen=True)
class Proposal:
    """Validated write proposal with provenance from the producing adaptor."""

    payload: object
    # Digest of what was actually sent to the model, read per run, never cached.
    instruction_sha256: str
    model: str
    established_by: str
    # Only the adaptor can identify the candidate this proposal settles.
    candidate_id: str | None = None


@dataclass(frozen=True)
class ResolvedTrack:
    """Playback and queue metadata for a resolved track."""

    title: str
    # The host's short-lived CDN address, never persisted; empty for an unresolved listing.
    stream_url: str
    duration_seconds: int | None
    source: str
    source_id: str
    # Never empty: handed back to resolve(), it re-derives this exact track.
    locator: str
    # Who the source says made it, when it says.
    by: str | None = None


@runtime_checkable
class TrackSource(Protocol):
    """Resolve a query or URL to tracks. Return an empty sequence for no matches. Never raises. The
    implementation enforces its own source allowlist because the input is untrusted."""

    async def resolve(self, *, query_or_url: str) -> Sequence[ResolvedTrack]: ...

    async def related(self, *, locator: str) -> Sequence[ResolvedTrack]:
        """Fetch provider recommendations for autoplay only after the queue drains."""
        ...

    async def refresh_session(self) -> None:
        """Discard source session state so the next resolve negotiates a fresh
        session: CDN addresses are bound to the session that produced them, and a stale
        one is answered 403. Never raises."""
        ...


@dataclass(frozen=True)
class MusicToolOutcome:
    """Distinguish successful playback actions, no match and an unavailable music service."""

    status: Literal["ok", "nothing_found", "unavailable"]
    title: str | None = None
    url: str | None = None
    queued: bool = False
    note: str = ""
    # The songs that come next, first to last, as far as they are told.
    upcoming: tuple[str, ...] = ()
    # It may have been done, or may still be under way: never told as not done.
    uncertain: bool = False


@runtime_checkable
class MusicToolBridge(Protocol):
    """Control Discord music without introducing a Discord client dependency into
    the agent. Never raises; off Discord or outside a voice channel it answers
    unavailable or nothing_found, never a guessed channel."""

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
class MusicAsker:
    """The person who asks for a change to their group's music, and the chat they ask in. `unit`
    is None when the chat stands for none: a private one, or a room without one."""

    person_id: str
    platform: str
    conversation_id: str
    unit: str | None


@runtime_checkable
class GroupMusicBridge(Protocol):
    """Control the list a group shares on the Music page, in the name of one of its people."""

    async def play(self, *, asker: MusicAsker, query_or_url: str) -> MusicToolOutcome: ...

    async def skip(self, *, asker: MusicAsker) -> MusicToolOutcome: ...

    async def top(self, *, asker: MusicAsker, position: int) -> MusicToolOutcome: ...

    async def stop(self, *, asker: MusicAsker) -> MusicToolOutcome:
        """Pause: the list and the place in the song are kept."""
        ...

    async def resume(self, *, asker: MusicAsker) -> MusicToolOutcome: ...

    async def status(self, *, asker: MusicAsker) -> MusicToolOutcome: ...


@dataclass(frozen=True)
class MusicBridges:
    """The players the music tools control: `voice` in a Discord room, `group` in any other chat.
    None is one that is not there."""

    voice: MusicToolBridge | None = None
    group: GroupMusicBridge | None = None


@dataclass(frozen=True)
class VoiceChannelRef:
    """A live voice-channel membership, as the `activity_read` tool reports it.
    `channel_id` is the platform's own snowflake and `channel_name` is
    what the model actually says; either may be all the platform exposes."""

    channel_id: str
    channel_name: str | None = None


@runtime_checkable
class VoicePresenceSource(Protocol):
    """Read live Discord voice membership independently of playback controls. None is a failed
    read, never «nobody is in voice»; an absent key is that member's nothing_found."""

    async def in_voice(
        self, *, member_ids: frozenset[str],
    ) -> dict[str, VoiceChannelRef] | None: ...


@dataclass(frozen=True)
class DiscordPresenceState:
    """Discord's own status and rich presence for one member."""

    status: str
    game: str | None = None
    listening: str | None = None
    custom_status: str | None = None


@runtime_checkable
class DiscordPresenceSource(Protocol):
    """Read per-member Discord presence independently of voice channel membership. None is a
    failed read, never «everyone is offline»."""

    async def presence(
        self, *, member_ids: frozenset[str],
    ) -> dict[str, DiscordPresenceState] | None: ...


@runtime_checkable
class ImageGenerator(Protocol):
    """Map shared image requests to provider-specific generation options. Never raises.
    Reference images are custody handles only; an external URL is refused."""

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
    """Read the current conversation standing before revising it to preserve context."""

    async def read(
        self, *, platform: str, conversation_id: str
    ) -> Standing | None:
        """This conversation's current position, or `None` if it has none."""
        ...

    async def write(self, *, standing: Standing, source: str = "fold") -> None:
        """Upsert by platform and conversation in one operation because concurrent
        writers can both observe a missing row."""
        ...


@runtime_checkable
class DecisionLogStore(Protocol):
    """Append-only decisions shared by subsequent deciders."""

    async def append(self, *, row: DecisionRow) -> None:
        """Append at turn completion so the decision reflects the actual outcome.
        Duplicate IDs raise. A record, not a lock: it does not close a mid-turn race."""
        ...

    async def recent(
        self, *, conversation_id: str, since_ms: int, limit: int = ...,
    ) -> Sequence[DecisionRow]:
        """Return the newest matching decisions since the cutoff in chronological order. Ties on
        ts break on id, so both stores answer the same rows in the same order."""
        ...

    async def recent_for_unit(
        self, *, unit: str, since_ms: int,
        writers: Sequence[str] = ..., limit: int = ...,
    ) -> Sequence[DecisionRow]:
        """Apply the writer filter before limiting across the unit, so excluded rows cannot
        displace usable decisions. Empty selects all active writers.
        Preserve recent's order and tie-break."""
        ...
