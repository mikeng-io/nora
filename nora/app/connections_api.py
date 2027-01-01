"""Route declaration for `management` `connections`: what Nora is connected to outside and how each
stands, for whoever may manage credentials (docs/design/system/connections.md). No value and no
part of one is in any answer."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from nora.app.known_services import known_services
from nora.app.operator_caller import PEOPLE_ALONE, asker, who_did
from nora.app.setup_api import PersonNames, SetupReads, as_started
from nora.app.status_api import RecordedHealth, read_of_held, refused_to_manage
from nora.domain.access_contract import Action
from nora.domain.api import (
    Caller,
    CallerKind,
    ContractName,
    OperationOutcome,
    Page,
    Read,
    ReadRequest,
)
from nora.domain.connections import KnownService, Offer, ServiceUse, Standing, Way
from nora.domain.credentials import MasterKeyError
from nora.domain.managed import Outcome
from nora.domain.source_health import FaultReason, PartNow
from nora.domain.values import now_utc
from nora.infra.credentials import PublicHalf
from nora.infra.sql.connections import NEVER, Attempt, ConnectionFacts, SqlConnections
from nora.infra.sql.credentials import CredentialDoor
from nora.infra.sql.settings import Stored
from nora.infra.sql.setup_reads import Running, SqlSetupReads
from nora.people import Reach
from nora.policy import Policy
from nora.web.v1 import CollectionRoute, PersonRef

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from nora.config import Config

log = logging.getLogger("nora.app.connections_api")

_SOURCE = "management.connections"
#: How long one may take to answer after a start or a change before it is said to be down.
_COMES = timedelta(minutes=3)


def manages_credentials(reach: Reach) -> bool:
    """Whether they may manage the credentials of this instance, which is held at the top alone."""
    return any(item.kind == "instance" and Action.MANAGE_CREDENTIALS in item.actions
               for item in reach.resources)


def manages_everything(reach: Reach, given: frozenset[Action]) -> bool:
    """Whether they hold on the instance every management action that can be `given` here."""
    return any(item.kind == "instance" and set(item.actions) >= given for item in reach.resources)


#: What somebody holds of a connection's rights: *manage credentials*, or every management action,
#: which a first account takes.
Held = Literal["credentials", "everything"]
#: Runs a read that is told what the caller holds, None for nothing, and asks again before anything
#: is released. It is one question, so that nothing changes between two.
WhoConnects = Callable[
    [Caller, Callable[[Held | None], Awaitable[Any]]], Awaitable[tuple[Outcome, Any | None]]]


def held_of(reach: Reach, given: frozenset[Action]) -> Held | None:
    if not manages_credentials(reach):
        return None
    return "everything" if manages_everything(reach, given) else "credentials"


async def asked_of(
    caller: Caller, who: WhoConnects,
) -> tuple[OperationOutcome | None, bool]:
    """Why `caller` may ask for nothing, or None, and whether they hold every action."""
    told: list[Held | None] = []

    async def _note(caller: Caller, read: Callable[[bool], Awaitable[Any]]) -> Any:
        async def _with(held: Held | None) -> Any:
            told.append(held)
            return await read(held is not None)
        return await who(caller, _with)

    return await refused_to_manage(caller, _note), told == ["everything"]


class CredentialInUse(BaseModel):
    """That there is one. Nothing tells what it is, or a part of it."""

    since: datetime | None = Field(
        description="Since when it is in use. Null where the host's file holds it.")
    by: PersonRef | None = Field(
        description="Null where the operator gave it at the host or the host's file holds it.")


class OutsideConnection(BaseModel):
    """One outside service that Nora uses or could use."""

    id: str
    kind: ServiceUse = Field(description="What it is used for.")
    name: str = Field(description="What the service is called: a provider of models by its name in "
                      "the settings, and `models` where it has none there.")
    way: Way = Field(
        description="How it is made: something is pasted, a phone scans a code, somebody signs in "
        "at the provider, or it is done at the host.")
    asks: list[str] = Field(description="What is pasted, by the names it is kept under.")
    account: str | None = Field(
        description="By the name the service gives it: a handle, or a phone by its last four "
        "digits. Null where it has none or it is not known.")
    bound: bool = Field(
        description="Whether it is known which account it was, also after it was disconnected: "
        "only that one is taken back here.")
    state: Standing = Field(
        description="`waiting` for somebody to say that the account is meant. `connecting` while "
        "it is being tried, and for minutes after a start or a change while it has not answered. "
        "`not_working` where it is down since. `needs_you` where the service turned the account "
        "away. `unwatched` where the host's file holds the key and nothing asks the service how it "
        "is: no fault, and no claim that it works. `unknown` where `health_part` can't tell now.")
    since: datetime | None
    reason: FaultReason | None = Field(
        description="Why it is `not_working` or `needs_you`, and `not_asked` where it is "
        "`unknown` because Nora has asked nothing there since she started or was given another "
        "key: the same that `system/health` says of `health_part`. Null where that does not say, "
        "and else.")
    health_part: str | None = Field(
        description="The part of `system/health` that tells of it. `model` is on the provider of "
        "the model that answers people, and on none where that one is not listed here, such as "
        "one on Bedrock. Null where no part does.")
    last_written_at: datetime | None = Field(
        description="When anybody but Nora last wrote in a group there, never in private.")
    credential: CredentialInUse | None = Field(description="Null while there is none.")
    used: bool = Field(
        description="Whether her settings have her use it now. One that is not used can be given "
        "a key first, and then be chosen.")
    at_host: bool = Field(
        description="Whether the host's file holds the credential. It works, and is changed "
        "there.")
    offers: list[Offer] = Field(description="What the caller can do with it now.")
    being_tried: bool = Field(
        description="Whether something that was given for it is being tried or waits for somebody "
        "to say that its account is meant. Until that ended nothing else can be given.")
    trying: str | None = Field(
        description="The id of the operation that is making it now, for "
        "`GET management/operations/{id}`. Null also where the caller neither asked for it nor "
        "can do anything with it.")
    revision: str = Field(
        description="Another value for each change, which an operation names back.")


@dataclass(frozen=True)
class Connections:
    """The services this Nora knows, and the reads of how each stands."""

    #: By the settings of Nora's last start, None where it did not say them.
    services: Callable[[Stored | None], Sequence[KnownService]]
    policy: Policy
    health: RecordedHealth
    messages: SetupReads
    reads: SqlConnections
    names: PersonNames
    clock: Callable[[], datetime] = now_utc

    async def known(self) -> Sequence[KnownService]:
        """The services as the running Nora uses them."""
        return self._used_by(await self.messages.running())

    def _used_by(self, running: Running | None) -> Sequence[KnownService]:
        return self.services(None if running is None else running.settings)

    async def items(
        self, at: datetime, *, person: str | None, everything: bool,
    ) -> list[OutsideConnection]:
        """How each stands, with what `person`, who holds `everything` or less, may do."""
        running, facts = await self.messages.running(), await self.reads.connection_facts()
        services = self._used_by(running)
        recorded = {part.id: part for part in self.health.parts}
        states = await self.health.stands_since(
            [recorded[s.part] for s in services if s.part in recorded], at)
        rooms: dict[str, set[str]] = {}
        for room in self.policy.rooms():
            rooms.setdefault(room.platform, set()).update(room.ids)
        written = await self.messages.last_messages(
            {platform: frozenset(ids) for platform, ids in rooms.items()})
        people = await who_did(
            (f.given.person_id for f in facts.values() if f.given is not None), self.names)
        found = []
        for service in services:
            fact = facts.get(service.id, ConnectionFacts())
            state, since, reason = _standing(
                fact, *states.get(service.part or "", (None, None)), at=at,
                started=None if running is None else running.started_at)
            found.append(OutsideConnection(
                id=service.id, kind=service.use, name=service.name, way=service.way,
                asks=list(service.asks), account=fact.account_name,
                bound=service.names_account and fact.had_account,
                being_tried=fact.attempt is not None,
                state=state, since=since, reason=reason,
                health_part=service.part if service.part in recorded else None,
                used=service.enabled, at_host=fact.at_host,
                last_written_at=_at(written.get(service.id)) if service.use == "chat" else None,
                credential=_credential(fact, people),
                offers=[*offers_of(
                    service, fact, everything=everything, seals=self.reads.seals),
                    *_by_phone(service, state, fact, everything=everything)],
                trying=None if (attempt := open_attempt_for(
                    service, fact, person=person, everything=everything)) is None else attempt.id,
                revision=revision_of(fact)))
        return found


def door_connections(
    cfg: Config, engine: AsyncEngine, policy: Policy, health: RecordedHealth, names: PersonNames,
) -> Connections:
    """The connections as either door tells and takes them. It holds the public half of a key
    alone; without it, everything still runs and nothing can be given."""
    sealing = None
    if cfg.custody.on:
        try:
            sealing = CredentialDoor(engine, instance=cfg.custody.instance,
                                     key=PublicHalf.parse(cfg.custody.public_key))
        except MasterKeyError as exc:
            log.error("no credential can be given: %s", exc)
    return Connections(
        lambda ran: known_services(as_started(cfg, ran)), policy, health, SqlSetupReads(engine),
        SqlConnections(engine, sealing=sealing), names)


def _at(ms: int | None) -> datetime | None:
    return None if ms is None else datetime.fromtimestamp(ms / 1000, UTC)


def _credential(
    fact: ConnectionFacts, people: Mapping[str | None, PersonRef],
) -> CredentialInUse | None:
    if fact.at_host:
        return CredentialInUse(since=None, by=None)
    if fact.given is None:
        return None
    return CredentialInUse(since=fact.given.since, by=people.get(fact.given.person_id))


def _standing(
    fact: ConnectionFacts, now: PartNow | None, since: datetime | None, *, at: datetime,
    started: datetime | None,
) -> tuple[Standing, datetime | None, FaultReason | None]:
    """How it stands, since when and why; `started` is when Nora did."""
    if fact.given is None and not fact.at_host:
        if fact.attempt is None:
            return "not_set_up", None, None
        waiting = fact.attempt.state == "answered"
        return ("waiting" if waiting else "connecting"), fact.attempt.asked_at, None
    if fact.paused:
        return "paused", fact.changed_at, None
    if now is None or now.reason == "no_model":  # that none is chosen is no word on the provider
        # It was tried when it was given, and nothing watches it since; at the host nobody tried.
        return ("unwatched", None, None) if fact.given is None else (
            "connected", fact.given.since, None)
    if now.state in ("ok", "degraded"):
        return "connected", since, None
    given = None if fact.given is None else fact.given.since
    if given is not None and at - given < _COMES and (
            now.reason == "not_asked" or since is None or since < given):
        return "connecting", given, None  # what is recorded is of the key before it
    if now.reason in ("signed_out", "refused"):
        return "needs_you", since, now.reason
    if now.reason == "not_asked":
        return "unknown", None, now.reason
    begun = max((one for one in (started, fact.changed_at, given) if one is not None),
                default=None)
    if begun is not None and at - begun < _COMES:
        return "connecting", begun, None
    return ("not_working", since, now.reason) if now.state == "unavailable" else (
        "unknown", None, None)


def revision_of(fact: ConnectionFacts) -> str:
    """What is told of the last change of one, which is not that operation's own id: it may be of
    an attempt that is not the reader's."""
    return fact.revision if fact.revision == NEVER else hashlib.sha256(
        fact.revision.encode()).hexdigest()[:32]


def _is_first(service: KnownService, fact: ConnectionFacts) -> bool:
    """Whether an account given now would be its first, which takes every management action."""
    return service.names_account and fact.account_key is None


def open_attempt_for(
    service: KnownService, fact: ConnectionFacts, *, person: str | None, everything: bool,
) -> Attempt | None:
    """What is being tried, for `person` who asked for it, or who may go on with it or leave it.
    One that nobody went on with in time is only theirs who asked."""
    attempt = fact.attempt
    if attempt is None or (person is not None and attempt.person_id == person):
        return attempt
    return attempt if not attempt.lapsed and (everything or not _is_first(service, fact)) else None


def offers_of(
    service: KnownService, fact: ConnectionFacts, *, everything: bool, seals: bool,
) -> list[Offer]:
    """What somebody who may manage credentials, or who holds `everything`, can do with it now."""
    if not service.connects or fact.at_host or not seals:
        return []
    first = _is_first(service, fact)
    give: Offer = "connect" if fact.given is None else "replace"
    # One is tried at a time.
    offers: list[Offer] = [give] if fact.attempt is None and (everything or not first) else []
    if fact.given is not None:
        offers += ["resume" if fact.paused else "pause", "disconnect"]
    return offers


def _by_phone(
    service: KnownService, state: Standing, fact: ConnectionFacts, *, everything: bool,
) -> list[Offer]:
    """To link the phone that was there before, or a first one. Its code has its own operation."""
    first = everything and state == "not_set_up" and not fact.had_account
    return ["relink"] if service.relinks and (state == "needs_you" or first) else []


def connections_route(
    connections: Connections, *, who: WhoConnects,
    callers: frozenset[CallerKind] = PEOPLE_ALONE,
) -> CollectionRoute[OutsideConnection]:
    """Declare `management` `connections`. Anybody who may not manage credentials is answered as
    if there were none."""

    async def _list(request: ReadRequest) -> Read[Page[OutsideConnection]]:
        async def _items(held: Held) -> Page[OutsideConnection] | None:
            items = await connections.items(
                connections.clock(), person=asker(request.caller),
                everything=held == "everything")
            return Page(items=tuple(items), order="declared") if items else None

        return await read_of_held(request, _SOURCE, _items, by_management=who,
                                  clock=connections.clock, log=log)

    return CollectionRoute(
        contract=ContractName.MANAGEMENT, collection="connections", stable_name="connections",
        summary="Tell what Nora is connected to outside and how each stands.",
        item_type=OutsideConnection, callers=callers, list_handler=_list,
        description="Every outside service this release knows that Nora uses or could use, in one "
        "page, for whoever may manage credentials on the instance, and nothing found for anybody "
        "else. No credential and no part of one is in it.")
