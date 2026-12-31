"""Bind tools per occasion before choosing resident and deferred schemas. A shelf belongs to one
turn so schemas loaded for one room cannot appear in another."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import cached_property
from typing import Any, Literal

from opentelemetry import baggage

from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.catalog.groups import CARD_TOOLS, COMPUTER_TOOLS
from nora.agent.catalog.model import ToolClass, turn_occasion
from nora.domain.models import NormalizedMessage
from nora.domain.spoken import said_in_call
from nora.obs.tracing import record_eval_event

#: Pass kinds that draw tools from the native catalog.
PassKind = Literal["called", "proactive", "live", "wake", "worker"]

#: The classes each pass kind holds. A tool without a class is offered to no pass.
#: Proactive passes omit `shared_work` until document write authority is wired for them.
PASS_CLASSES: Mapping[PassKind, frozenset[ToolClass]] = {
    "called": frozenset(
        {"look", "workspace", "shared_work", "noticed", "delegation", "people", "graph"}
    ),
    "proactive": frozenset({"look", "workspace", "noticed", "graph"}),
    # It is heard as it is said, and any voice near the phone may ask: what reads and no more.
    "live": frozenset({"look", "graph"}),
    "wake": frozenset({"look", "workspace", "graph"}),
    "worker": frozenset({"look", "workspace", "shared_work", "noticed", "runtime"}),
}

#: What a request of a live call may use beside looking and her own computer: an answer here,
#: words for another room that wait for a press, a promise kept here, a video that is brought here.
_CALL_REQUEST_ACTS: frozenset[str] = frozenset({
    "message_send", "draft_create", "graph_commit", "graph_search", "graph_read", "video_create",
    "subagent_list", "subagent_read",
})


def call_request_tools() -> frozenset[str]:
    """What a turn that answers a live call may use. Whoever was near the phone may have asked, and
    a word can be misheard, so nobody but the caller notices any of it. A browser presses and sends
    what others would notice, and a sub-agent acts by itself, so neither is among it."""
    return _CALL_REQUEST_ACTS | {
        name for name, spec in NATIVE_TOOLS.items()
        if spec.tool_class in ("look", "workspace") and not spec.reported_to_subject
        and name != "web_browse"}


def quiet_look_tools() -> frozenset[str]:
    """What a look at a quiet room may use. Nobody asked for anything, so no word of the room goes
    to a service outside, nor to her computer, whose programs and browser reach the web."""
    return frozenset(name for name, spec in NATIVE_TOOLS.items()
                     if not spec.outside and name not in COMPUTER_TOOLS)


def turn_reach(message: NormalizedMessage, room: Any) -> tuple[
    frozenset[str], frozenset[str] | None, str | None,
]:
    """A called turn's tool servers, the tools it is limited to, and the occasion that keeps voice
    tools resident, to avoid an audible pause for loading. A request of a live call reaches less."""
    if said_in_call(message.raw):
        return frozenset(), call_request_tools(), turn_occasion(voice=False)
    return (room.tools if room is not None else frozenset(), None,
            turn_occasion(voice=message.voice))


#: The music verbs. In a Discord room they control the voice channel's player; elsewhere they
#: control the group's shared list, for the person who asks and only where that list is served.
MUSIC_TOOLS: frozenset[str] = frozenset({
    "music_play", "music_cancel", "music_update", "music_read",
})

#: Tools a reply does without inside a class it holds: the floor already lists a room's
#: documents, and live social reads stand in for the recorded stream.
DREAMER_ONLY_TOOLS: frozenset[str] = frozenset(
    {"document_list", "document_revise", "social_read"}
)


@dataclass(frozen=True)
class ToolScope:
    """The native tools an occasion may advertise on its platform and grant."""

    platform: str | None
    dreamer: bool = False
    grant: frozenset[str] | None = None
    tag_turn: bool = True
    worker: bool = False
    engagement: bool = False
    proactive_social_engage: bool = False
    group_music: bool = False
    live: bool = False

    @property
    def pass_kind(self) -> PassKind:
        if self.live:
            return "live"
        if self.worker:
            return "worker"
        if self.dreamer:
            return "wake"
        if self.tag_turn:
            return "called"
        return "proactive"

    def admits(self, name: str) -> bool:
        if self.grant is not None and name not in self.grant:
            return False
        spec = NATIVE_TOOLS.get(name)
        if spec is None:
            return False
        kind = self.pass_kind
        if kind == "live" and (
                spec.reported_to_subject or spec.outlasts_talk or not spec.read_only):
            return False
        if spec.tool_class not in PASS_CLASSES[kind]:
            return False
        if name == "social_engage":
            if kind not in ("called", "proactive"):
                return False
            if kind == "proactive" and not self.proactive_social_engage:
                return False
        if name in ("social_relation", "poll_vote", *CARD_TOOLS) and kind != "called":
            return False
        if name in MUSIC_TOOLS and kind == "proactive":
            return False
        if self.platform is None:
            return True
        if name in MUSIC_TOOLS and self.platform != "discord":
            return self.group_music and kind in ("called", "live")
        if name == "document_list" and kind == "proactive" and self.engagement:
            return True
        return not (name in DREAMER_ONLY_TOOLS and not self.dreamer)


def withheld_social_actions(
    social_actions: Any, *, subagent_job: str, dream_adaptor: str,
    fire_turn: bool, conversation_id: str, room: Any, names: frozenset[str],
) -> frozenset[str]:
    """Return social action tool names not permitted for this occasion, room and caller."""
    if social_actions is None:
        return frozenset()
    occasion = (
        "subagent" if subagent_job
        else ("reflection" if dream_adaptor else ("proactive" if fire_turn else "called"))
    )
    tagger = getattr(room, "tagger", None)
    caller_id = tagger.person_id if tagger is not None else ""
    return frozenset(
        name for name in names
        if not social_actions.tool_permitted(
            name, occasion=occasion, room_id=conversation_id, caller_id=caller_id)
    )


async def proactive_room_tools(
    *, platform: str, conversation_id: str, proactive: bool, now: Any,
    withheld: frozenset[str], social_actions: Any, social_action_tools: frozenset[str],
    image_generator: Any, computer_ready: bool,
) -> tuple[str, ...]:
    """Return proactive-only acts available in one room from PASS_CLASSES, permits and budgets."""
    if not proactive:
        return ()
    extra_classes = PASS_CLASSES["proactive"] - PASS_CLASSES["wake"]
    scope = ToolScope(
        platform=platform, dreamer=False, tag_turn=False, worker=False, engagement=True,
        proactive_social_engage=bool(getattr(social_actions, "proactive_like_enabled", False)),
    )
    candidates = {
        name for name, spec in NATIVE_TOOLS.items()
        if spec.tool_class in extra_classes and scope.admits(name)
    } - withheld
    if image_generator is None:
        candidates.discard("image_create")
    if not computer_ready:
        candidates -= COMPUTER_TOOLS
    candidates -= withheld_social_actions(
        social_actions, subagent_job="", dream_adaptor="", fire_turn=True,
        conversation_id=conversation_id, room=None, names=social_action_tools,
    )
    if "social_engage" in candidates and social_actions is not None:
        check_budget = getattr(social_actions, "proactive_budget_available", None)
        if callable(check_budget) and not await check_budget(now):
            candidates.discard("social_engage")
    return tuple(sorted(candidates))


class ToolShelf:
    """Hold already authorized tools for loading by name during this turn only."""

    def __init__(self) -> None:
        self._held: dict[str, Any] = {}

    def stock(self, held: Mapping[str, Any]) -> None:
        self._held = dict(held)

    def get(self, name: str) -> Any | None:
        return self._held.get(name)

    def names(self) -> frozenset[str]:
        return frozenset(self._held)

    def __bool__(self) -> bool:
        return bool(self._held)


class ToolSurface:
    """Expose resident tools plus a loader only when admitted tools remain on the shelf."""

    def __init__(
        self,
        *,
        scope: ToolScope,
        tools: Iterable[Any],
        resident: Iterable[str],
        shelf: ToolShelf,
        admitted: Iterable[str],
        render: Callable[[Iterable[str], frozenset[str]], list[str]],
        hooks: Iterable[Any] = (),
    ) -> None:
        self.scope = scope
        self.tools = list(tools)
        self.resident = frozenset(resident)
        self.shelf = shelf
        self.admitted = frozenset(admitted)
        self._render = render
        #: Hook providers the agent this surface is handed to must register —
        #: `ShelfLoader` when anything is shelved, nothing otherwise. Opaque
        #: here (this module imports no `strands`); built by the registry.
        self.hooks = tuple(hooks)
        if baggage.get_baggage("nora.eval.capture") == "true":
            surface = {
                "admitted": sorted(self.admitted), "resident": sorted(self.resident),
                "deferred": sorted(self.shelf.names()), "platform": scope.platform,
                "deferred_schemas": {name: (
                    {"status": "ok", "schema": held.tool_spec}
                    if (held := self.shelf.get(name)) is not None
                    and hasattr(held, "tool_spec") else {
                        "status": "unavailable", "note": "Deferred tool schema unavailable."}
                ) for name in sorted(self.shelf.names())},
                "grant": sorted(scope.grant) if scope.grant is not None else None,
            }
            record_eval_event("nora.tools.surface", {
                "nora.tools.surface": json.dumps(surface),
            })
            from .surface_evidence import SurfaceEvidence
            self.hooks = (*self.hooks, SurfaceEvidence(surface))

    def __iter__(self):
        yield from self.tools
        yield from (self.shelf.get(n) for n in sorted(self.shelf.names()))

    @cached_property
    def catalogue(self) -> str:
        return "\n".join(self._render(self.admitted, self.resident))

    @property
    def prompt_catalogue(self) -> str:
        """Omit the catalog when every admitted schema is already visible."""
        return "\n".join(self._render(self.shelf.names(), frozenset())) if self.shelf else ""

    def limits(self, base: Mapping[str, Any]) -> dict[str, Any]:
        """Allow one extra model call for deferred loading so it cannot displace real work. Keep
        token ceilings unchanged."""
        limits = dict(base)
        if self.shelf and "turns" in limits:
            limits["turns"] = int(limits["turns"]) + 1
        return limits


#: `tool_load`' per-call name cap. Its budget caps CALLS, not tokens: without
#: this, one `tool_load([...every name...])` would register the whole shelf in
#: a single call. Names beyond the cap are refused and asked for in the next call.
TOOL_LOAD_MAX_NAMES = 4


# Give each failed load a note. On success include only clauses for nonempty lists so a clean load
# stays bare.
TOOL_LOAD_UNAVAILABLE_NOTE = (
    "Loading isn't possible right now. Say so rather than guessing what the tool "
    "would have said."
)
_LOAD_NOTHING_FOUND_NOTE = (
    "None of those names is in your catalogue. Read it again rather than "
    "retrying the same names."
)


def _load_ok_note(unknown: list[str], refused: list[str]) -> str:
    parts = []
    if unknown:
        parts.append(
            "The unknown names are not in your catalogue: read it again rather "
            "than retrying them."
        )
    if refused:
        parts.append(
            f"The refused names were over the limit of {TOOL_LOAD_MAX_NAMES}: "
            "ask for those in your next call."
        )
    return " ".join(parts)


def load_onto(agent: Any, shelf: ToolShelf, names: Iterable[str]) -> dict:
    """Register on the current agent because Strands refreshes tool specs before every model
    call. A partial resolve is still ok; nothing_found means no name resolved, and unavailable
    means there is no registry to load onto."""
    registry = getattr(agent, "tool_registry", None)
    if registry is None:
        return {"status": "unavailable", "loaded": [], "already_loaded": [],
                "unknown": [], "refused": [], "note": TOOL_LOAD_UNAVAILABLE_NOTE}
    wanted = list(dict.fromkeys(names))
    asked, refused = wanted[:TOOL_LOAD_MAX_NAMES], wanted[TOOL_LOAD_MAX_NAMES:]
    loaded: list[str] = []
    already: list[str] = []
    unknown: list[str] = []
    for name in asked:
        if name in registry.registry or name in registry.dynamic_tools:
            # A resident tool, or one an earlier call this turn loaded.
            # `register_dynamic_tool` raises on a duplicate, and asking twice
            # is a wasted round trip, not an error.
            already.append(name)
            continue
        tool = shelf.get(name)
        if tool is None:
            unknown.append(name)
            continue
        registry.register_dynamic_tool(tool)
        loaded.append(name)
    status = "ok" if loaded or already else "nothing_found"
    result: dict = {"status": status, "loaded": loaded, "already_loaded": already,
                    "unknown": unknown, "refused": refused}
    note = (_load_ok_note(unknown, refused) if status == "ok"
            else _LOAD_NOTHING_FOUND_NOTE)
    if note:
        result["note"] = note
    return result


def deferred_surface(
    tools: Iterable[Any], *, resident: Iterable[str] | None = None, hooks: Iterable[Any] = (),
) -> ToolSurface:
    """Authorize and bind before shelving so loading cannot widen scope. Keeping everything resident
    removes the loader and its overhead."""
    from nora.agent.ports import ToolSpec, adapt
    from nora.agent.shelf_hook import ShelfLoader

    adapted = {}
    for tool in tools:
        if not hasattr(tool, "tool_name"):
            tool = adapt(
                ToolSpec(name=tool.__name__, description="", schema={}, call=tool, budget=20)
            )
        adapted[tool.tool_name] = tool
    shelf = ToolShelf()
    resident = set() if resident is None else set(resident)
    shelf.stock({name: tool for name, tool in adapted.items() if name not in resident})

    async def tool_load(names: list[str], tool_context: Any) -> dict:
        """Load tools by catalogue name. Call this when you need their schemas.

        Args:
            names: Catalogue tool names to load.

        Returns status ok with loaded/already_loaded names, nothing_found if no
        names resolve, or unavailable when there is no agent registry.
        """
        return load_onto(getattr(tool_context, "agent", None), shelf, names)

    loader = adapt(
        ToolSpec(name="tool_load", description="", schema={}, call=tool_load, budget=20)
    )

    def catalogue(names: Iterable[str], hot: frozenset[str]) -> list[str]:
        lines = []
        for name in sorted(names):
            spec = adapted[name].tool_spec
            description = spec.get("description", "").strip().split("\n\n")[0]
            lines.append(f"{'*' if name in hot else '-'} {name}: {' '.join(description.split())}")
        return lines

    return ToolSurface(
        scope=ToolScope(platform=None, dreamer=True, tag_turn=False),
        tools=[*(adapted[n] for n in sorted(resident)), *((loader,) if shelf else ())],
        resident=resident,
        shelf=shelf,
        admitted=adapted,
        render=catalogue,
        hooks=(*((ShelfLoader(shelf),) if shelf else ()), *hooks),
    )
