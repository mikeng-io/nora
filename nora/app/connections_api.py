"""Route declaration for `management` `connections`: what Nora is connected to outside and how each
stands, for whoever may manage credentials (docs/design/system/connections.md). No value and no
part of one is in any answer."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from nora.app.known_services import known_services
from nora.app.setup_api import PersonNames, SetupReads
from nora.app.status_api import ByManagement, RecordedHealth, refused_to_manage
from nora.domain.access_contract import MANAGEMENT_ACTIONS, Action
from nora.domain.api import (
    Caller,
    CallerKind,
    ContractName,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
)
from nora.domain.connections import KnownService, Offer, ServiceUse, Standing, Way
from nora.domain.credentials import MasterKeyError
from nora.domain.managed import OutcomeStatus
from nora.domain.source_health import PartNow
from nora.infra.credentials import PublicHalf
from nora.infra.sql.connections import Attempt, ConnectionFacts, SqlConnections
from nora.infra.sql.credentials import CredentialDoor
from nora.infra.sql.setup_reads import SqlSetupReads
from nora.people import Reach
from nora.policy import Policy
from nora.web.v1 import CollectionRoute, PersonRef

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from nora.config import Config

log = logging.getLogger("nora.app.connections_api")

_SOURCE = "management.connections"


def manages_credentials(reach: Reach) -> bool:
    """Whether they may manage the credentials of this instance, which is held at the top alone."""
    return any(item.kind == "instance" and Action.MANAGE_CREDENTIALS in item.actions
               for item in reach.resources)


def manages_everything(reach: Reach) -> bool:
    """Whether they hold every management action on the instance."""
    return any(item.kind == "instance" and set(item.actions) >= MANAGEMENT_ACTIONS
               for item in reach.resources)


@dataclass(frozen=True)
class WhoConnects:
    """Who may manage credentials, and who may also choose a first account."""

    credentials: ByManagement
    everything: ByManagement


class CredentialInUse(BaseModel):
    """That there is one. Nothing tells what it is, or a part of it."""

    since: datetime | None = Field(
        description="Since when it is in use. Null where the host's file holds it.")
    by: PersonRef | None = Field(description="Null where the host's file holds it.")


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
        "it has not answered. `needs_you` where the service turned the account away. `unknown` "
        "where nothing tells.")
    since: datetime | None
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


def _now_utc() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Connections:
    """The services this Nora knows, and the reads of how each stands."""

    services: Sequence[KnownService]
    policy: Policy
    health: RecordedHealth
    messages: SetupReads
    reads: SqlConnections
    names: PersonNames
    clock: Callable[[], datetime] = _now_utc

    async def items(
        self, at: datetime, *, person: str | None, everything: bool,
    ) -> list[OutsideConnection]:
        """How each stands, with what `person`, who holds `everything` or less, may do."""
        facts = await self.reads.connection_facts()
        recorded = {part.id: part for part in self.health.parts}
        states = await self.health.stands_since(
            [recorded[s.part] for s in self.services if s.part in recorded], at)
        rooms: dict[str, set[str]] = {}
        for room in self.policy.rooms():
            rooms.setdefault(room.platform, set()).update(room.ids)
        written = await self.messages.last_messages(
            {platform: frozenset(ids) for platform, ids in rooms.items()})
        names = await self.names(frozenset(
            f.given.person_id for f in facts.values()
            if f.given is not None and f.given.person_id is not None))
        found = []
        for service in self.services:
            fact = facts.get(service.id, ConnectionFacts())
            state, since = _standing(
                fact, *states.get(service.part or "", (None, None)))
            found.append(OutsideConnection(
                id=service.id, kind=service.use, name=service.name, way=service.way,
                asks=list(service.asks), account=fact.account_name,
                bound=service.names_account and (
                    fact.at_host or fact.account_key is not None),
                being_tried=fact.attempt is not None,
                state=state, since=since, used=service.enabled, at_host=fact.at_host,
                last_written_at=_at(written.get(service.id)) if service.use == "chat" else None,
                credential=_credential(fact, names),
                offers=offers_of(
                    service, fact, everything=everything, seals=self.reads.seals),
                trying=None if (attempt := open_attempt_for(
                    service, fact, person=person, everything=everything)) is None else attempt.id,
                revision=fact.revision))
        return found


def door_connections(
    cfg: Config, engine: AsyncEngine, policy: Policy, health: RecordedHealth, names: PersonNames,
) -> Connections:
    """The connections as the public door tells and takes them. It holds the public half of a key
    alone; without it, everything still runs and nothing can be given."""
    sealing = None
    if cfg.custody.on:
        try:
            sealing = CredentialDoor(engine, instance=cfg.custody.instance,
                                     key=PublicHalf.parse(cfg.custody.public_key))
        except MasterKeyError as exc:
            log.error("no credential can be given: %s", exc)
    return Connections(known_services(cfg), policy, health, SqlSetupReads(engine),
                       SqlConnections(engine, sealing=sealing), names)


def _at(ms: int | None) -> datetime | None:
    return None if ms is None else datetime.fromtimestamp(ms / 1000, UTC)


def _credential(fact: ConnectionFacts, names: Mapping[str, str]) -> CredentialInUse | None:
    if fact.at_host:
        return CredentialInUse(since=None, by=None)
    if fact.given is None:
        return None
    person = fact.given.person_id
    return CredentialInUse(since=fact.given.since, by=None if person is None else PersonRef(
        id=person, name=names.get(person)))


def _standing(
    fact: ConnectionFacts, now: PartNow | None, since: datetime | None,
) -> tuple[Standing, datetime | None]:
    if fact.given is None and not fact.at_host:
        if fact.attempt is None:
            return "not_set_up", None
        waiting = fact.attempt.state == "answered"
        return ("waiting" if waiting else "connecting"), fact.attempt.asked_at
    if fact.paused:
        return "paused", fact.changed_at
    if now is None:
        # It was tried when it was given, and nothing watches it since; at the host nobody tried.
        return ("unknown", None) if fact.given is None else ("connected", fact.given.since)
    if now.state in ("ok", "degraded"):
        return "connected", since
    if now.state == "unavailable":
        turned_away = now.reason in ("signed_out", "refused")
        return ("needs_you" if turned_away else "connecting"), since
    return "unknown", None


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


def connections_route(
    connections: Connections, *, who: WhoConnects,
) -> CollectionRoute[OutsideConnection]:
    """Declare `management` `connections`. Anybody who may not manage credentials is answered as
    if there were none."""

    async def _found(caller: Caller, at: datetime) -> list[OutsideConnection] | None:
        everything = await refused_to_manage(caller, who.everything) is None

        async def _read(theirs: bool) -> list[OutsideConnection]:
            return await connections.items(
                at, person=caller.person_id, everything=everything) if theirs else []

        outcome, items = await who.credentials(caller, _read)
        return items if outcome.status is OutcomeStatus.COMPLETE else None

    async def _list(request: ReadRequest) -> Read[Page[OutsideConnection]]:
        observed_at, scope = connections.clock(), Scope(kind=ScopeKind.SELF)
        try:
            items = await _found(request.caller, observed_at)
        except Exception as exc:  # noqa: BLE001 — fail closed; the error's text may quote a row
            log.error("connections unavailable: %s", type(exc).__name__)
            items = None
        if items is None:
            return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=observed_at,
                        source=_SOURCE, scope=scope, failed_sources=(_SOURCE,), complete=False)
        return Read(
            outcome=ReadOutcome.OK if items else ReadOutcome.NOTHING_FOUND,
            payload=Page(items=tuple(items), order="declared") if items else None,
            observed_at=observed_at, source=_SOURCE, scope=scope)

    return CollectionRoute(
        contract=ContractName.MANAGEMENT, collection="connections", stable_name="connections",
        summary="Tell what Nora is connected to outside and how each stands.",
        item_type=OutsideConnection, callers=frozenset({CallerKind.PERSON}), list_handler=_list,
        description="Every outside service this release knows that Nora uses or could use, in one "
        "page, for whoever may manage credentials on the instance, and nothing found for anybody "
        "else. No credential and no part of one is in it.")
