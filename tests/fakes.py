"""Offline test doubles shared across the suite. Grows as the plan progresses."""

from __future__ import annotations

import asyncio
import base64
import copy
import heapq
import json
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import discord
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from nora.agent.before_sending import BeforeSending
from nora.agent.room import Room
from nora.app.otp import OtpService
from nora.domain.clearance import Clearance, for_nobody
from nora.domain.managed import (
    ManagedAccount,
    ManagedError,
    ManagedPerson,
    OperationRecord,
    Outcome,
    OutcomeStatus,
    complete,
    denied,
    unavailable,
)
from nora.domain.models import ConversationTarget, NormalizedMessage
from nora.domain.ports import (
    AdapterHealth,
    PlatformIdentity,
    SendResult,
)
from nora.people.app.managed_admission_identity import AdmissionIdentity
from nora.people.app.managed_admission_probe import AdmissionFacts
from nora.testing.managed import FakeBindingStore


def answering(answer: Callable[..., Any]) -> Callable[..., Awaitable[Any]]:
    """A plain answer behind the awaited question a service asks about a person or a room."""
    async def asked(*question: Any) -> Any:
        return answer(*question)

    return asked


def signed_discord_note(
    key: Ed25519PrivateKey, *, application_id: str, user_id: str, created_at: int, **said: Any,
) -> dict[str, str]:
    """What Discord puts on a request it passes to an app, signed with a key a test made."""
    payload = json.dumps({
        "application_id": application_id, "user_id": user_id, "channel_id": "1",
        "is_developer": False, "created_at": created_at, "expires_at": created_at + 43200,
        **said}).encode()
    return {"payload": base64.b64encode(payload).decode(),
            "signature": base64.b64encode(key.sign(payload)).decode(),
            "timestamp": str(created_at)}


class SinkSender:
    """A PlatformAdapter that records sends instead of performing them (spec E.3)."""

    platform = "signal"

    def __init__(
        self, *, succeed: bool = True, account: str = "+00000000000",
        timestamp: int | None = None,
    ) -> None:
        self.sent: list[tuple[ConversationTarget, str]] = []
        self.sent_mentions: list[tuple] = []
        self.sent_styles: list[tuple] = []
        self.sent_attachments: list[tuple] = []
        self.events: list[dict] = []
        self._succeed = succeed
        self._account = account
        # The durable owner a `bind_owner` copy carries — `Deliverer` reads
        # `action_owner` on the adapter, exactly like `BridgeAdapter`.
        self._action_owner: Any = None
        # One entry per `send`: the owner that send was signed under (None
        # on the unbound adapter itself).
        self.sent_owners: list[Any] = []
        # The platform's OWN sent-timestamp, which real signal-cli returns and
        # a reply's `quote.id` points at. `None` — the default
        # — is the shape of a daemon that answered without one.
        self._timestamp = timestamp

    async def listen(self, on_event: Callable[[dict], Awaitable[None]]) -> None:
        for event in self.events:
            await on_event(event)

    async def parse(self, raw_event: dict) -> NormalizedMessage | None:
        from nora.platform.signal.parser import parse_event

        return parse_event(raw_event, own_account="+00000000000")

    async def resolve_identity(self) -> PlatformIdentity:
        return PlatformIdentity(platform=self.platform, primary=self._account)

    async def send(
        self, target: ConversationTarget, text: str,
        mentions: tuple = (), styles: tuple = (), preview: object | None = None,
        attachments: tuple = (),
        quote: object | None = None,
    ) -> SendResult:
        """Accepts (and records) the port's decoration parameters.

        Not optional politeness: `Deliverer` passes all three on EVERY send, so
        a double that did not accept them would `TypeError` on a plain message —
        which is the point of the port having grown them rather than the
        `Deliverer` passing them conditionally. Recorded rather than dropped so
        an integration test can assert an @-mention or a bold range actually
        reached the transport, not merely that the composer built one.
        """
        self.sent.append((target, text))
        self.sent_mentions.append(tuple(mentions))
        self.sent_styles.append(tuple(styles))
        self.sent_attachments.append(tuple(attachments))
        self.sent_owners.append(self._action_owner)
        return SendResult(ok=self._succeed, timestamp=self._timestamp)

    async def health(self) -> AdapterHealth:
        return AdapterHealth(platform=self.platform, connected=True, last_event_age_seconds=0.0)

    @property
    def action_owner(self) -> Any:
        """The bound durable owner, or None when unbound — `BridgeAdapter`'s
        property mirrored so `Deliverer` treats a bound copy identically."""
        return self._action_owner

    def bind_owner(self, owner: Any) -> SinkSender:
        """A facade carrying the durable owner into its sends. The recorded
        `sent` lists are the endpoint-equivalent: shared with the parent,
        like `BridgeAdapter` shares the bridge endpoint."""
        clone = copy.copy(self)
        clone._action_owner = owner
        return clone

    @property
    def texts(self) -> list[str]:
        return [text for _, text in self.sent]


class RequestThenSend(OtpService):
    """A code request, then one tick of the sender, as the process holding the platform runs it:
    the caller sees the code arrive after its answer."""

    async def request(self, **kwargs: Any) -> str:
        challenge = await super().request(**kwargs)
        await self.send_waiting()
        return challenge


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


async def nobody_is_linked(_unit: str) -> tuple[Any, ...]:
    """`IdentityAccess.acquaintance_links` of a graph that knows no acquaintance who joined."""
    return ()


async def settle(rounds: int = 60) -> None:
    """Let every ready task run until the loop has nothing left to do at this instant."""
    for _ in range(rounds):
        await asyncio.sleep(0)


class ManualClock:
    """A `nora.web.v1.changes.Clock` moved only by `advance_to`; sleepers wake in deadline order."""

    def __init__(self, start: float = 0.0) -> None:
        self.t = start
        self._sleepers: list[tuple[float, int, asyncio.Future[None]]] = []
        self._order = 0

    def time(self) -> float:
        return self.t

    async def sleep_until(self, when: float) -> None:
        if when <= self.t:
            await asyncio.sleep(0)
            return
        waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        heapq.heappush(self._sleepers, (when, self._order, waiter))
        self._order += 1
        await waiter

    async def advance_to(self, when: float) -> None:
        """Wake each sleeper due by `when` at its own instant; the loop settles after each."""
        await settle()
        while self._sleepers and self._sleepers[0][0] <= when:
            at, _, waiter = heapq.heappop(self._sleepers)
            if waiter.done():
                continue
            self.t = at
            waiter.set_result(None)
            await settle()
        self.t = max(self.t, when)
        await settle()


class StaticTranscriptGraph:
    """A graph-retrieval double returning one hit under the canonical self-name."""

    async def transcript_history(self, room, conversation_id, scope, now, words, *, self_name):
        return {
            "status": "ok", "coverage": "complete", "match_count": 1,
            "said_by": [{"who": self_name, "line": "I checked the venue"}],
        }


class FixedModelSource:
    """A `nora.agent.factory.ModelSource` stand-in that hands out ONE given model.

    For the tests that drive the REAL Strands loop against a stub `Model` — the
    turn-ending probe, the stop-reason probe, the scripted-agent fidelity probe
    — where the model is the instrument being read and there is exactly one
    turn, so per-tag freshness is not the property under test.

    **Deliberately the same object every time, and that is not the
    answers-everything-the-same trap**: the property this class does NOT hold
    is the subject of its own probe file, `tests/test_model_per_tag.py`, which
    uses a source that builds a fresh model per `create()` and asserts on what
    each tag's model call actually saw. Reach for this one only when a test
    wants a single model it can inspect afterwards.
    """

    def __init__(self, model: object) -> None:
        self._model = model
        self.creates = 0

    def create(self) -> object:
        self.creates += 1
        return self._model


def dreamer_runtime_for(
    *, models: Any, retry: Any, metrics: Any,
) -> Any:
    """A minimal `DreamerRuntime` for tests that drive a session-shaped
    adaptor's model call through the real `run_agent` route — the boundary
    tests patched out (`factory.create_dream_agent`/`invoke`) or drove with a
    stub model before the sibling `LiveCognitionAgentRunner` was removed
    (node 30)."""
    from nora.agent.dreamer import DreamerRuntime

    class _Tools:
        def read_only(self) -> frozenset[str]:
            return frozenset()

        def tool_param_names(self) -> dict[str, frozenset[str]]:
            return {}

    return DreamerRuntime(
        models=models, tools=_Tools(), retry=retry, metrics=metrics,
    )


class FakeAdmissionProbe:
    """The `AdmissionProbe` seam over a `FakeBindingStore` — exposes the
    rows the port reads hide (holds, journals, revoked accounts, suspended
    people) and models the two durable publication transactions: a failure
    inside `publish_held_person` or `complete_import` leaves nothing
    behind, exactly like the SQL rollback. `fail_hold`/`fail_finish`
    inject those pre-commit failures."""

    def __init__(
        self, store: FakeBindingStore, statements: Any = None
    ) -> None:
        self._store = store
        self._statements = statements
        self.fail_hold = False
        self.fail_finish = False

    async def facts(self) -> AdmissionFacts:
        from nora.domain.access_contract import statement_row

        store = self._store
        held_statements = frozenset(map(
            statement_row, self._statements.statements if self._statements is not None else ()))
        return AdmissionFacts(
            persons=frozenset(
                (p.person_id, p.lifecycle.value, p.kratos_identity_id is not None)
                for p in store.people.values()
            ),
            accounts=frozenset(
                (a.account_id, a.person_id, a.state.value)
                for a in store.accounts.values()
            ),
            identifiers=frozenset(
                (i.platform, i.kind, i.value) for i in store.owners
            ),
            aliases=frozenset(store.aliases.items()),
            memberships=frozenset(
                (pid, scope.kind.value, scope.id, m.state.value)
                for (pid, scope), m in store.memberships.items()
            ),
            supports=frozenset(
                (pid, scope.kind.value, scope.id, source)
                for (pid, scope), sources in store.supports.items()
                for source in sources
            ),
            operations=frozenset(
                (r.operation_id, r.kind, r.state.value)
                for r in store.operations.values()
            ),
            holds=frozenset(store.identity_holds),
            link_rows=0,
            scoped_names=len(store.scoped_names),
            statements=held_statements,
        )

    async def publish_held_person(
        self, *, person: ManagedPerson, accounts: tuple[ManagedAccount, ...],
        operation_id: str, social: bool,
    ) -> Outcome:
        store = self._store
        store._up()
        if not operation_id.strip():
            raise ManagedError("an identity hold requires an owning operation")
        # One durable commit, modelled: the store writes land on snapshots
        # and any failure — a foreign claim or the injected hold outage —
        # restores them, so no part of the person survives a failed commit.
        saved = (dict(store.people), dict(store.accounts), dict(store.owners), dict(store.social))
        try:
            if person.person_id not in store.people:
                store.social.setdefault(person.person_id, social)
            if not accounts:
                store.people.setdefault(person.person_id, person)
            for account in accounts:
                outcome = await store.register(person=person, account=account)
                if outcome.status is not OutcomeStatus.COMPLETE:
                    raise ManagedError(outcome.detail)
            if self.fail_hold:
                raise RuntimeError("injected hold failure")
        except Exception:
            store.people, store.accounts, store.owners, store.social = saved
            raise
        store.identity_holds.add((person.person_id, operation_id))
        return complete()

    async def complete_import(
        self, record: OperationRecord, *, person_ids: tuple[str, ...]
    ) -> Outcome:
        store = self._store
        store._up()
        stored = store.operations.get(record.operation_id)
        if stored is None:
            return denied("absent-operation")
        if stored.kind != record.kind or stored.snapshot != record.snapshot:
            return denied("effect-conflict")
        if self.fail_finish:
            raise RuntimeError("injected finish failure")
        store.operations[record.operation_id] = record
        store.identity_holds -= {
            (pid, record.operation_id) for pid in person_ids
        }
        return complete()


class FakeAdmissionKratos:
    """The `AdmissionKratos` seam over the same record shape
    `FakeIdentityRegistry` keeps — one identity per `external_id`, the
    create carrying its owner marker into `metadata_admin`, `down` the
    outage. Pass a `FakeIdentityRegistry.identities` dict to share one
    Kratos world; the records stay readable by both fakes."""

    def __init__(
        self, identities: dict[str, dict[str, Any]] | None = None
    ) -> None:
        self.identities = identities if identities is not None else {}
        self.down = False

    @staticmethod
    def _view(external_id: str, record: dict[str, Any]) -> AdmissionIdentity:
        return AdmissionIdentity(
            kratos_identity_id=record["id"],
            external_id=external_id,
            state=record["state"],
            traits=dict(record["traits"]),
            metadata_admin=copy.deepcopy(record.get("metadata_admin")),
        )

    async def create(
        self, *, external_id: str, owner: dict[str, Any],
    ) -> tuple[Outcome, AdmissionIdentity | None]:
        if self.down:
            return unavailable("down"), None
        if external_id in self.identities:
            return denied("external-id-conflict"), None
        self.identities[external_id] = {
            "id": f"kratos-admission-{len(self.identities) + 1}",
            "state": "active",
            "traits": {},
            "metadata_admin": copy.deepcopy(owner),
        }
        return complete(), self._view(external_id, self.identities[external_id])

    async def read(
        self, *, external_id: str
    ) -> tuple[Outcome, AdmissionIdentity | None]:
        if self.down:
            return unavailable("down"), None
        record = self.identities.get(external_id)
        if record is None:
            return denied("absent"), None
        return complete(), self._view(external_id, record)


# ---- Discord gateway: a client-shaped object driven through the real listener


class FakeDiscordChannel(discord.abc.Messageable):
    """A guild channel shaped for the cache reads — including
    `discord.abc.Messageable`, which `music_notify._messageable` requires
    of the announce destination (the isinstance is the real code's own
    cross-guild/DM guard)."""

    def __init__(self, channel_id: int, name: str, guild: FakeDiscordGuild,
                 type_value: int) -> None:
        self.id = channel_id
        self.name = name
        self.guild = guild
        self.type = SimpleNamespace(value=type_value)
        self.parent_id = None
        self.members: list = []
        #: Ids of who may not read it; everybody else on the server may.
        self.closed_to: set[int] = set()
        self.send = AsyncMock(return_value=SimpleNamespace(
            id=4242, created_at=datetime.now(UTC)))
        self.typing = AsyncMock()
        self.fetch_message = AsyncMock()

    def permissions_for(self, member: FakeDiscordMember) -> SimpleNamespace:
        return SimpleNamespace(view_channel=member.id not in self.closed_to)


class FakeDiscordMember:
    def __init__(self, member_id: int, *, voice=None) -> None:
        self.id = member_id
        self.name = f"m{member_id}"
        self.display_name = self.name
        self.nick: str | None = None
        self.global_name: str | None = None
        self.bot = False
        self.system = False
        self._roles: tuple[int, ...] = ()
        self.voice = voice
        self.status = "online"
        self.activities: list = []


class FakeDiscordGuild:
    def __init__(self, guild_id: int) -> None:
        self.id = guild_id
        self.channels: list[FakeDiscordChannel] = []
        self.threads: list = []
        self._members: dict[int, FakeDiscordMember] = {}
        self.unavailable = False
        self.chunked = True
        self.default_role = SimpleNamespace(id=guild_id)

    @property
    def text_channels(self) -> list[FakeDiscordChannel]:
        return [c for c in self.channels if c.type.value == 0]

    @property
    def members(self) -> list[FakeDiscordMember]:
        return list(self._members.values())

    def get_member(self, member_id: int):
        return self._members.get(member_id)

    def get_channel(self, channel_id: int):
        return next((c for c in self.channels if c.id == channel_id), None)

    def get_role(self, role_id: int):
        return None

    def add_member(self, member: FakeDiscordMember) -> FakeDiscordMember:
        self._members[member.id] = member
        return member


class FakeDiscordCommands:
    """`discord.Client.http` for the app's global commands. Like Discord, it refuses a list that
    leaves out the Entry Point command it made itself."""

    def __init__(self, commands: list[dict[str, Any]] | None = None) -> None:
        self.commands = commands or []
        self.down = False

    async def get_global_commands(self, application_id: int) -> list[dict[str, Any]]:
        return self.commands

    async def bulk_upsert_global_commands(
        self, application_id: int, payload: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        kept = {c.get("id") for c in payload}
        if self.down or any(c["type"] == 4 and c["id"] not in kept for c in self.commands):
            raise discord.HTTPException(
                SimpleNamespace(status=400, reason="Bad Request"),  # type: ignore[arg-type]
                {"code": 50240, "message": "You cannot remove this app's Entry Point command"})
        self.commands = [
            {"id": str(n), "application_id": str(application_id), "version": "1", **c}
            for n, c in enumerate(payload, 1)
        ]
        return self.commands


class FakeDiscordClient:
    """`discord.Client`'s surface for `DiscordListener`, `CommandTree` and
    the cache reads — `event`/`start`/`is_closed`/`is_ready`/`close`, the
    guild/channel cache and `_connection`/`http` for `CommandTree`."""

    def __init__(self, guilds: list[FakeDiscordGuild]) -> None:
        self.guilds = guilds
        self.user = SimpleNamespace(id=999999999, name="nora-it")
        self._handlers: dict = {}
        self._closed = False
        self._connection = SimpleNamespace(_command_tree=None, _translator=None)
        self.http = FakeDiscordCommands()
        self.application_id = 999999999
        self.started_with: str | None = None

    def event(self, fn):
        self._handlers[fn.__name__] = fn
        return fn

    async def start(self, token: str) -> None:
        self.started_with = token
        await self._handlers["on_ready"]()

    def is_closed(self) -> bool:
        return self._closed

    def is_ready(self) -> bool:
        return not self._closed

    async def close(self) -> None:
        self._closed = True

    def get_guild(self, guild_id: int):
        return {g.id: g for g in self.guilds}.get(guild_id)

    def get_channel(self, channel_id: int):
        for g in self.guilds:
            for ch in (*g.channels, *g.threads):
                if ch.id == channel_id:
                    return ch
        return None

    async def fetch_channel(self, channel_id: int):
        return self.get_channel(channel_id)


class HeldLoopTime(FakeClock):
    """The running event loop's own time, moved only by `advance`, so no pause ends by itself.
    I/O still completes. Use as a context manager inside the loop."""

    def __enter__(self) -> HeldLoopTime:
        self._loop: Any = asyncio.get_running_loop()
        # A whole second, so times a test adds up come out the same on every machine.
        self.start = self.t = float(int(self._loop.time()) + 1)
        self._loop.time = self
        return self

    def __exit__(self, *_exc: object) -> None:
        del self._loop.time

    async def until(self, check: Any, *, seconds: float = 20.0) -> None:
        """Let the loop work until `check()` holds; `seconds` bound only a failing test."""
        deadline = time.monotonic() + seconds
        while not await check():
            assert time.monotonic() < deadline, "it did not happen while time stood still"
            await asyncio.sleep(0)


class SkippedTime:
    """The running loop's own time. It jumps to the next timer when nothing else is ready, so any
    wait ends at once and `passed` is exact. Only for code that awaits nothing outside the loop:
    an open socket is refused, and a thread finds its time gone."""

    def __enter__(self) -> SkippedTime:
        self._loop: Any = asyncio.get_running_loop()
        self._selector: Any = self._loop._selector
        # From zero: beside the machine's uptime, 0.05 s can round to a little less.
        self.t = 0.0
        self._loop.time, self._loop._selector = lambda: self.t, self
        return self

    def __exit__(self, *_exc: object) -> None:
        del self._loop.time
        self._loop._selector = self._selector

    @property
    def passed(self) -> float:
        return round(self.t, 6)

    def select(self, timeout: float | None = None) -> Any:
        events = self._selector.select(60 if timeout is None else 0)
        assert events or timeout is not None, "it waits for what never comes, without a limit"
        if not events and timeout:
            outside = self._selector.get_map().keys() - {self._loop._ssock.fileno()}
            assert not outside, "time cannot be skipped while a socket is open"
            self.t += timeout + 1e-9  # a timer is never early
        return events

    def __getattr__(self, name: str) -> Any:
        return getattr(self._selector, name)


class TurnOf:
    """Calls `then` before turn `at` of the running loop. A turn is one look at the sockets, so
    the turns of a connection are the same however slow the machine is."""

    def __init__(self, at: int, then: Any) -> None:
        self._left, self._then = at, then

    def __enter__(self) -> None:
        self._loop: Any = asyncio.get_running_loop()
        self._selector, self._loop._selector = self._loop._selector, self

    def __exit__(self, *_exc: object) -> None:
        self._loop._selector = self._selector

    def select(self, timeout: float | None = None) -> Any:
        self._left -= 1
        if self._left == 0:
            self._then()
            timeout = 0  # there is something to do now
        return self._selector.select(timeout)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._selector, name)


class _EndsOnce(asyncio.Timeout):  # type: ignore[misc]  # final to a type checker only
    def __init__(self, there: asyncio.Event) -> None:
        super().__init__(None)
        self._there = there

    async def __aenter__(self) -> asyncio.Timeout:
        await super().__aenter__()
        self._ending = asyncio.ensure_future(self._end())
        return self

    async def _end(self) -> None:
        await self._there.wait()
        self.reschedule(asyncio.get_running_loop().time())

    async def __aexit__(self, *raised: Any) -> bool | None:
        self._ending.cancel()
        return await super().__aexit__(*raised)


def limits_end_once(monkeypatch: Any, module: Any, there: asyncio.Event) -> list[float | None]:
    """Every limit `module` sets is over once `there` is set, and never by the clock, however slow
    the machine is before that. Gives the limits it asked for."""
    asked: list[float | None] = []

    def limited(limit: float | None) -> asyncio.Timeout:
        asked.append(limit)
        return _EndsOnce(there)

    async def wait_for(work: Awaitable[Any], timeout: float | None) -> Any:  # noqa: ASYNC109
        async with limited(timeout):
            return await work

    monkeypatch.setattr(module, "asyncio", SimpleNamespace(
        **{**vars(asyncio), "timeout": limited, "wait_for": wait_for}))
    return asked


class _AnybodyMayKnow:
    """Stands for `BeforeSending` where a test is not about who may know what is sent."""

    async def here(self, *_: Any, **__: Any) -> str:
        return "open"

    async def there(self, *_: Any, **__: Any) -> str:
        return "open"

    async def who_is_there(self, room: Any) -> Any:
        return (await room.scope()).live()


ANYBODY: Any = _AnybodyMayKnow()


def opens(*rooms: str) -> Clearance:
    """A clearance for whom these group rooms are open, and what is the unit's."""
    return for_nobody(frozenset(rooms))


def asks_clearance(at: Any, lineage: Any) -> BeforeSending:
    """The real question, about rooms whose people `at` knows: its `access` and its `rosters`."""
    return BeforeSending(at.access, lineage, lambda platform, chat: Room(
        platform=platform, conversation_id=chat, access=at.access,
        roster_source=at.rosters.get(platform)))


def noras_ids(platform: str) -> frozenset[str]:
    """Nora's own account, a number nobody else in a test has, for what must tell her apart."""
    return frozenset({"+85290000199"})
