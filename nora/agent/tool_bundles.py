"""Grouped per-area dependency dataclasses shared by tool specs and the registry."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from nora.agent.lineage import LineagePolicy
from nora.agent.links import LinkCarry
from nora.agent.reaction import ReactionPicker
from nora.agent.relay import Relay
from nora.agent.room import Room
from nora.agent.subagent_desk import SubagentDesk
from nora.agent.subagent_progress import SubagentProgress
from nora.agent.surface import ToolShelf
from nora.agent.toolkit.ports import (
    DocumentPublisher,
    RoomDirectory,
    SocialItemsSource,
)
from nora.agent.video_desk import VideoDesk
from nora.domain.computer import ComputerToolSettings
from nora.domain.computer_events import ComputerEventStore
from nora.domain.computer_exports import ComputerExportStore
from nora.domain.computer_leases import ComputerLeases
from nora.domain.computer_sessions import ComputerSessionStore
from nora.domain.media_join import MediaJoin
from nora.domain.models import TranscriptRow
from nora.domain.ports import (
    BrowserRunner,
    ExternalFilesSource,
    GifSource,
    ImageGenerator,
    MediaObjectStore,
    MusicBridges,
    SandboxRuntime,
)
from nora.infra.social.policy import LiveReadBudget
from nora.infra.vision.preprocess import VIDEO_CHUNK_SECONDS, VIDEO_MAX_CHUNKS
from nora.memory import GraphProfileReader, PassScope


@dataclass(frozen=True)
class TurnDeps:
    """Per-turn room, conversation, transcript and actor inputs."""

    store: Any
    conversation_id: str
    conversation_type: str
    persons: Any
    deliverer: Any
    metrics: Any
    room: Room
    question: str = ""
    context_window: int = 40
    transcript: tuple[TranscriptRow, ...] | None = None
    lookup_window: tuple[TranscriptRow, ...] | None = None
    fire_turn: bool = False
    # A relayed turn may answer here but cannot send onward to another room.
    relay_turn: bool = False
    location_trusted: bool = False
    social_budget: LiveReadBudget | None = None
    dream_adaptor: str = ""
    # Preserve the admitting grant in the queued segment's origin.
    grant: frozenset[str] | None = None
    # Empty marks tag, fire and Dreamer turns; a job id gives a worker its own actor and lease.
    subagent_job: str = ""
    # Worker progress record where `checkpoint_update` writes; None outside worker turns.
    checkpoint_sink: SubagentProgress | None = None
    links: LinkCarry | None = None
    supplied_unit: str | None = None
    shelf: ToolShelf | None = None
    # Record returned rows so Dreamer can cite newly seen history; None leaves tag turns unchanged.
    on_rows: Callable[[Sequence[TranscriptRow]], None] | None = None
    # Verified trigger message required alongside room_management.
    message: Any = None
    pass_scope: PassScope | None = None


@dataclass(frozen=True)
class MediaDeps:
    """Media reading, description geometry, custody, generation and shared files."""

    vision_source: Any = None
    blob_store: Any = None
    vision_cache: Any = None
    video_readings: Any = None
    describe_models: Mapping[str, str] | None = None
    describe_providers: Mapping[str, str] | None = None
    describe_max_bytes: Mapping[str, int] | None = None
    # Share video window settings so deliberate reads agree with automatic descriptions.
    video_chunk_seconds: int = VIDEO_CHUNK_SECONDS
    video_max_chunks: int = VIDEO_MAX_CHUNKS
    # Share the media join with prefill so repeated transcript rows carry consistent descriptions.
    media_join: MediaJoin | None = None
    image_generator: ImageGenerator | None = None
    image_refs_allowed: bool = False
    media_store: MediaObjectStore | None = None
    video: VideoDesk | None = None
    video_ref_kinds: frozenset[str] = frozenset()
    external_files: ExternalFilesSource | None = None
    # `[google] account`: Nora's Google mailbox, named in the NOT_SHARED note. "" uses generic text.
    google_account: str = ""


@dataclass(frozen=True)
class ComputerDeps:
    """Sandbox runtime, scoped queues, browser runner, sessions, leases and exports."""

    # Refuse a missing computer runtime or audit store so no call runs unaudited.
    computer: SandboxRuntime | None = None
    computer_events: ComputerEventStore | None = None
    computer_settings: ComputerToolSettings | None = None
    # Continue the room's open session or start one; None disables session tracking.
    computer_sessions: ComputerSessionStore | None = None
    computer_leases: ComputerLeases | None = None
    computer_exports: ComputerExportStore | None = None
    # Browser runners are withheld by the registry when unwired.
    browser: BrowserRunner | None = None
    # Serialize scoped writes through admission and keep tabs task-owned; None stays synchronous.
    computer_admission: Any = None
    browser_manager: Any = None
    # Scoped mode binds tools to the same workspace as the queue and context.
    computer_scope_for: Callable[..., str] | None = None
    # Called with scope after a mutating segment so the context cache cannot serve stale state.
    computer_context_invalidate: Callable[[str], None] | None = None
    # An empty portal origin makes link export unavailable.
    artifact_link_base: str = ""


@dataclass(frozen=True)
class LocationDeps:
    """Routes, presence fixes, mobility, saved places, map reads and geocoder."""

    route_source: Any = None
    presence_source: Any = None
    presence_circles: Any = ()
    mobility: Any = None
    unit_places: Any = None
    # `nora.location`'s `MapReads`; None leaves positions unavailable in a person's own web chat.
    map_reads: Any = None
    refresher: Any = None
    geocoder: Any = None


@dataclass(frozen=True)
class MemoryDeps:
    """Cognitive graph retrieval, admission, dispute, lineage, profiles and recognition."""

    lineage: LineagePolicy | None = None
    profile_reader: GraphProfileReader | None = None
    graph_retrieval: Any = None
    engagement_graph_retrieval: Any = None
    intention_admission: Any = None
    # The graph's dispute and forget verbs (`SqlMemoryIntake`).
    memory_intake: Any = None
    # Turns one person's face recognition off, by their canonical id.
    recognition_off: Any = None
    all_memory_surfaces: bool = False


@dataclass(frozen=True)
class SocialWebDeps:
    """Web search/fetch, fetched-page index, social providers, items and actions."""

    search_source: Any = None
    # `web_fetch`'s own backend when split; None means `search_source` serves both verbs.
    fetch_source: Any = None
    # `web_fetch`'s page index for offset/about reads; None leaves reads unpersisted.
    fetched_pages: Any = None
    social_source: Any = None
    social_items: SocialItemsSource | None = None
    social_actions: Any = None


@dataclass(frozen=True)
class ConversationDeps:
    """Room directory, observations, relay, documents, cards, music, reactions and commands."""

    relay: Relay | None = None
    # Without a presence reader, room tools cannot establish membership.
    rooms: RoomDirectory | None = None
    # Typed platform observations; None answers `unavailable`, never empty.
    observations: Any = None
    giphy_source: GifSource | None = None
    reaction_picker: ReactionPicker | None = None
    music: MusicBridges | None = None
    documents: DocumentPublisher | None = None
    # Grounds a card for the portal room (`DocumentService`); None while `[cards]` is off.
    cards: Any = None
    # Shared management invocation paired with the verified per-turn message.
    room_management: Any = None


@dataclass(frozen=True)
class RuntimeDeps:
    """Deployment identity, clock, unit mapping, subagents, versions and safety flags."""

    display_name: str = ""
    ai_peer: str = "nora"
    unit_for: Callable[[str, str], str | None] | None = None
    clock: Callable[[], datetime] | None = None
    # Reads answer as of `clock`, a past instant: a replayed pass, never a live one.
    historical: bool = False
    subagent: SubagentDesk | None = None
    versions: Any = None
    releases: Any = None
    content_checks: bool = True


@dataclass(frozen=True)
class ToolCollaborators:
    """Process-lifetime per-area tool collaborators grouped by owning area."""

    media: MediaDeps = field(default_factory=MediaDeps)
    computer: ComputerDeps = field(default_factory=ComputerDeps)
    location: LocationDeps = field(default_factory=LocationDeps)
    memory: MemoryDeps = field(default_factory=MemoryDeps)
    social_web: SocialWebDeps = field(default_factory=SocialWebDeps)
    conversation: ConversationDeps = field(default_factory=ConversationDeps)
    runtime: RuntimeDeps = field(default_factory=RuntimeDeps)
