"""What somebody's own pages may show them, over the managed fakes of a test's world."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.agent.own_pages import OwnPages
from nora.agent.room import Room
from nora.agent.tool_deps import (
    LocationDeps,
    MemoryDeps,
    RuntimeDeps,
    ToolCollaborators,
    ToolDeps,
    TurnDeps,
)
from nora.agent.tools import build_tool_specs
from nora.domain.lineage import PORTAL, RoomFacts
from nora.domain.live import LiveSequence
from nora.obs.metrics import Metrics
from nora.persons import Life360Membership
from nora.testing.managed_registry import FakeIdentityRegistry

Circles = Callable[[], Awaitable[Mapping[str, frozenset[str]]]]


@dataclass(frozen=True)
class Accounts:
    """Who shares each circle, as managed access is told of it."""

    circles: Circles

    async def circles_or_none(self) -> Mapping[str, frozenset[str]] | None:
        try:
            return await self.circles()
        except Exception:  # noqa: BLE001 — unread circles authorize nobody's location
            return None

    @asynccontextmanager
    async def reading(self) -> AsyncIterator[tuple[Life360Membership, ...]]:
        yield await self.current_memberships()

    async def current_memberships(self) -> tuple[Life360Membership, ...]:
        return tuple(Life360Membership(person, f"member-{person}", circle)
                     for circle, people in sorted((await self.circles()).items())
                     for person in sorted(people))


def own_lineage(
    bindings: Any, authority: Any, topology: Any, *, circles: Circles,
    rooms: Callable[[], Iterable[tuple[tuple[str, str], str, bool]]], chats_in: str | None = None,
) -> LineagePolicy:
    """`rooms` has each group room as it is now: its address, its unit and whether location is on
    there; `chats_in` is the unit that holds everybody's web chat, if any does."""
    access = IdentityAccess(
        bindings=bindings, authority=authority, topology=topology, registry=FakeIdentityRegistry(),
        presence_accounts=Accounts(circles))
    return LineagePolicy(
        _access=access,
        _portal=lambda person: None if chats_in is None else RoomFacts(
            PORTAL, frozenset({person}), chats_in, frozenset({person}), primary_id=person),
        rooms=LiveSequence(lambda: tuple(
            RoomFacts(platform, frozenset({room}), unit, None, location=location, primary_id=room)
            for (platform, room), unit, location in rooms())))


def own_pages(bindings: Any, authority: Any, topology: Any, **world: Any) -> OwnPages:
    lineage = own_lineage(bindings, authority, topology, **world)
    return OwnPages(lineage._access, lineage)


def own_chat_tools(
    lineage: LineagePolicy, asker: str, *, presence: Any, map_reads: Any, circles: Any,
    clock: Any, refresher: Any = None, unit: str | None = None,
) -> dict[str, Callable[..., Any]]:
    """Nora's own tools as they are bound in the web chat of `asker`."""
    access = lineage._access
    specs = build_tool_specs(deps=ToolDeps(
        turn=TurnDeps(
            store=None, conversation_id=asker, conversation_type="dm",
            persons=access.persons_view(), deliverer=None, metrics=Metrics(),
            room=Room(platform=PORTAL, conversation_id=asker, roster_source=None, access=access)),
        collaborators=ToolCollaborators(
            location=LocationDeps(
                presence_source=presence, presence_circles=circles, map_reads=map_reads,
                refresher=refresher, mobility=SimpleNamespace()),
            memory=MemoryDeps(lineage=lineage),
            runtime=RuntimeDeps(content_checks=False, clock=clock, unit_for=lambda *_: unit))))
    return {spec.name: spec.call for spec in specs}
