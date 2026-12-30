"""A bridge as Nora meets one, over a platform a test makes up: the real addresses and answers of
the `platform` contract. It asks nobody who they are."""

from __future__ import annotations

import tempfile
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

from aiohttp import web

from nora.domain.api import (
    Caller,
    CallerKind,
    OperationAnswer,
    OperationRequest,
    Read,
    ReadRequest,
)
from nora.domain.operation_records import Effect, Ended, OperationRecords
from nora.infra.operation_records import FileOperationRecords
from nora.platform.bridge.contract import (
    KIND_NAMES,
    BridgeFiles,
    NoSuchThingError,
    OwnAccountItem,
    PlatformActivityItem,
    PlatformActivityQuery,
    PlatformMemberItem,
    PlatformMembersQuery,
    PlatformRoomItem,
    PlatformRoomsQuery,
)
from nora.platform.bridge.custody import Custody
from nora.platform.bridge.operations import platform_effect
from nora.platform.bridge.service import ActionReply
from nora.platform.bridge.serving import NORA, Beside, bridge_part, health_parts
from nora.platform.signal.bridge_reads import SignalReads
from nora.web.v1 import HealthPart
from nora.web.v1.body import CALLER_KEY
from nora.web.v1.services import Services

Answered = Callable[[web.Request, web.StreamResponse], web.StreamResponse]
_NORA = Caller(kind=CallerKind.SERVICE, service=NORA)


@dataclass
class SaidByPlatform:
    """`BridgeReads` from what a test wrote down. What it did not is unavailable; a room or a
    server that is not among those it did does not exist."""

    account: OwnAccountItem | None = None
    rooms_there: Sequence[PlatformRoomItem] | None = None
    #: By room, and by server.
    members_there: Mapping[str, Sequence[PlatformMemberItem]] | None = None
    activity_there: Sequence[PlatformActivityItem] | None = None

    async def own_accounts(self) -> Sequence[OwnAccountItem] | None:
        return None if self.account is None else [self.account]

    async def rooms(self, query: PlatformRoomsQuery) -> Sequence[PlatformRoomItem] | None:
        if self.rooms_there is None:
            return None
        found = [room for room in self.rooms_there if room.id == query.room or (
            room.server is not None and room.server.id == query.within)]
        if not found:
            raise NoSuchThingError
        return found

    async def members(self, query: PlatformMembersQuery) -> Sequence[PlatformMemberItem] | None:
        if self.members_there is None:
            return None
        found = self.members_there.get(query.room or query.within or "")
        if found is None:
            raise NoSuchThingError
        return found

    async def activity(self, query: PlatformActivityQuery) -> Sequence[PlatformActivityItem] | None:
        return None if self.activity_there is None else [
            item for item in self.activity_there
            if item.kind == query.kind and item.id in query.people]


class LateRecords:
    """A ledger that is there only once what keeps it is composed."""

    def __init__(self, ledger: Callable[[], OperationRecords]) -> None:
        self._ledger = ledger

    async def submit(self, request: OperationRequest, *, effect: Effect) -> OperationAnswer[Any]:
        return await self._ledger().submit(request, effect=effect)

    async def get(self, request: ReadRequest) -> Read[Any]:
        return await self._ledger().get(request)


@dataclass
class StandInBridge:
    """One platform's bridge. `actions` are the acts that reached the platform, in the ledger's
    words; `reply` is what the platform says to each, and may wait or raise."""

    platform: str
    said: SaidByPlatform = field(default_factory=SaidByPlatform)
    offers: frozenset[str] = KIND_NAMES - {"relink", "operate", "withdraw"}
    reply: Callable[[Mapping[str, Any]], Awaitable[ActionReply]] | None = None
    records: OperationRecords | None = None
    files: BridgeFiles | None = None
    health: tuple[HealthPart, ...] = field(default_factory=lambda: health_parts(session=None))
    actions: list[dict[str, Any]] = field(default_factory=list)
    #: What people sent, by its key, where `files` is not given.
    held: Mapping[str, bytes] = field(default_factory=dict)
    #: What it serves of another contract.
    beside: Beside | None = None

    def __post_init__(self) -> None:
        self._kept = tempfile.TemporaryDirectory(prefix="stand-in-bridge-")
        kept = Path(self._kept.name)
        if self.records is None:
            self.records = FileOperationRecords(
                kept / "operations", source="stand-in", keep=timedelta(days=1))
        if self.files is None:
            (kept / "files").mkdir()
            for key, data in self.held.items():
                (kept / "files" / key).write_bytes(data)
            self.files = Custody(kept / "files", source="stand-in").files()

    async def _act(self, action: Mapping[str, Any]) -> ActionReply:
        self.actions.append(dict(action))
        if self.reply is None:
            return ActionReply("confirmed", platform_ref=f"sent-{len(self.actions)}",
                               platform_ms=1_700_000_000_000 + len(self.actions))
        return await self.reply(action)

    def part(self, services: Services | None = None) -> web.Application:
        """The bridge's whole part of the API; `services` for a test of who may ask."""
        if self.records is None or self.files is None:
            raise RuntimeError("a stand-in keeps what it is given")
        done = platform_effect(self._act)

        async def _effect(request: OperationRequest) -> Ended:
            ended = await done(request)
            authority = getattr(request.payload, "authority", None)
            said = {} if authority is None else {"authority": authority.model_dump()}
            return Ended(ended.outcome, ended.reason, {**ended.said, **said})

        async def _health() -> tuple[HealthPart, ...]:
            return self.health

        return bridge_part(
            self.platform, services=services or Services(), reads=self.said, records=self.records,
            effect=_effect, offers=self.offers, files=self.files, health=_health, metrics=None,
            beside=self.beside)

    def app(self) -> web.Application:
        """An application of its own that serves it."""
        app = web.Application()
        self.serve_on(app)
        return app

    def serve_on(
        self, app: web.Application, *, without: frozenset[str] = frozenset(),
        answered: Answered | None = None,
    ) -> None:
        """Serve it on `app` but for the paths in `without`; `answered` sees each answer."""
        for route in self.part().router.routes():
            path = "" if route.resource is None else route.resource.canonical
            if path in without or route.method == "HEAD":
                continue

            async def _handle(request: web.Request, handler: Any = route.handler) -> Any:
                request[CALLER_KEY] = _NORA
                answer = await handler(request)
                return answer if answered is None else answered(request, answer)

            app.router.add_route(route.method, path, _handle)


_DEFAULT_GROUPS = ({"id": "g1", "members": [{"number": "+852111"}]},)


def signal_bridge(
    groups: Callable[[], list[dict[str, Any]]] = lambda: list(_DEFAULT_GROUPS), **more: Any,
) -> StandInBridge:
    """The Signal bridge over signal-cli `listGroups` records, whose account is a made-up one."""
    class _Groups(SaidByPlatform):
        async def rooms(self, query: PlatformRoomsQuery) -> Any:
            return await _reads().rooms(query)

        async def members(self, query: PlatformMembersQuery) -> Any:
            return await _reads().members(query)

    def _reads() -> SignalReads:
        async def _rpc(_method: str, _params: dict[str, Any]) -> Any:
            return groups()
        return SignalReads(_rpc, account="generated-self")

    return StandInBridge("signal", _Groups(account=OwnAccountItem(
        id="generated-self", name=None, accounts=["generated-self"])), **more)
