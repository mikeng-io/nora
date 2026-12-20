"""Build native tools and their guard budgets from the same catalog."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Callable, Container, Iterable, Mapping, Sequence
from datetime import datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from strands.tools.decorator import FunctionToolMetadata
from strands.types._events import ToolResultEvent
from strands.types.tools import AgentTool

from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.catalog.groups import (
    COMPUTER_TOOLS,
    DOCUMENT_TOOLS,
    GRAPH_PASS_TOOLS,
    HOT_TOOLS,
    LOADER_TOOL,
    NATIVE_TOOL_BUDGETS,
    SOCIAL_ACTION_TOOLS,
    SUBAGENT_TOOLS,
    VIDEO_TOOLS,
    hot_tools,
)
from nora.agent.toolkit.clock import utc_now
from nora.agent.toolkit.ports import (
    DocumentPublisher,
    RoomDirectory,
    SocialItemsSource,
)
from nora.agent.tools import build_tool_specs
from nora.memory import GraphProfileReader

from ..domain.computer import ComputerToolSettings
from ..domain.computer_events import ComputerEventStore
from ..domain.computer_exports import ComputerExportStore
from ..domain.computer_leases import ComputerLeases
from ..domain.computer_sessions import ComputerSessionStore
from ..domain.media_join import MediaJoin
from ..domain.models import TranscriptRow
from ..domain.ports import (
    BlobStore,
    BrowserRunner,
    ExternalFilesSource,
    GifSource,
    ImageGenerator,
    MediaDescriptionStore,
    MediaObjectStore,
    MusicToolBridge,
    ParkingProvider,
    SandboxRuntime,
    SearchProvider,
    SocialProvider,
    StreetParkingProvider,
    VideoReadingStore,
    WeatherProvider,
)
from ..infra.releases import GithubReleases
from ..infra.routes import RouteClient
from ..infra.version import VersionManifest
from ..infra.vision import VisionCache, VisionClient
from ..infra.vision.preprocess import VIDEO_CHUNK_SECONDS, VIDEO_MAX_CHUNKS
from .lineage import LineagePolicy
from .links import LinkCarry
from .mcp import McpToolGroup, stream_mounted
from .ports import ToolSpec, adapt
from .reaction import ReactionPicker
from .relay import Relay
from .room import Room
from .shelf_hook import ShelfLoader
from .subagent_desk import SubagentDesk
from .surface import (
    ToolScope,
    ToolShelf,
    ToolSurface,
    proactive_room_tools,
    withheld_social_actions,
)
from .video_desk import VideoDesk
from .whereis import Circle, PresenceReader

if TYPE_CHECKING:
    from ..infra.transit import TransitClient

log = logging.getLogger("nora.agent.registry")

# Exclude Strands-injected names from model argument checks. tool_context is fixed because the
# adapter always passes context=True for that parameter.
_SPECIAL_TOOL_PARAMS: frozenset[str] = frozenset({"self", "cls", "agent", "tool_context"})


def _opening(description: str) -> str:
    """Unwrap the first paragraph because it declares what the tool does and when to use it."""
    unwrapped = " ".join(description.strip().split("\n\n")[0].split())
    return unwrapped.rstrip(".")


class _AggregateBudget:
    """One MCP server's ceiling for one surface: every tool of the server draws on it."""

    def __init__(self, budget: int) -> None:
        self._budget = budget
        self._admitted = 0

    def admit(self) -> bool:
        if self._admitted >= self._budget:
            return False
        self._admitted += 1
        return True


class _AggregateBudgetedTool(AgentTool):
    """A mounted tool whose invocation also draws on its server's shared budget."""

    def __init__(
        self, tool: Any, aggregate: _AggregateBudget, *, mount: str, envelope: Any,
    ) -> None:
        super().__init__()
        self._tool = tool
        self._aggregate = aggregate
        self._mount, self._envelope = mount, envelope

    @property
    def tool_name(self) -> str:
        return str(self._tool.tool_name)

    @property
    def tool_spec(self) -> Any:
        return self._tool.tool_spec

    @property
    def tool_type(self) -> str:
        return str(self._tool.tool_type)

    async def stream(self, tool_use: Any, invocation_state: Any, **kwargs: Any) -> Any:
        if not self._aggregate.admit():
            yield ToolResultEvent({
                "toolUseId": tool_use["toolUseId"], "status": "error",
                "content": [{"text": "This server's budget for this turn is spent; "
                                     "answer from what you already have."}],
            })
            return
        async for event in stream_mounted(
            self._tool, tool_use, invocation_state, mount=self._mount,
            envelope=self._envelope, **kwargs,
        ):
            yield event


def aggregate_budgeted_tools(group: McpToolGroup, envelope: Any = None) -> list[Any]:
    """`group`'s tools, each gated on the one aggregate budget its server shares."""
    aggregate = _AggregateBudget(group.budget)
    return [
        _AggregateBudgetedTool(tool, aggregate, mount=group.name, envelope=envelope)
        for tool in group.tools
    ]


class ToolRegistry:
    """Keep tools and budgets together. Share process-wide clients so each tag can reuse expensive
    daily transit catalogs."""
    _historical = False

    def __init__(
        self, *,
        display_name: str = "",
        transit: TransitClient | None = None,
        parking: ParkingProvider | None = None,
        street_parking: StreetParkingProvider | None = None,
        route: RouteClient | None = None,
        vision: VisionClient | None = None,
        describe_models: Mapping[str, str] | None = None,
        describe_providers: Mapping[str, str] | None = None,
        describe_max_bytes: Mapping[str, int] | None = None,
        video_chunk_seconds: int = VIDEO_CHUNK_SECONDS,
        video_max_chunks: int = VIDEO_MAX_CHUNKS,
        media_join: MediaJoin | None = None,
        blobs: BlobStore | None = None,
        descriptions: MediaDescriptionStore | None = None,
        video_readings: VideoReadingStore | None = None,
        search: SearchProvider | None = None,
        # `web_fetch`'s OWN backend ([search] fetch_provider): None means the
        # `search` provider serves both verbs, the pre-split shape.
        fetch: SearchProvider | None = None,
        # `web_fetch`'s page index (fetched_pages): None leaves every call
        # serving straight from the provider's text with no persistence.
        fetched_pages: Any = None,
        social: SocialProvider | None = None,
        linkedin: SocialProvider | None = None,
        weather: WeatherProvider | None = None,
        presence: PresenceReader | None = None,
        circles: Sequence[Circle] = (),
        # Without a room sender, offline compositions must report unavailability.
        relay: Relay | None = None,
        # Without a directory, room enumeration and named reads cannot establish presence.
        rooms: RoomDirectory | None = None,
        refresher: Any = None,
        geocoder: Any = None,
        # Share the mobility store so derived presence uses the same lifecycle as other reads.
        mobility: Any = None,
        ai_peer: str = "nora",
        unit_for: Callable[[str, str], str | None] | None = None,
        # Disabled computer tools remain discoverable and return unavailable.
        computer: SandboxRuntime | None = None,
        computer_events: ComputerEventStore | None = None,
        computer_settings: ComputerToolSettings | None = None,
        # Sessions and leases: the session store and the process's ONE `ComputerLeases`, shared by
        # every turn this registry builds tools for, which is what makes an in-process lock a lock.
        computer_sessions: ComputerSessionStore | None = None,
        computer_leases: ComputerLeases | None = None,
        # `computer_export`'s record of what left the computer (always built
        # by the composition root).
        computer_exports: ComputerExportStore | None = None,
        # `web_browse`: None while `[computer.browse]` is off.
        browser: BrowserRunner | None = None,
        # Scoped writes queue through the scope's FIFO. None keeps writes synchronous.
        computer_admission: Any = None,
        browser_manager: Any = None,
        # Resolve DMs by person and anchor unit. Without a resolver, fail closed rather than
        # assigning a group VM.
        computer_scope_for: Callable[..., str] | None = None,
        # The context block's cache invalidation: a mutating segment calls
        # it with the scope so the next turn re-reads the machine.
        computer_context_invalidate: Callable[[str], None] | None = None,
        # An empty portal origin makes link export unavailable.
        artifact_link_base: str = "",
        clock: Callable[[], datetime] = utc_now,
        mcp_tools: Mapping[str, McpToolGroup] | None = None, mcp_act_envelope: Any = None,
        versions: VersionManifest | None = None,
        releases: GithubReleases | None = None,
        giphy: GifSource | None = None,
        reaction: ReactionPicker | None = None,
        music: MusicToolBridge | None = None,
        image_generator: ImageGenerator | None = None,
        image_refs_allowed: bool = False,
        media_store: MediaObjectStore | None = None,
        # `document_publish`/`document_read`: the document service seen through
        # `DocumentPublisher`. `None` withholds both tools.
        documents: DocumentPublisher | None = None,
        budget_overrides: Mapping[str, int] | None = None,
        lineage: LineagePolicy | None = None,
        # Scoped graph profiles for room_list.
        profile_reader: GraphProfileReader | None = None,
        # `social_read`'s read of the social stream's Record: `None` withholds it.
        social_items: SocialItemsSource | None = None, social_actions: Any = None,
        # `[subagent] enabled` (ships off): the desk the four `subagent_*` tools
        # call. Without it the registry withholds them from every turn.
        subagent: SubagentDesk | None = None,
        # `[video_gen]` wired (ships off): the desk `video_create` calls, and the reference
        # kinds its gates allow (`image`, `video`, `audio`). Without the desk the registry
        # withholds the tool from every turn.
        video: VideoDesk | None = None, video_ref_kinds: frozenset[str] = frozenset(),
        # `[external_files]` (ships off): the one read-only source a shared file
        # link is opened through; `None` answers the open `unavailable`. Its
        # `google_account` names who the NOT_SHARED note says to share with.
        external_files: ExternalFilesSource | None = None, google_account: str = "",
        graph_retrieval: Any = None,
        engagement_graph_retrieval: Any = None,
        intention_admission: Any = None,
        # The graph's dispute and forget verbs `graph_dispute` writes through;
        # without them the registry withholds the tool from every turn.
        memory_intake: Any = None,
        # Typed observation reads; None withholds them, not the message Record read.
        observations: Any = None,
        # Shared management invocation; specs supplies the verified per-turn message.
        room_management: Any = None,
        content_checks: bool = True,
    ) -> None:
        self._display_name = display_name
        self._content_checks = content_checks
        self._observations = observations
        self._room_management = room_management
        self._budget_overrides = dict(budget_overrides or {})
        self._external_files, self._google_account = external_files, google_account
        self._graph_retrieval = graph_retrieval
        self._engagement_graph_retrieval = engagement_graph_retrieval
        self._intention_admission = intention_admission
        self._memory_intake = memory_intake
        self._documents = documents
        self._lineage = lineage
        self._profile_reader = profile_reader
        self._social_items, self._social_actions = social_items, social_actions
        # Tools with missing dependencies are omitted from every surface.
        self._withheld: frozenset[str] = (
            (frozenset() if social_items is not None else frozenset({"social_read"}))
            | (frozenset() if social_actions is not None else SOCIAL_ACTION_TOOLS)
            | (frozenset() if observations is not None
               else frozenset({"poll_list", "poll_read", "observation_query"}))
            | (frozenset() if computer is not None else COMPUTER_TOOLS)
            | (frozenset() if browser is not None and computer_admission is not None
               and browser_manager is not None else frozenset({"web_browse"}))
            | (frozenset() if browser_manager is not None else frozenset({"computer_capture"}))
            | (frozenset() if computer_admission is not None else frozenset({"computer_cancel"}))
            | (frozenset() if documents is not None else DOCUMENT_TOOLS)
            | (frozenset() if subagent is not None else SUBAGENT_TOOLS)
            | (frozenset() if video is not None else VIDEO_TOOLS)
            | ({"graph_dispute"} if memory_intake is None else set())
            | ({"graph_search", "graph_read"} if graph_retrieval is None else set())
            | GRAPH_PASS_TOOLS
        )
        self._subagent = subagent
        self._video = video
        self._video_ref_kinds = video_ref_kinds
        self._transit = transit
        self._parking = parking
        self._street_parking = street_parking
        # Leave route search discoverable without a key so it reports unavailability.
        self._route = route
        # Media reads require both vision and blob storage. Either missing makes media_fetch
        # unavailable.
        self._vision = vision
        # Pass resolved model values to keep configuration types outside the agent layer. A modality
        # is present only when enabled and naming a model, so absence means no describer.
        self._describe_models = dict(describe_models or {})
        self._describe_providers = dict(describe_providers or {})
        # Per-modality byte ceilings for the describer, present only when the
        # modality names one (0/None = inherit the VisionClient's shared
        # ceiling). Same VALUE-not-object split as the two maps above.
        self._describe_max_bytes = dict(describe_max_bytes or {})
        # Share video chunk settings with ingest so deliberate and automatic reads cover the same
        # portion of a clip.
        self._video_chunk_seconds = video_chunk_seconds
        self._video_max_chunks = video_max_chunks
        # The SHARED media join: `transcript_read` is a transcript builder
        # inside a tool, and it must render a photo the same way the prefill
        # does or one prompt carries two answers about it.
        self._media_join = media_join
        self._blobs = blobs
        # Share descriptions by content hash across turns. None keeps the cache memory-only.
        self._vision_cache = VisionCache(store=descriptions)
        # `media_fetch`'s VIDEO reading cache; None leaves every video read uncached.
        self._video_readings = video_readings
        # Require an injected search backend so disabled deployments never make implicit requests.
        # No SSRF gate: Tavily fetches from its own servers, never Nora's.
        self._search = search
        # Without a separate fetch backend, search serves both operations.
        self._fetch = fetch
        self._fetched_pages = fetched_pages
        # An unwired social bridge makes the tool unavailable without going online.
        self._social = social
        # Gate LinkedIn separately because the router also serves X. None leaves both LinkedIn tools
        # unconfigured.
        self._linkedin = linkedin
        # Require explicit weather wiring so disabled deployments cannot issue requests.
        self._weather = weather
        # Leave missing readers unavailable because there is no default source of presence fixes.
        self._presence = presence
        self._circles = circles
        self._relay = relay
        self._rooms = rooms
        # Without live refresh, location reads can only use the last stored fix.
        self._refresher = refresher
        # Passed to `Whereis`, which accepts it but does not call it: `locate`
        # answers without an address.
        self._geocoder = geocoder
        # Missing mobility data makes derived location unavailable.
        self._mobility = mobility
        # Nora's configured author id for tool calls that act as her.
        self._ai_peer = ai_peer
        self._unit_for = unit_for
        self._computer = computer
        self._computer_admission = computer_admission
        self._browser_manager = browser_manager
        self._computer_scope_for = computer_scope_for
        self._computer_context_invalidate = computer_context_invalidate
        self._computer_events = computer_events
        self._computer_settings = computer_settings
        self._computer_sessions = computer_sessions
        self._computer_leases = computer_leases
        self._computer_exports = computer_exports
        self._browser = browser
        self._artifact_link_base = artifact_link_base
        self._clock = clock
        # Budget, specification and execution all use the caller's same MCP allowlist.
        self._mcp_tools = dict(mcp_tools) if mcp_tools is not None else {}
        self._mcp_act_envelope = mcp_act_envelope
        # One immutable snapshot for running identity and shipped release history.
        self._versions = versions if versions is not None else VersionManifest()
        self._releases = releases
        self._giphy = giphy
        # `nora.agent.reaction`: None keeps every reply exactly as written.
        self._reaction = reaction
        # Check Discord scope before accessing the music bridge. No bridge means unavailable.
        self._music = music
        # Keep image creation unavailable when generation is disabled.
        self._image_generator = image_generator
        self._image_refs_allowed = image_refs_allowed
        self._media_store = media_store
        # `_descriptions()`'s memo — process-lifetime for the reason the
        # transit catalogue is, and empty until the first catalogue renders.
        self._described: dict[str, str] | None = None
        # Memoize argument names because callable signatures are fixed for the process.
        self._param_names: dict[str, frozenset[str]] | None = None

    def budgets(self, *, allowed_mcp: frozenset[str] = frozenset()) -> Mapping[str, int]:
        """Admit only allowed MCP budgets because guard vetoes show the model every key."""
        budgets = dict(NATIVE_TOOL_BUDGETS)
        # Overlay explicit overrides so unspecified tools retain their catalog budgets.
        budgets.update(self._budget_overrides)
        for name in allowed_mcp:
            group = self._mcp_tools.get(name)
            if group is None:
                continue
            for tool in group.tools:
                budgets[tool.tool_name] = group.budget
        return budgets

    def terminal_tools(self) -> frozenset[str]:
        """Derive terminal verbs from the same declarations as budgets. With tool choice required,
        the guard must cancel the next pass to end a turn."""
        return frozenset(name for name, spec in NATIVE_TOOLS.items() if spec.terminal)

    def cacheable_tools(self) -> frozenset[str]:
        """Identify successful results eligible for the graph log."""
        return frozenset(name for name, spec in NATIVE_TOOLS.items() if spec.cacheable)

    def with_clock(self, clock: Callable[[], datetime]) -> ToolRegistry:
        """This registry with the one injected clock swapped, for an occasion whose reads see a
        fixed instant (the historical lane's evidence time): reads as of it, no live refresh."""
        from copy import copy

        scoped = copy(self)
        scoped._clock, scoped._historical, scoped._refresher = clock, True, None
        return scoped

    def withheld_tools(self) -> frozenset[str]:
        """Omit unwired reads and inactive memory tools consistently across occasions."""
        return self._withheld

    async def proactive_room_tools(
        self, *, platform: str, conversation_id: str, proactive: bool, now: datetime,
    ) -> tuple[str, ...]:
        """The acts a proactive pass could take in one room as its permits and budgets stand."""
        return await proactive_room_tools(
            platform=platform, conversation_id=conversation_id, proactive=proactive, now=now,
            withheld=self._withheld, social_actions=self._social_actions,
            social_action_tools=SOCIAL_ACTION_TOOLS, image_generator=self._image_generator,
        )

    def read_only_tools(self) -> frozenset[str]:
        """Derive the read-only ceiling from tool effects because configuration must never let
        unattended research act."""
        return frozenset(name for name, spec in NATIVE_TOOLS.items() if spec.read_only)

    def tool_names(self) -> tuple[str, ...]:
        """Supply names to the doctrine gate without reversing the import boundary."""
        return tuple(name for name, spec in NATIVE_TOOLS.items() if not spec.plugin)

    def _digest_lines(
        self, names: Iterable[str], *, hot: Container[str] = frozenset()
    ) -> list[str]:
        """`- name — first sentence`, one line per name, sorted.

        """
        described = self._descriptions()
        lines = []
        for name in sorted(names):
            mark = "*" if name in hot else "-"
            first = _opening(described.get(name, ""))
            lines.append(f"{mark} {name} — {first}" if first else f"{mark} {name}")
        return lines

    def tool_catalogue(self, *, hot: Container[str] = HOT_TOOLS) -> str:
        """Index each tool by its opening paragraph so selection does not require a full schema."""
        names = set(self.tool_names()) - {LOADER_TOOL}
        return "\n".join(self._digest_lines(names, hot=hot))

    def _descriptions(self) -> Mapping[str, str]:
        """Cache model-facing descriptions for the life of the loaded code."""
        if self._described is None:
            self._described = {
                entry["name"]: str(entry.get("description") or "")
                for entry in self.catalog()
            }
        return self._described

    def catalog(self) -> tuple[dict, ...]:
        """Expose live tool metadata to the portal without importing Strands there. Keep declared
        fields when an individual description cannot be read."""
        catalog = []
        for spec in self._introspection_specs():
            declared = NATIVE_TOOLS[spec.name]
            entry: dict = {
                "name": spec.name,
                "budget": declared.budget,
                "tool_class": declared.tool_class,
                "terminal": declared.terminal,
                "time_shiftable": declared.time_shiftable,
                "source_tier": declared.source_tier,
                "cacheable": declared.cacheable,
                "read_only": declared.read_only,
                "side_effect_state": declared.side_effect_state,
                "idempotency": declared.idempotency,
                "retry": declared.retry,
                "output_contract": declared.output_contract,
            }
            try:
                metadata = FunctionToolMetadata(spec.call).extract_metadata()
                description = metadata.get("description")
                if description:
                    entry["description"] = description
            except Exception:
                log.exception("could not introspect tool %s for the catalog", spec.name)
            catalog.append(entry)
        return tuple(sorted(catalog, key=lambda entry: entry["name"]))

    def _introspection_specs(self) -> tuple[ToolSpec, ...]:
        """Build uninvoked native callables for both portal descriptions and guard signatures."""
        return build_tool_specs(
            display_name=self._display_name,
            store=None,
            conversation_id="catalog",
            conversation_type="group",
            persons=None,
            deliverer=None,
            metrics=None,
            room=self._catalog_room(),
            # Include platform-specific tools because the catalog covers the deployment across
            # rooms.
            dream_adaptor="catalog",
            # Inspect both memory surfaces so the argument table covers either deployment choice.
            all_memory_surfaces=True,
            question="",
            context_window=40,
            transit_source=self._transit,
            # Supply the real generator so image_create states the deployed reference limit.
            image_generator=self._image_generator,
            content_checks=self._content_checks,
        )

    @property
    def content_checks(self) -> bool:
        return self._content_checks

    @property
    def video_chunk_seconds(self) -> int:
        """Share the automatic video cutoff between Instagram tools and public summons."""
        return self._video_chunk_seconds

    def tool_param_names(self) -> Mapping[str, frozenset[str]]:
        """Derive accepted names from signatures and exclude SDK-injected parameters. Missing
        entries leave the guard without enough evidence to veto."""
        if self._param_names is None:
            names: dict[str, frozenset[str]] = {}
            for spec in self._introspection_specs():
                try:
                    params = inspect.signature(spec.call).parameters
                except (TypeError, ValueError):
                    # Isolate introspection failures so one unreadable tool cannot hide other
                    # signatures.
                    log.exception(
                        "could not introspect tool %s for tool_param_names", spec.name)
                    continue
                names[spec.name] = frozenset(
                    name for name in params if name not in _SPECIAL_TOOL_PARAMS
                )
            self._param_names = names
        return self._param_names

    @staticmethod
    def _catalog_room() -> Any:
        """Supply only room attributes needed to build uninvoked tool specs."""
        return SimpleNamespace(
            # Use Discord so the deployment catalog includes platform-specific tools.
            platform="discord", conversation_id="catalog", tagger=None,
        )

    def specs(
        self,
        *,
        store: Any,
        conversation_id: str,
        conversation_type: str,
        persons: Any,
        deliverer: Any,
        metrics: Any,
        room: Room,
        question: str = "",
        context_window: int = 40,
        transcript: tuple[TranscriptRow, ...] | None = None,
        lookup_window: tuple[TranscriptRow, ...] | None = None,
        fire_turn: bool = False,
        relay_turn: bool = False,
        location_trusted: bool = False,
        links: LinkCarry | None = None,
        supplied_unit: str | None = None,
        dream_adaptor: str = "",
        subagent_job: str = "",
        checkpoint_sink: Any = None,
        grant: frozenset[str] | None = None,
        shelf: ToolShelf | None = None,
        on_rows: Callable[[Sequence[TranscriptRow]], None] | None = None,
        message: Any = None,
        engagement: bool = False,
        commit_intentions: bool | None = None,
    ) -> tuple[ToolSpec, ...]:
        """Build room-bound tool specs before Strands adaptation."""
        return build_tool_specs(
            display_name=self._display_name,
            store=store, conversation_id=conversation_id, conversation_type=conversation_type,
            persons=persons, deliverer=deliverer, metrics=metrics,
            room=room, transit_source=self._transit, route_source=self._route,
            vision_source=self._vision, blob_store=self._blobs,
            vision_cache=self._vision_cache, video_readings=self._video_readings,
            describe_models=self._describe_models,
            describe_providers=self._describe_providers,
            describe_max_bytes=self._describe_max_bytes,
            video_chunk_seconds=self._video_chunk_seconds,
            video_max_chunks=self._video_max_chunks,
            media_join=self._media_join,
            search_source=self._search, weather_source=self._weather,
            fetch_source=self._fetch, fetched_pages=self._fetched_pages,
            parking_source=self._parking,
            street_parking_source=self._street_parking,
            social_source=self._social,
            linkedin_source=self._linkedin,
            presence_source=self._presence, presence_circles=self._circles,
            location_trusted=location_trusted,
            mobility=self._mobility,
            refresher=self._refresher,
            geocoder=self._geocoder,
            question=question, context_window=context_window,
            transcript=transcript, lookup_window=lookup_window,
            ai_peer=self._ai_peer, fire_turn=fire_turn, relay_turn=relay_turn,
            dream_adaptor=dream_adaptor,
            subagent_job=subagent_job, checkpoint_sink=checkpoint_sink,
            grant=grant,
            clock=self._clock, historical=self._historical,
            unit_for=self._unit_for,
            supplied_unit=supplied_unit,
            links=links,
            relay=self._relay,
            rooms=self._rooms,
            observations=self._observations,
            graph_retrieval=(self._engagement_graph_retrieval if engagement
                             else self._graph_retrieval),
            intention_admission=(
                self._intention_admission
                if (engagement if commit_intentions is None else commit_intentions) else None
            ),
            memory_intake=self._memory_intake,
            lineage=self._lineage,
            profile_reader=self._profile_reader,
            social_items=self._social_items, social_actions=self._social_actions,
            versions=self._versions, releases=self._releases,
            giphy_source=self._giphy,
            reaction_picker=self._reaction,
            computer=self._computer, computer_events=self._computer_events,
            computer_settings=self._computer_settings,
            computer_sessions=self._computer_sessions,
            computer_leases=self._computer_leases,
            computer_exports=self._computer_exports,
            browser=self._browser,
            computer_admission=self._computer_admission,
            browser_manager=self._browser_manager,
            computer_scope_for=self._computer_scope_for,
            computer_context_invalidate=self._computer_context_invalidate,
            artifact_link_base=self._artifact_link_base,
            music=self._music,
            image_generator=self._image_generator,
            image_refs_allowed=self._image_refs_allowed,
            media_store=self._media_store,
            documents=self._documents,
            subagent=self._subagent,
            video=self._video, video_ref_kinds=self._video_ref_kinds,
            external_files=self._external_files, google_account=self._google_account,
            shelf=shelf,
            on_rows=on_rows,
            room_management=self._room_management,
            message=message,
            content_checks=self._content_checks,
        )

    def build(
        self,
        *,
        store: Any,
        conversation_id: str,
        conversation_type: str,
        persons: Any,
        deliverer: Any,
        metrics: Any,
        room: Room,
        question: str = "",
        context_window: int = 40,
        transcript: tuple[TranscriptRow, ...] | None = None,
        lookup_window: tuple[TranscriptRow, ...] | None = None,
        fire_turn: bool = False,
        allowed_mcp: frozenset[str] = frozenset(),
        location_trusted: bool = False,
        links: LinkCarry | None = None,
        supplied_unit: str | None = None,
        dream_adaptor: str = "",
        on_rows: Callable[[Sequence[TranscriptRow]], None] | None = None,
        message: Any = None,
    ) -> list[Any]:
        """Return only the tools from the same surface production loops use."""
        return self.surface(
            store=store, conversation_id=conversation_id, conversation_type=conversation_type,
            persons=persons, deliverer=deliverer, metrics=metrics,
            room=room, question=question, context_window=context_window,
            transcript=transcript, lookup_window=lookup_window,
            fire_turn=fire_turn, allowed_mcp=allowed_mcp,
            location_trusted=location_trusted, links=links,
            supplied_unit=supplied_unit, dream_adaptor=dream_adaptor,
            on_rows=on_rows, message=message,
        ).tools

    def surface(
        self,
        *,
        store: Any,
        conversation_id: str,
        conversation_type: str,
        persons: Any,
        deliverer: Any,
        metrics: Any,
        room: Room,
        question: str = "",
        context_window: int = 40,
        transcript: tuple[TranscriptRow, ...] | None = None,
        lookup_window: tuple[TranscriptRow, ...] | None = None,
        fire_turn: bool = False,
        relay_turn: bool = False,
        allowed_mcp: frozenset[str] = frozenset(),
        location_trusted: bool = False,
        links: LinkCarry | None = None,
        supplied_unit: str | None = None,
        dream_adaptor: str = "",
        subagent_job: str = "",
        checkpoint_sink: Any = None,
        grant: frozenset[str] | None = None,
        on_rows: Callable[[Sequence[TranscriptRow]], None] | None = None,
        defer: bool = False,
        occasion: str | None = None,
        message: Any = None,
        engagement: bool = False,
        commit_intentions: bool | None = None,
    ) -> ToolSurface:
        """Build the resident tools, deferred shelf and catalogue from one admitted set."""
        if commit_intentions is None:
            commit_intentions = engagement
        scope = ToolScope(
            platform=None if room is None else room.platform,
            dreamer=bool(dream_adaptor), grant=grant,
            tag_turn=not (fire_turn or dream_adaptor or subagent_job),
            worker=bool(subagent_job), engagement=engagement,
            proactive_social_engage=bool(
                getattr(self._social_actions, "proactive_like_enabled", False)
            ),
        )
        shelf = ToolShelf()
        specs = self.specs(
            store=store, conversation_id=conversation_id, conversation_type=conversation_type,
            persons=persons, deliverer=deliverer, metrics=metrics,
            room=room, question=question, context_window=context_window,
            transcript=transcript, lookup_window=lookup_window,
            fire_turn=fire_turn, relay_turn=relay_turn,
            location_trusted=location_trusted, links=links,
            supplied_unit=supplied_unit, dream_adaptor=dream_adaptor,
            subagent_job=subagent_job, checkpoint_sink=checkpoint_sink,
            grant=grant, shelf=shelf, on_rows=on_rows, message=message, engagement=engagement,
            commit_intentions=commit_intentions,
        )
        withheld = self._withheld | withheld_social_actions(
            self._social_actions, subagent_job=subagent_job, dream_adaptor=dream_adaptor, room=room,
            fire_turn=fire_turn, conversation_id=conversation_id, names=SOCIAL_ACTION_TOOLS,
        )
        if engagement and self._engagement_graph_retrieval is not None:
            withheld = withheld - {"graph_search", "graph_read"}
        if commit_intentions and self._intention_admission is not None:
            withheld = withheld - {"graph_commit"}
        loader = next(spec for spec in specs if spec.name == LOADER_TOOL)
        admitted = [
            s for s in specs
            if s.name != LOADER_TOOL and scope.admits(s.name) and s.name not in withheld
        ]
        hot = hot_tools(occasion)
        resident = [spec for spec in admitted if not defer or spec.name in hot]
        shelf.stock({
            spec.name: adapt(spec) for spec in admitted
            if defer and spec.name not in hot
        })
        tools = [adapt(spec) for spec in resident]
        if shelf:
            tools.append(adapt(loader))
        for name in sorted(allowed_mcp):
            group = self._mcp_tools.get(name)
            if group is not None:
                tools.extend(aggregate_budgeted_tools(group, self._mcp_act_envelope))
        return ToolSurface(
            scope=scope,
            tools=tools,
            resident=(spec.name for spec in resident),
            shelf=shelf,
            admitted=(spec.name for spec in admitted),
            render=lambda names, hot: self._digest_lines(names, hot=hot),
            # A shelved tool called by name loads on the spot (`ShelfLoader`'s
            # docstring has the reasoning): without it, every direct call
            # costs a failed round trip and a cache miss.
            hooks=(ShelfLoader(shelf),) if shelf else (),
        )
