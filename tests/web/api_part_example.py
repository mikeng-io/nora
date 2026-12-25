"""A tiny bridge, as short as a server of one part of Nora's API can be: it sends, says that it
has no votes, tells a room's members by the platform's own word for the room, keeps a file and says
something aloud. A real one is given the same things, over a real platform."""

from __future__ import annotations

import functools
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, get_args
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from nora.domain.api import (
    CallerKind,
    ContractName,
    OperationOutcome,
    OperationRequest,
    Page,
    PartState,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
    ServiceRegistration,
)
from nora.domain.operation_records import Ended, OperationRecords
from nora.infra.operation_records import FileOperationRecords
from nora.web.v1 import (
    CollectionRoute,
    HealthPart,
    OperationKindSpec,
    OperationRoute,
    build_part,
    measured_health_route,
)
from nora.web.v1.services import Services

NORA = frozenset({CallerKind.SERVICE})
APP = ServiceRegistration(
    name="nora", contracts=frozenset({
        ContractName.PLATFORM, ContractName.VOICE, ContractName.SYSTEM}),
    kinds=frozenset({"platform.send", "platform.vote", "voice.say"}))
PUBLISHER = ServiceRegistration(
    name="publisher", contracts=APP.contracts, kinds=APP.kinds)
Ref = Field(min_length=1, max_length=128)


class MemberItem(BaseModel):
    id: str
    name: str | None


class MembersQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    room: str = Ref


class Connection(BaseModel):
    id: str
    run: str


class _Operation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: str = Ref
    subject: str = Ref


class Send(_Operation):
    kind: Literal["send"]
    text: str


class Vote(_Operation):
    kind: Literal["vote"]
    choice: int


class Say(_Operation):
    kind: Literal["say"]
    run: str
    text: str


class OperationItem(BaseModel):
    id: str
    kind: str
    subject: str
    outcome: OperationOutcome
    reason: str | None = None
    recorded_at: datetime
    post: str | None = Field(None, description="The platform's own word for what it took.")


class Platform:
    """The outside: it keeps what it was given."""

    def __init__(self) -> None:
        self.taken: list[str] = []

    async def take(self, request: OperationRequest) -> Ended:
        self.taken.append(request.payload.text)
        return Ended(OperationOutcome.COMPLETE, said={"post": f"post-{len(self.taken)}"})


def ok(payload: Any) -> Read[Any]:
    """A read that found it."""
    return Read(outcome=ReadOutcome.OK, payload=payload, observed_at=datetime.now(UTC),
                source="example", scope=Scope(kind=ScopeKind.INSTALLATION))


async def _members(request: ReadRequest) -> Read[Page[MemberItem]]:
    return ok(Page(items=(MemberItem(id=f"{request.params.room}/1", name="Example"),), order="id"))


async def _health() -> tuple[datetime, tuple[HealthPart, ...]]:
    return datetime.now(UTC), (HealthPart(id="session", state=PartState.OK),)


def operations(
    contract: ContractName, records: OperationRecords, platform: Platform,
    *kinds: type[_Operation], unsupported: frozenset[str] = frozenset(), **changed: Any,
) -> OperationRoute:
    """The kinds of one contract, each done once by the platform."""
    return OperationRoute(
        contract=contract, stable_name=f"{contract}_operations", callers=NORA,
        kinds=tuple(OperationKindSpec(get_args(kind.model_fields["kind"].annotation)[0], kind)
                    for kind in kinds),
        result_type=OperationItem, unsupported=unsupported, get_handler=records.get,
        **{"submit_handler": functools.partial(records.submit, effect=platform.take), **changed})


def example_part(
    platform: Platform, kept: Path, services: Services, **changed: Any,
) -> types.SimpleNamespace:
    """The whole composition; a test changes one thing of it to break one rule."""
    run = uuid4().hex

    async def _say(request: OperationRequest) -> Ended:
        if request.payload.run != run:  # what an earlier run did of it, nobody here can tell
            return Ended(OperationOutcome.UNCERTAIN)
        return await platform.take(request)

    async def _connections(_request: ReadRequest) -> Read[Page[Connection]]:
        return ok(Page(items=(Connection(id="voice", run=run),), order="id"))

    records = changed.pop("records", FileOperationRecords)
    sent = records(kept / "platform", source="example", keep=timedelta(days=1))
    # A sound ends with the process, and so does what is known of it: `run` stands for the rest.
    said = FileOperationRecords(kept / run / "voice", source="example", keep=timedelta(days=1))
    parts: dict[str, Any] = {
        "health": measured_health_route(_health, source="example"),
        "routes": (
            CollectionRoute(
                contract=ContractName.PLATFORM, collection="members", stable_name="room_members",
                item_type=MemberItem, callers=NORA, query_body_type=MembersQuery,
                query_handler=_members),
            CollectionRoute(
                contract=ContractName.VOICE, collection="connections", stable_name="connections",
                item_type=Connection, callers=NORA, list_handler=_connections),
            *changed.pop("more", ())),
        "operations": (
            operations(ContractName.PLATFORM, sent, platform, Send, Vote,
                       unsupported=frozenset({"vote"})),
            operations(ContractName.VOICE, said, platform, Say, submit_handler=functools.partial(
                said.submit, effect=platform.take if changed.pop("any_run", False) else _say))),
    } | changed
    app = build_part(services=services, record=lambda *_: None, trace_id=lambda: None, **parts)
    return types.SimpleNamespace(app=app, run=run)
