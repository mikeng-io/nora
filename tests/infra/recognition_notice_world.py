"""The rooms, people and bridge the recognition notice's tests share: real Postgres, either
identity mode, and a bridge double that keeps the real action ledger."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.access import IdentityAccess
from nora.app.recognition_notice import RecognitionNotifier, notice_text
from nora.doctrine.loader import DoctrineStore
from nora.domain.access_contract import Action, Effect, Identity, Statement, authored
from nora.domain.identity import Identifier
from nora.domain.managed import AccountState, ManagedAccount, ManagedPerson, PersonLifecycle
from nora.domain.management import Scope, ScopeKind
from nora.domain.ports import SendResult
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.recognition_notice import SqlRecognitionNotice
from nora.infra.sql.schema import MESSAGES, RECOGNITION_NOTICE
from nora.obs.metrics import Metrics
from nora.people.app.managed_authority import AuthorityService
from nora.persons import load_persons
from nora.policy import Conversation, Policy
from nora.testing import FakeRosterSource
from nora.testing.fakes import FakeAdapter
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeIdentityRegistry, FakeTopologySource
from nora.testing.statement_record import FakeStatementRecord
from tests.test_doctrine_loader import write

UNIT, ELSEWHERE = "unit-notice-1", "unit-notice-2"
HOME, SIDE, AWAY = "room-notice-home", "room-notice-side", "room-notice-away"
#: Listed in both modes; `MUTE` lets people view and nobody speak, which only grants can say.
MUTE = "room-notice-mute"
ADA, BEN, CLEO = "notice-ada", "notice-ben", "notice-cleo"
ADA_FORMER = "notice-ada-old"
PEOPLE = (ADA, BEN, CLEO)
QUIET, DAY = timedelta(minutes=10), timedelta(days=1)
TEXT = notice_text(language="en", portal_url="https://portal.example")


def account(person: str) -> frozenset[str]:
    return frozenset({f"account-{person}"})


class Clock:
    # Days behind the real clock, which stamps outbound rows, so moving on never passes it.
    def __init__(self) -> None:
        self.now = datetime.now(UTC) - timedelta(days=9)

    def __call__(self) -> datetime:
        return self.now

    def pass_time(self, by: timedelta) -> datetime:
        self.now += by
        return self.now


class BridgeDouble(FakeAdapter):
    """A bridged platform whose next send ends as `fate` says, on the real ledger table."""

    action_owner = None

    def __init__(self, engine: AsyncEngine, clock: Clock) -> None:
        super().__init__()
        self._store, self._engine, self._clock = SqlBridgeStore(engine), engine, clock
        self.fate = "confirmed"
        self.while_sending: Any = None
        self._row = ""

    def bind_owner(self, owner: Any) -> BridgeDouble:
        self._row = owner.id
        return self

    async def ledger(self, state: str) -> None:
        async with self._engine.begin() as conn:
            await self._store.action_state(
                conn, f"{self._row}:send:0", state,
                platform_ms=int(self._clock().timestamp() * 1000))

    async def send(self, target: Any, text: str, **_: Any) -> SendResult:
        self.sent.append((target, text))
        if self.while_sending is not None:
            self.while_sending()
        if self.fate == "unreached":
            return SendResult(ok=False, uncertain=True)
        async with self._engine.begin() as conn:
            await self._store.reserve_action(
                conn, action_id=f"{self._row}:send:0", platform="signal", account_key="nora",
                owner_kind="live_invocation", owner_id=self._row, owner_generation=None,
                op="send", request={"text": text}, message_id=int(self._row))
        if self.fate == "died":
            raise asyncio.CancelledError
        if self.fate == "lost":
            return SendResult(ok=False, uncertain=True)
        await self.ledger(self.fate)
        if self.fate == "rejected":
            return SendResult(ok=False)
        return SendResult(ok=True, timestamp=int(self._clock().timestamp() * 1000))


class World:
    """One notifier over the shared rooms. `groups` is who is in each room now."""

    def __init__(self, engine: AsyncEngine, tmp_path: Path) -> None:
        self.engine, self.clock = engine, Clock()
        self.notices = SqlRecognitionNotice(engine)
        self.adapter = BridgeDouble(engine, self.clock)
        self.rosters = FakeRosterSource(groups={HOME: (account(ADA), account(BEN))})
        self.live = True
        self.grants = FakeGrantStore()
        self.policy = Policy(tuple(
            Conversation("signal", frozenset({room}), frozenset(PEOPLE), primary_id=room,
                         unit=unit, home_room=room == HOME, proactive=True)
            for room, unit in ((AWAY, ELSEWHERE), (HOME, UNIT), (MUTE, UNIT), (SIDE, UNIT))))
        doctrine = tmp_path / "doctrine"
        doctrine.mkdir()
        write(doctrine, "constraints.md", name="guardrails", order=40, body="# Guardrails\nKind.")
        self._doctrine = DoctrineStore(
            doctrine, canary="CANARY-1", display_name="Nora", metrics=Metrics())
        self.access: IdentityAccess
        self.notifier: RecognitionNotifier

    def use_files(self, tmp_path: Path) -> None:
        identity = tmp_path / "identity.toml"
        identity.write_text("\n".join(
            f'[persons.{p}]\nname = "{p}"\n'
            + (f'former_person_ids = ["{ADA_FORMER}"]\n' if p == ADA else "")
            + f'[[persons.{p}.signal]]\nuuid = "account-{p}"\n' for p in PEOPLE))
        self.access = IdentityAccess.for_files(load_persons(identity), self.policy)

    async def use_managed(self) -> None:
        bindings, statements = FakeBindingStore(), FakeStatementRecord()
        rooms = {HOME: UNIT, SIDE: UNIT, MUTE: UNIT, AWAY: ELSEWHERE}
        topology = FakeTopologySource(
            rooms={f"signal/{room}": (unit, False) for room, unit in rooms.items()},
            units={UNIT: "workspace-notice", ELSEWHERE: "workspace-notice"},
            workspaces={"workspace-notice"})
        for person in PEOPLE:
            await bindings.register(
                person=ManagedPerson(person, PersonLifecycle.ACTIVE, person),
                account=ManagedAccount(
                    str(uuid4()), person, "signal",
                    frozenset({Identifier("signal", "uuid", f"account-{person}")}),
                    AccountState.BOUND),
                membership=None)
            for room in rooms:
                address = await topology.address_of(Scope(ScopeKind.ROOM, f"signal/{room}"))
                assert address is not None
                actions = (Action.VIEW,) if room == MUTE else (Action.VIEW, Action.SPEAK)
                await statements.change(
                    add=[Statement(Identity(person), a, address, Effect.ALLOW, authored())
                         for a in actions],
                    operation_id=f"{person}-{room}")
        await bindings.add_alias(former_id=ADA_FORMER, person_id=ADA)
        authority = AuthorityService(bindings, statements, self.grants, topology)
        await authority.publish()
        self.access = IdentityAccess(bindings=bindings, authority=authority, topology=topology,
                                     registry=FakeIdentityRegistry())

    def restart(self) -> None:
        """A new process: nothing kept in memory."""
        self.notifier = RecognitionNotifier(
            notices=self.notices, access=self.access, policy=self.policy,
            rosters={"signal": self.rosters}, adapters={"signal": self.adapter},
            is_live=lambda _platform: self.live, records=SqlRecordStore(self.engine),
            doctrine_store=self._doctrine, canary="CANARY-1", metrics=Metrics(),
            content_checks=True, text=TEXT, quiet=QUIET, clock=self.clock)

    def put(self, room: str, *people: str) -> None:
        self.rosters.groups[room] = tuple(account(p) for p in people)

    async def tick(self, after: timedelta = timedelta(0)) -> datetime:
        at = self.clock.pass_time(after)
        await self.notifier.tick()
        return at

    async def noticed(self) -> datetime:
        """See the untold people, then let the quiet time pass."""
        await self.tick()
        return await self.tick(QUIET)

    def rooms_sent(self) -> list[str]:
        return [target.conversation_id for target, _ in self.adapter.sent]

    async def told(self, *people: str) -> dict[str, Mapping[str, datetime]]:
        return {p: dict(await self.notices.told((p,))) for p in people}

    async def told_in(self, unit: str = UNIT) -> set[str]:
        return {p for p, units in (await self.told(*PEOPLE)).items() if unit in units}

    async def attempts(self) -> list[Any]:
        async with self.engine.connect() as conn:
            return list((await conn.execute(sa.select(RECOGNITION_NOTICE).order_by(
                RECOGNITION_NOTICE.c.read_at))).all())

    async def nora_lines(self) -> list[Any]:
        async with self.engine.connect() as conn:
            return list((await conn.execute(sa.select(MESSAGES).where(
                MESSAGES.c.is_nora == 1).order_by(MESSAGES.c.id))).all())
