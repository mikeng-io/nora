"""Capture source requirements beside each SDK call, without changing its result."""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import replace
from functools import wraps
from typing import Any

from strands.hooks import AfterToolCallEvent, BeforeToolCallEvent, HookProvider, HookRegistry

from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.ports import ToolSpec
from nora.domain.lineage import PRESENCE, ROW, Lineage, LineageEntry, message, room_key
from nora.domain.turn_record import DisclosureRequirement
from nora.memory import note_looked_up, note_sources, one_read

_CURRENT: ContextVar[list[DisclosureRequirement] | None] = ContextVar(
    "turn_item_requirements", default=None,
)


# The room a tool ran in is its only disclosure boundary when its catalogue entry says so; any
# other tool records its source's gates, and an unmodelled gate stays withheld.
def _room_disclosed(name: str) -> bool:
    spec = NATIVE_TOOLS.get(name)
    return spec is not None and spec.room_disclosed


def _brings_in(name: str) -> bool:
    """Whether its answer can hold what the pass had not seen; an act answers with what was done."""
    spec = NATIVE_TOOLS.get(name)
    return spec is None or spec.looks_up or spec.tool_class == "workspace"


def record_requirement(requirement: DisclosureRequirement) -> None:
    """Record where an answer came from, for the turn's trace and for what the pass makes."""
    _require(requirement)
    entries = (*requirement.entries, *(
        LineageEntry(PRESENCE, person, requirement.origin)
        for person in requirement.location_subjects if requirement.location))
    note_sources(Lineage.of({ROW: entries}) if requirement.resolved else None)


def _require(requirement: DisclosureRequirement) -> None:
    current = _CURRENT.get()
    if current is not None:
        current.append(requirement)


class TurnRecording(HookProvider):
    def __init__(self) -> None:
        self.requirements: dict[str, list[DisclosureRequirement]] = {}

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeToolCallEvent, self.before)
        registry.add_callback(AfterToolCallEvent, self.after)

    def before(self, event: BeforeToolCallEvent) -> None:
        held: list[DisclosureRequirement] = []
        self.requirements[event.tool_use["toolUseId"]] = held
        _CURRENT.set(held)

    def after(self, event: AfterToolCallEvent) -> None:
        _CURRENT.set(None)

    def to_json(self) -> dict[str, Any]:
        return {key: [r.to_json() for r in held] for key, held in self.requirements.items()}


def in_room(spec: ToolSpec, *, platform: str, conversation_id: str) -> ToolSpec:
    """The tool's actual bound room, including Cognition's room-dispatched reads."""
    origin = room_key(platform, conversation_id)

    @wraps(spec.call)
    async def call(*args: Any, **kwargs: Any) -> Any:
        current = _CURRENT.get()
        before = len(current) if current is not None else 0
        record_requirement(DisclosureRequirement(origin, (message(origin),)))
        try:
            with one_read() as told:
                return await spec.call(*args, **kwargs)
        finally:
            if not told.sources and not _room_disclosed(spec.name) and _brings_in(spec.name):
                note_looked_up(None)
            local = _room_disclosed(spec.name)
            if spec.name == "message_send":
                local = kwargs.get("room") is None and kwargs.get("reaction") is None
            if current is not None and len(current) == before + 1 and not local:
                _require(DisclosureRequirement(None, (), resolved=False))

    return replace(spec, call=call)
