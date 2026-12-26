"""Assemble tools from area adapters. Strands takes tool and parameter descriptions from callable
docstrings. Bind the conversation in the closure so the model never guesses it. Count failures where
they remain distinct from empty results. Share the registry budget map so declared costs and guard
limits agree."""

from __future__ import annotations

import importlib
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any

from nora.agent.catalog.groups import GRAPH_TOOLS
from nora.agent.catalog.surface import _apply_link_owners
from nora.agent.lineage import LineagePolicy
from nora.agent.links import LinkCarry
from nora.agent.ports import ToolSpec, adapt
from nora.agent.reaction import ReactionPicker
from nora.agent.relay import Relay
from nora.agent.room import Room
from nora.agent.runtime_tools import build as _runtime_build
from nora.agent.subagent_desk import SubagentDesk
from nora.agent.subagent_progress import SubagentProgress
from nora.agent.surface import ToolShelf
from nora.agent.tool_deps import ToolDeps
from nora.agent.toolkit.ports import (
    DocumentPublisher,
    RoomDirectory,
    SocialItemsSource,
)
from nora.agent.turn_recording import in_room
from nora.agent.video_desk import VideoDesk
from nora.domain.computer import ComputerToolSettings
from nora.domain.computer_events import ComputerEventStore
from nora.domain.computer_exports import ComputerExportStore
from nora.domain.computer_leases import ComputerLeases
from nora.domain.computer_sessions import (
    ComputerSessionStore,
)
from nora.domain.media_join import MediaJoin
from nora.domain.models import (
    TranscriptRow,
)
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
from nora.infra.vision.preprocess import (
    VIDEO_CHUNK_SECONDS,
    VIDEO_MAX_CHUNKS,
)
from nora.memory import GraphProfileReader, PassScope

_AREAS = (
    "nora.location",
    "nora.people",
    "nora.conversation",
    "nora.memory",
    "nora.media",
    "nora.documents",
    "nora.social",
    "nora.voice",
    "nora.computer",
    "nora.subagents",
)
_ORDER = [
    "clock_read",
    "math_run",
    "route_search",
    "place_read",
    "place_list",
    "location_read",
    "location_query",
    "routine_read",
    "activity_read",
    "activity_query",
    "transcript_search",
    "transcript_read",
    "room_list",
    "poll_list",
    "poll_read",
    "poll_create",
    "poll_vote",
    "observation_query",
    "social_read",
    "member_list",
    "member_search",
    "member_update",
    "recognition_cancel",
    "graph_search",
    "graph_read",
    "graph_commit",
    "media_fetch",
    "file_fetch",
    "image_create",
    "video_create",
    "media_search",
    "document_publish",
    "document_read",
    "document_list",
    "document_revise",
    "document_set_status",
    "web_search",
    "web_fetch",
    "social_fetch",
    "social_search",
    "social_engage",
    "social_relation",
    "social_publish",
    "music_play",
    "music_cancel",
    "music_update",
    "music_read",
    "graph_dispute",
    "computer_run",
    "computer_read",
    "computer_write",
    "computer_edit",
    "computer_export",
    "computer_import",
    "computer_session_list",
    "web_browse",
    "computer_capture",
    "computer_cancel",
    "version_list",
    "version_read",
    "message_send",
    "gif_search",
    "draft_create",
    "offer_create",
    "subagent_create",
    "subagent_list",
    "subagent_read",
    "subagent_cancel",
    "checkpoint_update",
    "tool_load",
]
_ORDER_SET = frozenset(_ORDER)


def build_tool_specs(
    *,
    store,
    conversation_id: str,
    conversation_type: str,
    persons,
    deliverer,
    metrics,
    room: Room,
    route_source=None,
    vision_source=None,
    blob_store=None,
    vision_cache=None,
    video_readings=None,
    describe_models: Mapping[str, str] | None = None,
    describe_providers: Mapping[str, str] | None = None,
    describe_max_bytes: Mapping[str, int] | None = None,
    # Share video window settings so deliberate reads agree with automatic descriptions.
    video_chunk_seconds: int = VIDEO_CHUNK_SECONDS,
    video_max_chunks: int = VIDEO_MAX_CHUNKS,
    # Share the media join with prefill so repeated transcript rows have consistent descriptions.
    media_join: MediaJoin | None = None,
    search_source=None,
    # `web_fetch`'s own backend when `[search] fetch_provider` splits it;
    # None means `search_source` serves both verbs.
    fetch_source=None,
    # `web_fetch`'s page index: a live row serves `offset`/`about` reads from
    # the sealed copy. None (offline, eval) means no persistence.
    fetched_pages=None,
    social_source=None,
    presence_source=None,
    presence_circles=(),
    location_trusted: bool = False,
    mobility=None, unit_places=None, map_reads=None,
    refresher=None,
    geocoder=None,
    question: str = "",
    context_window: int = 40,
    transcript: tuple[TranscriptRow, ...] | None = None,
    lookup_window: tuple[TranscriptRow, ...] | None = None,
    ai_peer: str = "nora",
    display_name: str = "",
    fire_turn: bool = False,
    # A relayed turn may answer here but cannot send onward to another room.
    relay_turn: bool = False,
    social_budget: LiveReadBudget | None = None,
    dream_adaptor: str = "",
    # Preserve the admitting grant in the queued segment's origin.
    grant: frozenset[str] | None = None,
    # An empty job ID marks tag, fire and Dreamer turns. A job ID gives the worker its own actor,
    # audit path and lease, so a tag turn holding the room's lease never blocks it.
    subagent_job: str = "",
    # The running worker's progress record: where `checkpoint_update`
    # writes. `None` for every occasion that is not a worker, where the tool is not offered.
    checkpoint_sink: SubagentProgress | None = None,
    clock: Callable[[], datetime] | None = None, historical: bool = False,
    links: LinkCarry | None = None,
    versions=None,
    releases=None,
    giphy_source: GifSource | None = None,
    reaction_picker: ReactionPicker | None = None,
    # Refuse a missing computer runtime or audit store so no call runs unaudited.
    computer: SandboxRuntime | None = None,
    computer_events: ComputerEventStore | None = None,
    computer_settings: ComputerToolSettings | None = None,
    # Continue the room's open session or start one. None disables session tracking.
    computer_sessions: ComputerSessionStore | None = None,
    computer_leases: ComputerLeases | None = None,
    # `computer_export`: its record of what left the computer. `None` answers the destinations that
    # need it `unavailable`.
    computer_exports: ComputerExportStore | None = None,
    # Browser runners are withheld by the registry when unwired.
    browser: BrowserRunner | None = None,
    # Serialize scoped writes through admission and keep browser tabs task-owned. None keeps
    # shared-VM calls synchronous.
    computer_admission: Any = None,
    browser_manager: Any = None,
    # Scoped mode binds tools to the same workspace as the queue and context.
    computer_scope_for: Callable[..., str] | None = None,
    # Called with the scope after a mutating segment lands, so the context
    # block's cache cannot serve the turn a stale workspace/browser view.
    computer_context_invalidate: Callable[[str], None] | None = None,
    # An empty portal origin makes link export unavailable.
    artifact_link_base: str = "",
    relay: Relay | None = None,
    unit_for: Callable[[str, str], str | None] | None = None,
    supplied_unit: str | None = None,
    music: MusicBridges | None = None,
    image_generator: ImageGenerator | None = None,
    image_refs_allowed: bool = False,
    media_store: MediaObjectStore | None = None,
    # `document_publish`/`document_read`. `None` answers
    # `unavailable`; the registry withholds both tools before that matters.
    documents: DocumentPublisher | None = None,
    shelf: ToolShelf | None = None,
    # Record returned rows so Dreamer can cite newly seen history. None leaves tag turns unchanged
    # and records no IDs.
    on_rows: Callable[[Sequence[TranscriptRow]], None] | None = None,
    # Without a presence reader, room tools cannot establish membership.
    rooms: RoomDirectory | None = None,
    # (offline, eval, every test that does not care) answers `unavailable`.
    # Typed platform observations for poll and observation reads.
    # `None` answers `unavailable`, never «no such objects».
    observations: Any = None,
    lineage: LineagePolicy | None = None,
    profile_reader: GraphProfileReader | None = None,
    # `social_read` and mutative social action tools; `None` withholds them in the registry.
    social_items: SocialItemsSource | None = None, social_actions: Any = None,
    # The sub-agent desk: `subagent_create`/`list`/`read`/`cancel`. `None`
    # (`[subagent] enabled = false`, offline, eval) answers `unavailable`; the registry
    # withholds the four before that matters, and the scope admits them to a tag turn only.
    subagent: SubagentDesk | None = None,
    # `video_create`'s desk and the reference kinds the `[video_gen]
    # gates allow (`allow_reference_images` / `_video` / `_audio`: `image`, `video`, `audio`).
    # `None` answers `unavailable`; the registry withholds the tool before that matters.
    video: VideoDesk | None = None,
    video_ref_kinds: frozenset[str] = frozenset(),
    # Without the shared read-only source, external file access is unavailable.
    external_files: ExternalFilesSource | None = None,
    # `[google] account`: Nora's own Google
    # mailbox, named in `file_fetch`/`computer_import`'s NOT_SHARED note so the
    # owner knows who to share with. "" → the note says "Nora's Google account".
    google_account: str = "",
    # The retrieval service. `None` (the shipped
    # default, offline, eval) leaves it unwired.
    graph_retrieval: Any = None,
    pass_scope: PassScope | None = None,
    intention_admission: Any = None,
    # `graph_dispute`'s verbs and `recognition_cancel`'s off; `None` withholds that tool.
    memory_intake: Any = None, recognition_off: Any = None, cards: Any = None,
    all_memory_surfaces: bool = False,
    # Management requires both the shared invocation and verified trigger message.
    room_management=None,
    message=None,
    content_checks: bool = True,
    # The enabled plugins' tools: `(plugin, sources)`, each building its declared specs.
    plugins: Sequence[tuple[Any, Any]] = (),
) -> tuple[ToolSpec, ...]:
    """Build native specs closed over one turn's collaborators.

    transcript and lookup_window are the shown and quote-read windows; transcript_search
    instead reads recorded history through the scoped graph reader."""
    deps = ToolDeps(
        store=store,
        conversation_id=conversation_id,
        conversation_type=conversation_type,
        persons=persons,
        deliverer=deliverer,
        metrics=metrics,
        room=room,
        route_source=route_source,
        vision_source=vision_source,
        blob_store=blob_store,
        vision_cache=vision_cache,
        video_readings=video_readings,
        describe_models=describe_models,
        describe_providers=describe_providers,
        describe_max_bytes=describe_max_bytes,
        video_chunk_seconds=video_chunk_seconds,
        video_max_chunks=video_max_chunks,
        media_join=media_join,
        search_source=search_source,
        fetch_source=fetch_source,
        fetched_pages=fetched_pages,
        social_source=social_source,
        presence_source=presence_source,
        presence_circles=presence_circles,
        location_trusted=location_trusted,
        mobility=mobility, unit_places=unit_places, map_reads=map_reads,
        refresher=refresher,
        geocoder=geocoder,
        question=question,
        context_window=context_window,
        transcript=transcript,
        lookup_window=lookup_window,
        ai_peer=ai_peer,
        display_name=display_name,
        fire_turn=fire_turn,
        relay_turn=relay_turn,
        dream_adaptor=dream_adaptor, social_budget=social_budget,
        grant=grant,
        subagent_job=subagent_job,
        checkpoint_sink=checkpoint_sink,
        clock=clock, historical=historical,
        links=links,
        versions=versions,
        releases=releases,
        giphy_source=giphy_source,
        reaction_picker=reaction_picker,
        computer=computer,
        computer_events=computer_events,
        computer_settings=computer_settings,
        computer_sessions=computer_sessions,
        computer_leases=computer_leases,
        computer_exports=computer_exports,
        browser=browser,
        computer_admission=computer_admission,
        browser_manager=browser_manager,
        computer_scope_for=computer_scope_for,
        computer_context_invalidate=computer_context_invalidate,
        artifact_link_base=artifact_link_base,
        relay=relay,
        unit_for=unit_for,
        supplied_unit=supplied_unit,
        music=music,
        image_generator=image_generator,
        image_refs_allowed=image_refs_allowed,
        media_store=media_store,
        documents=documents,
        shelf=shelf,
        on_rows=on_rows,
        rooms=rooms,
        observations=observations,
        lineage=lineage,
        profile_reader=profile_reader,
        social_items=social_items, social_actions=social_actions,
        subagent=subagent,
        video=video,
        video_ref_kinds=video_ref_kinds,
        external_files=external_files,
        google_account=google_account,
        graph_retrieval=graph_retrieval,
        pass_scope=pass_scope, intention_admission=intention_admission,
        memory_intake=memory_intake, recognition_off=recognition_off, cards=cards,
        all_memory_surfaces=all_memory_surfaces,
        room_management=room_management,
        message=message,
        content_checks=content_checks,
    )
    built = {}
    for spec in _runtime_build(deps):
        built[spec.name] = spec
    for area in _AREAS:
        _wire = importlib.import_module(area).wire
        for spec in _wire.tool_specs(deps):
            built[spec.name] = spec
    order = _with_plugins(built, plugins, deps)
    if set(built) != set(order):
        raise RuntimeError(
            f"tool surface drifted: missing {sorted(set(order) - set(built))} "
            f"extra {sorted(set(built) - set(order))}"
        )
    specs = tuple(built[n] for n in order)
    return _apply_link_owners(
        tuple(
            (
                in_room(
                    spec, platform=deps.room.platform, conversation_id=deps.bound_conversation_id
                )
                if deps.room is not None
                else spec
            )
            for spec in specs
            if _on_surface(spec.name, deps)
        ),
        metrics=deps.metrics,
        unwired=deps.unwired_owners,
    )


def _with_plugins(built: dict, plugins: Sequence[tuple[Any, Any]], deps: ToolDeps) -> list[str]:
    """Add each plugin's specs to `built`; its tools join the order before the loader, last."""
    # A spec the plugin did not declare, or a name already built, would replace core's tool or
    # another plugin's.
    from nora.agent.plugins import PluginError

    order = list(_ORDER)
    for plugin, sources in plugins:
        for spec in plugin.tool_specs(deps, sources):
            if spec.name not in plugin.tools or spec.name in built:
                raise PluginError(f"plugin {plugin.name!r} built tool {spec.name!r}, which it "
                                  "does not declare or which is already on the surface")
            built[spec.name] = spec
        order[-1:-1] = list(plugin.tools)
    return order


def _on_surface(name: str, deps: ToolDeps) -> bool:
    if name == "graph_commit":
        return deps.all_memory_surfaces or deps.intention_admission is not None
    return (deps.all_memory_surfaces or deps.graph_retrieval is not None
            or name not in GRAPH_TOOLS)


def build_tools(
    *,
    store,
    conversation_id: str,
    conversation_type: str,
    persons,
    deliverer,
    metrics,
    room: Room,
    route_source=None,
    vision_source=None,
    blob_store=None,
    vision_cache=None,
    video_readings=None,
    describe_models: Mapping[str, str] | None = None,
    describe_providers: Mapping[str, str] | None = None,
    describe_max_bytes: Mapping[str, int] | None = None,
    # Keep deliberate video reads aligned with automatic chunk settings.
    video_chunk_seconds: int = VIDEO_CHUNK_SECONDS,
    video_max_chunks: int = VIDEO_MAX_CHUNKS,
    # Share the media join so transcript reads agree with prefill.
    media_join: MediaJoin | None = None,
    search_source=None,
    fetch_source=None,
    fetched_pages=None,
    social_source=None,
    presence_source=None,
    presence_circles=(),
    location_trusted: bool = False,
    mobility=None, unit_places=None, map_reads=None,
    refresher=None,
    geocoder=None,
    giphy_source: GifSource | None = None,
    reaction_picker: ReactionPicker | None = None,
    question: str = "",
    context_window: int = 40,
    transcript: tuple[TranscriptRow, ...] | None = None,
    lookup_window: tuple[TranscriptRow, ...] | None = None,
    ai_peer: str = "nora",
    display_name: str = "",
    links: LinkCarry | None = None,
    unit_for: Callable[[str, str], str | None] | None = None,
    supplied_unit: str | None = None,
    # Forwarded, not defaulted away: a wrapper that dropped it would build
    # the tools for a Dreamer caller as if for a tag turn.
    social_budget: LiveReadBudget | None = None,
    dream_adaptor: str = "",
    image_generator: ImageGenerator | None = None,
    image_refs_allowed: bool = False,
    media_store: MediaObjectStore | None = None,
    documents: DocumentPublisher | None = None,
    rooms: RoomDirectory | None = None,
    clock: Callable[[], datetime] | None = None,
    historical: bool = False,
    on_rows: Callable[[Sequence[TranscriptRow]], None] | None = None,
    lineage: LineagePolicy | None = None,
    profile_reader: GraphProfileReader | None = None,
    # Source state for `poll_list`, `poll_read` and `observation_query`, plus
    # the source events a transcript read carries.
    observations: Any = None,
    # `social_read` and mutative social action tools; `None` withholds them in the registry.
    social_items: SocialItemsSource | None = None, social_actions: Any = None,
    subagent: SubagentDesk | None = None,
    video: VideoDesk | None = None,
    video_ref_kinds: frozenset[str] = frozenset(),
    graph_retrieval: Any = None,
    pass_scope: PassScope | None = None,
    intention_admission: Any = None,
    memory_intake: Any = None,
    recognition_off: Any = None,
    relay: Relay | None = None,
    relay_turn: bool = False,
    room_management=None,
    message=None,
    content_checks: bool = True,
    plugins: Sequence[tuple[Any, Any]] = (),
) -> list:
    """Adapt native specs to Strands, deriving missing descriptions/schemas from callables."""
    specs = build_tool_specs(
        store=store, conversation_id=conversation_id, conversation_type=conversation_type,
        persons=persons, deliverer=deliverer, metrics=metrics, room=room,
        route_source=route_source, vision_source=vision_source,
        blob_store=blob_store, vision_cache=vision_cache, video_readings=video_readings,
        describe_models=describe_models, describe_providers=describe_providers,
        search_source=search_source, fetch_source=fetch_source,
        fetched_pages=fetched_pages, social_source=social_source,
        presence_source=presence_source,
        presence_circles=presence_circles, location_trusted=location_trusted, mobility=mobility,
        unit_places=unit_places, map_reads=map_reads, refresher=refresher, geocoder=geocoder,
        question=question, context_window=context_window,
        transcript=transcript, lookup_window=lookup_window, ai_peer=ai_peer,
        display_name=display_name, links=links, giphy_source=giphy_source,
        reaction_picker=reaction_picker,
        unit_for=unit_for, supplied_unit=supplied_unit, dream_adaptor=dream_adaptor,
        social_budget=social_budget,
        image_generator=image_generator, image_refs_allowed=image_refs_allowed,
        media_store=media_store, documents=documents,
        on_rows=on_rows,
        describe_max_bytes=describe_max_bytes, video_chunk_seconds=video_chunk_seconds,
        video_max_chunks=video_max_chunks, media_join=media_join, rooms=rooms, clock=clock,
        historical=historical, lineage=lineage,
        profile_reader=profile_reader, observations=observations, social_items=social_items,
        social_actions=social_actions, subagent=subagent, video=video,
        video_ref_kinds=video_ref_kinds, graph_retrieval=graph_retrieval, pass_scope=pass_scope,
        intention_admission=intention_admission, memory_intake=memory_intake,
        recognition_off=recognition_off, relay=relay, relay_turn=relay_turn,
        room_management=room_management, message=message,
        content_checks=content_checks, plugins=plugins,
    )
    return [adapt(spec) for spec in specs]
