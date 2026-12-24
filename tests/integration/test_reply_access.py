"""Who may speak is asked again before a reply leaves, on the real queue, pipeline and deliverer
over managed grants. The group is reached through the bridge client, its action service and the
Postgres ledger, with reactions on. The model is held by an event while the grant changes.
Generated placeholders."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import pytest
import sqlalchemy as sa
from aiohttp import web
from aiohttp.test_utils import TestServer

from nora.agent.relay import Relay
from nora.app.fire import relay_occasion
from nora.domain.access_contract import Action, Effect, Identity, Statement, authored
from nora.domain.identity import Identifier
from nora.domain.managed import AccountState, ManagedAccount, ManagedPerson, PersonLifecycle
from nora.domain.resource_registry import room_address, unit_address
from nora.engagement.slots import ConversationSlots
from nora.engagement.stages import indicate
from nora.infra.sql.cognitive_graph_schema import NORA_PASS_OUTPUT
from nora.people.app.managed import ManagedServices
from nora.platform.bridge.client import BridgeAdapter, BridgeEndpoint
from nora.platform.bridge.service import (
    ActionReply,
    DurableActionService,
    action_http_status,
    action_response,
)
from nora.policy import Conversation, Policy
from nora.testing import FakeAgentRunner, ScriptedTurn
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeBindingStore,
    FakeIdentityRegistry,
    FakeLinkRequests,
    FakeTopologySource,
)
from nora.testing.statement_record import FakeStatementRecord
from tests.integration.portal_world import (
    GROUP,
    PERSON,
    UNIT,
    Process,
    World,
    build_world,
    due,
    owe,
    owe_on_signal,
    portal_lines,
    process,
    reply_acts,
    turn_row,
)

pytestmark = pytest.mark.integration

MS = 1_760_000_000_000
SECOND = "fixture-second-group"
EYES = indicate.ACK


def _allow(action: Action, resource: Any) -> Statement:
    return Statement(Identity(PERSON), action, resource, Effect.ALLOW, authored())


SPEAK = _allow(Action.SPEAK, room_address("signal", GROUP))
SPEAK_SECOND = _allow(Action.SPEAK, room_address("signal", SECOND))
DIRECT = _allow(Action.DIRECT, unit_address(UNIT))
ROOMS = pytest.mark.parametrize("room", ["group", "direct"])


class _CountedGrants(FakeGrantStore):
    """Counts the questions put to the permission service."""

    def __init__(self) -> None:
        super().__init__()
        self.asked = 0

    async def ask(self, questions: Any, registry: Any) -> Any:
        self.asked += len(questions)
        return await super().ask(questions, registry)


@dataclass
class Managed:
    services: ManagedServices
    grants: _CountedGrants
    bindings: FakeBindingStore
    statements: FakeStatementRecord

    async def end(self, how: str, room: str) -> None:
        """End the person's right to be answered in the room."""
        if how == "suspended":
            await self.bindings.set_lifecycle(
                person_id=PERSON, lifecycle=PersonLifecycle.SUSPENDED)
            return
        await self.statements.change(
            release=(SPEAK if room == "group" else DIRECT,), operation_id="generated-end")
        await self.services.authority.publish()

    async def outage(self) -> None:
        self.grants.down = True


async def _managed() -> Managed:
    bindings, statements, grants = FakeBindingStore(), FakeStatementRecord(), _CountedGrants()
    services = ManagedServices(
        bindings, statements, grants,
        FakeTopologySource(rooms={f"signal/{GROUP}": (UNIT, False),
                                  f"signal/{SECOND}": (UNIT, False)},
                           units={UNIT: "generated-ws"}, workspaces={"generated-ws"},
                           primary_unit=UNIT),
        FakeIdentityRegistry(), FakeLinkRequests())
    await bindings.register(
        person=ManagedPerson(PERSON, PersonLifecycle.ACTIVE, display_name="Fixture person"),
        account=ManagedAccount("generated-account", PERSON, "signal",
                               frozenset({Identifier("signal", "uuid", PERSON)}),
                               AccountState.BOUND))
    await statements.change(add=(SPEAK, SPEAK_SECOND, DIRECT), operation_id="generated-seed")
    await services.authority.publish()
    return Managed(services, grants, bindings, statements)


class _Model(FakeAgentRunner):
    """Says the messages of its next script, once `hold` lets it go; each a text or the arguments
    of `message_send`. The real guard and hooks see every call."""

    def __init__(self, *scripts: tuple[str | dict[str, Any], ...]) -> None:
        super().__init__([])
        self.scripts = list(scripts)
        self.entered, self.hold = asyncio.Event(), asyncio.Event()

    async def invoke(self, **kwargs: Any) -> Any:
        script = self.scripts.pop(0) if len(self.scripts) > 1 else self.scripts[0]
        self.turns = [ScriptedTurn(tool_calls=[
            ("message_send", said if isinstance(said, dict) else {"text": said})])
            for said in script]
        self.entered.set()
        await self.hold.wait()
        return await super().invoke(**kwargs)


class _Bridge:
    """What reached the platform behind the real action service, in order."""

    def __init__(self, world: World) -> None:
        self.seen: list[str] = []
        self.actions = DurableActionService(
            store=world.bridge, platform="signal", account_key="generated",
            execute=self._execute, receipt_intents=frozenset)

    async def _execute(self, action: Any) -> ActionReply:
        request = action["request"]
        self.seen.append(request["text"] if action["op"] == "send"
                         else f"-{request['emoji']}" if request["remove"] else request["emoji"])
        return ActionReply("confirmed", platform_ref=f"m-{len(self.seen)}", platform_ms=MS)

    def app(self) -> web.Application:
        async def post(request: web.Request) -> web.Response:
            body = await request.json()
            reply = await self.actions.run(body)
            return web.json_response(action_response(body["action_id"], reply),
                                     status=action_http_status(reply))

        async def self_(_: web.Request) -> web.Response:
            return web.json_response({"primary": "generated-nora", "aliases": []})

        app = web.Application()
        app.router.add_post("/v1/actions", post)
        app.router.add_get("/v1/self", self_)
        return app


@dataclass
class Scene:
    """One Nora, one person's owed turn in `room`, and who may be answered."""

    world: World
    managed: Managed
    nora: Process
    model: _Model
    bridge: _Bridge
    room: str
    work: int
    relayed: list[str]
    waited: list[float]

    async def while_she_works(self, change: Callable[[], Awaitable[None]]) -> None:
        """Run the turn, and make `change` between its start and its first message."""
        running = asyncio.ensure_future(self.look())
        async with asyncio.timeout(30):
            await self.model.entered.wait()
            await change()
            self.model.hold.set()
            await running

    async def look(self) -> None:
        """Take what is due, and let her marks settle, as the time between two looks does."""
        await self.nora.run_next()
        while tasks := [t for t in self.nora.background._tasks if not t.done()]:
            await asyncio.wait(tasks, timeout=5)

    async def look_again(self) -> None:
        await due(self.world, self.work)
        await self.look()

    async def said(self) -> list[str]:
        """Her words that reached the room, whatever marks stand beside them."""
        if self.room == "group":
            return [seen for seen in self.bridge.seen if seen.startswith("Fixture")]
        return [line["body"] for line in await portal_lines(self.world) if line["is_nora"]]

    async def kept_of_the_pass(self) -> list[str]:
        """The kinds of what the graph keeps of the turn's pass, beside its acts."""
        async with self.world.engine.connect() as conn:
            return list((await conn.execute(sa.select(NORA_PASS_OUTPUT.c.output_kind))).scalars())

    async def row(self) -> dict[str, Any]:
        return await turn_row(self.world, self.work)


@pytest.fixture
async def scenes(clean_pg_url: str, tmp_path: Any, monkeypatch: Any) -> AsyncIterator[Any]:
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    world = await build_world(clean_pg_url, tmp_path)
    servers, noras, adapters = [], [], []

    async def scene(room: str, *scripts: tuple[Any, ...]) -> Scene:
        managed, model, bridge = await _managed(), _Model(*scripts), _Bridge(world)
        server = TestServer(bridge.app())
        await server.start_server()
        servers.append(server)
        adapter = BridgeAdapter("signal", BridgeEndpoint(
            str(server.make_url("")).rstrip("/"), "generated-token"))
        adapters.append(adapter)
        relayed: list[str] = []

        async def speak(occasion: Any) -> str:
            relayed.append(occasion.body)
            return "sent"

        async def up(_: str) -> str:
            return "up"

        rooms = tuple(
            Conversation("signal", frozenset({name}), frozenset({PERSON}), primary_id=name,
                         unit=UNIT, label=name) for name in (GROUP, SECOND))
        relay = Relay(
            policy=Policy(rooms, _primary=UNIT,
                          _by_id={("signal", room.primary_id): room for room in rooms}),
            access=managed.services.access, speak=speak, occasion_for=relay_occasion, transport=up,
            slots=ConversationSlots(maxlen=4, spawn=asyncio.ensure_future))
        nora = process(world, model, access=managed.services.access, platform=adapter,
                       graph_tools={"relay": relay})
        noras.append(nora)
        nora.runner._live_platforms = lambda: frozenset({"signal", "portal"})
        waited: list[float] = []

        async def pause(seconds: float) -> None:
            waited.append(seconds)

        nora.runner._engagement._pause = pause
        owing = owe_on_signal if room == "group" else owe
        return Scene(world, managed, nora, model, bridge, room,
                     await owing(world, "Fixture question", at_ms=MS), relayed, waited)

    try:
        yield scene
    finally:
        for nora in noras:
            await nora.close()
        for closing in (*adapters, *servers):
            await closing.close()
        await world.engine.dispose()


@ROOMS
@pytest.mark.parametrize("how", ["grant ended", "suspended"])
async def test_a_person_whose_right_ends_while_she_works_gets_no_reply(scenes, room, how):
    scene = await scenes(room, ("Fixture answer", "Fixture second answer"))
    await scene.while_she_works(lambda: scene.managed.end(how, room))

    assert scene.model.invocations == 1
    assert await scene.said() == []
    assert (await scene.row())["state"] == "done"  # ended, never tried again
    assert scene.nora.metrics.get("nora_denied_senders_total") == 1
    if room == "group":  # the mark of the work is gone from the platform, and no other stands
        assert scene.bridge.seen == [EYES, f"-{EYES}"]


@ROOMS
async def test_a_reply_waits_out_an_access_outage_and_is_then_sent_once(scenes, room):
    scene = await scenes(room, ("Fixture answer",))
    await scene.while_she_works(scene.managed.outage)
    assert await scene.said() == []

    for _ in range(6):  # more looks than a failing turn has attempts
        row = await scene.row()
        assert (row["state"], row["attempts"]) == ("pending", 0)
        await scene.look_again()
    assert scene.model.invocations == 1  # waiting pays for no model call
    if room == "group":  # the mark still says that she is on it
        assert scene.bridge.seen == [EYES]

    scene.managed.grants.down = False
    await scene.look_again()
    assert await scene.said() == ["Fixture answer"]
    row = await scene.row()
    assert row["state"] == "done"
    assert await reply_acts(scene.world, row["payload"]["tag_id"]) == ["done"]
    assert "failure" not in await scene.kept_of_the_pass()  # waiting is no failed attempt
    if room == "group":
        # The closing mark is left out: one placed after the turn's work has ended is refused.
        assert scene.bridge.seen[:3] == [EYES, "Fixture answer", f"-{EYES}"]
    assert await scene.nora.run_next() is None


async def test_a_waiting_turn_that_finds_its_room_busy_still_waits_for_access_first(scenes):
    scene = await scenes("group", ("Fixture answer",))
    await scene.while_she_works(scene.managed.outage)
    slots, key = scene.nora.runner._slots, ("signal", GROUP)
    assert await slots.try_acquire(key) is not None
    await scene.look_again()
    assert (await scene.row())["result"]["waiting_for"] == "speaking_slot_busy"
    await slots.release_and_dispatch(key)

    await scene.look_again()
    assert scene.model.invocations == 1
    scene.managed.grants.down = False
    await scene.look_again()
    assert await scene.said() == ["Fixture answer"]


async def test_a_turn_that_waited_ends_when_the_right_is_gone_by_then(scenes):
    scene = await scenes("group", ("Fixture answer",))
    await scene.while_she_works(scene.managed.outage)
    scene.managed.grants.down = False
    await scene.managed.end("grant ended", "group")
    await scene.look_again()

    row = await scene.row()
    assert row["state"] == "intentional_skip"
    assert row["result"]["admission"] == "sender_not_allowed"
    assert scene.model.invocations == 1
    assert scene.bridge.seen == [EYES, f"-{EYES}"]


async def test_a_turn_that_relayed_is_never_run_again_for_the_answer_it_could_not_give(scenes):
    scene = await scenes("group", ({"text": "Fixture news", "room": SECOND}, "Fixture answer"))

    async def down_after_the_relay() -> None:
        ask, managed = scene.managed.grants.ask, scene.managed

        async def once(questions: Any, registry: Any) -> Any:
            answers = await ask(questions, registry)
            managed.grants.down = True
            return answers

        managed.grants.ask = once

    await scene.while_she_works(down_after_the_relay)
    del scene.managed.grants.ask
    scene.managed.grants.down = False
    await scene.look_again()

    assert len(scene.relayed) == 1
    assert (scene.model.invocations, await scene.said()) == (1, [])
    row = await scene.row()  # kept where an operator sees it, never as done
    assert (row["state"], row["result"]["disposition"]) == ("failed_retained", "unanswered")


async def test_a_short_gap_in_the_answers_is_waited_out_before_the_send(scenes):
    """Also where the turn could never run again: it relayed first."""
    scene = await scenes("group", ({"text": "Fixture news", "room": SECOND}, "Fixture answer"))
    grants = scene.managed.grants

    async def gap_after_the_relay() -> None:
        ask, seen = grants.ask, 0

        async def gapped(questions: Any, registry: Any) -> Any:
            nonlocal seen
            seen += 1
            grants.down = seen in (2, 3)
            return await ask(questions, registry)

        grants.ask = gapped

    await scene.while_she_works(gap_after_the_relay)
    assert await scene.said() == ["Fixture answer"]
    assert (len(scene.relayed), len(scene.waited)) == (1, 2)
    assert (await scene.row())["state"] == "done"


async def test_a_portal_answer_owed_after_a_heads_up_comes_when_access_is_back(scenes):
    scene = await scenes(
        "direct", ({"text": "Fixture heads-up", "heads_up": True}, "Fixture answer"),
        ("Fixture answer",))
    grants = scene.managed.grants

    async def down_after_the_heads_up() -> None:
        ask = grants.ask

        async def once(questions: Any, registry: Any) -> Any:
            answers = await ask(questions, registry)
            grants.down = True
            return answers

        grants.ask = once

    await scene.while_she_works(down_after_the_heads_up)
    assert await scene.said() == ["Fixture heads-up"]
    assert (await scene.row())["state"] == "pending"

    del grants.ask
    grants.down = False
    await scene.look_again()
    assert await scene.said() == ["Fixture heads-up", "Fixture answer"]
    assert (await scene.row())["state"] == "done"


async def test_a_run_cut_off_after_it_spoke_is_not_run_again_though_the_turn_had_waited(scenes):
    scene = await scenes("group", ("Fixture answer",))
    await scene.while_she_works(scene.managed.outage)
    scene.managed.grants.down = False

    async def dies(*_: Any, **__: Any) -> bool:
        raise asyncio.CancelledError

    finish, scene.nora.runner._finish = scene.nora.runner._finish, dies
    await due(scene.world, scene.work)
    with pytest.raises(asyncio.CancelledError):
        await scene.nora.run_next()
    scene.nora.runner._finish = finish
    assert await scene.said() == ["Fixture answer"]

    await scene.look_again()
    assert (await scene.row())["state"] == "uncertain"
    assert (scene.model.invocations, await scene.said()) == (2, ["Fixture answer"])


@ROOMS
async def test_a_reply_to_someone_still_allowed_costs_one_question(scenes, room):
    scene = await scenes(room, ("Fixture answer",))
    before = 0

    async def count_from_here() -> None:
        nonlocal before
        before = scene.managed.grants.asked

    await scene.while_she_works(count_from_here)
    assert await scene.said() == ["Fixture answer"]
    assert scene.managed.grants.asked - before == 1
    assert scene.waited == []
