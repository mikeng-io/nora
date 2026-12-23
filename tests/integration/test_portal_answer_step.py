"""Which step she is at while she works on a person's portal message, read with the message through
the real door (docs/design/web/chat.md «While she works»). The real queue, pipeline, agent loop and
guard run each turn; the model is scripted and stops wherever a test wants to look. Generated
placeholders."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
from collections.abc import AsyncIterable, AsyncIterator
from typing import Any

import pytest
import sqlalchemy as sa
from aiohttp import web
from strands.models.model import Model

from nora.agent import factory
from nora.app.agent_runner import LiveAgentRunner
from nora.domain.changes import Change, line_change
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.changes import ChangeListener, publish
from nora.infra.sql.engine import listen_dsn
from nora.infra.sql.schema import BRIDGE_WORK
from tests.fakes import FixedModelSource
from tests.integration.portal_world import OTHER, PERSON, World, died, process, turn_row
from tests.integration.test_portal_reply import Door
from tests.integration.test_portal_reply import door as door
from tests.integration.test_portal_reply import world as world

pytestmark = pytest.mark.integration

RETRY = factory.build_retry_policy(timeout_seconds=30.0)
LOOK, ANSWER = ("clock_read", {}), ("message_send", {"text": "Fixture answer"})
FAILS = ("fails", {})
MARKER = line_change("fixture-nobody")
SOON = 30


class _Model(Model):
    """Calls each scripted tool in turn, then ends with nothing said. It stops when it is asked and
    when it has begun to write a call, until the test lets it go on. Its events name a call as it
    begins, which not every provider's do."""

    def __init__(self, *calls: tuple[str, dict[str, Any]], stops: bool = True) -> None:
        self.calls, self.stops, self.asked = list(calls), stops, 0
        self.at: asyncio.Queue[str] = asyncio.Queue()
        self.on: asyncio.Queue[None] = asyncio.Queue()

    def update_config(self, **model_config: Any) -> None:
        return None

    def get_config(self) -> Any:
        return {}

    async def structured_output(self, output_model: Any, prompt: Any = None, **kwargs: Any) -> Any:
        raise NotImplementedError

    async def _stop(self, where: str) -> None:
        if self.stops:
            await self.at.put(where)
            await self.on.get()

    async def stream(self, *args: Any, **kwargs: Any) -> AsyncIterable[Any]:
        await self._stop("asked")
        self.asked += 1
        yield {"messageStart": {"role": "assistant"}}
        if self.calls:
            name, arguments = self.calls.pop(0)
            if name == "fails":
                raise RuntimeError("model unreachable")
            yield {"contentBlockStart": {"start": {"toolUse": {
                "name": name, "toolUseId": f"t{self.asked}"}}}}
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": ""}}}}
            await self._stop(name)
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(arguments)}}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "tool_use"}}
        else:
            yield {"messageStop": {"stopReason": "end_turn"}}
        yield {"metadata": {"usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
                            "metrics": {"latencyMs": 1}}}


class _Gateway:
    """A chat-completions server that sends one `message_send` in pieces: its name, then, once the
    test lets it, its arguments and the end."""

    def __init__(self) -> None:
        self.named, self.on = asyncio.Event(), asyncio.Event()

    async def respond(self, request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(headers={"content-type": "text/event-stream"})
        await response.prepare(request)

        async def send(delta: dict[str, Any], finish: str | None = None) -> None:
            await response.write(b"data: " + json.dumps({
                "id": "generated", "object": "chat.completion.chunk", "created": 1, "model": "m",
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            }).encode() + b"\n\n")

        await send({"role": "assistant", "tool_calls": [{
            "index": 0, "id": "call-1", "type": "function",
            "function": {"name": "message_send", "arguments": ""}}]})
        self.named.set()
        await self.on.wait()
        for piece in ('{"text": "Fixture', ' answer"}'):
            await send({"tool_calls": [{"index": 0, "function": {"arguments": piece}}]})
        await send({}, "tool_calls")
        await response.write(b"data: [DONE]\n\n")
        return response


class _Steps(SqlBridgeStore):
    """The real store; tells the test what became of each step, and fails on `down`."""

    def __init__(self, engine: Any, *, down: bool = False) -> None:
        super().__init__(engine)
        self.down = down
        self.kept: asyncio.Queue[tuple[str | None, bool]] = asyncio.Queue()

    async def record_step(self, work_id, generation, step):
        try:
            if self.down:
                raise ConnectionError(f"step {step} of {PERSON} was not written")
            kept = await super().record_step(work_id, generation, step)
        except BaseException:
            self.kept.put_nowait((step, False))
            raise
        self.kept.put_nowait((step, kept))
        return kept


@dataclasses.dataclass
class _Run:
    """One process at work on the next turn due."""

    process: Any
    model: _Model
    steps: _Steps
    task: asyncio.Task[Any]

    async def reaches(self, where: str) -> None:
        assert await asyncio.wait_for(self.model.at.get(), SOON) == where

    async def told(self) -> tuple[str | None, bool]:
        """The next step it tried to keep, and whether it was kept."""
        return await asyncio.wait_for(self.steps.kept.get(), SOON)

    async def ends(self) -> None:
        self.model.stops = False
        self.model.on.put_nowait(None)
        await asyncio.wait_for(self.task, SOON)


@contextlib.asynccontextmanager
async def working(world: World, *calls: Any, stops: bool = True, down: bool = False,
                  models: Any = None) -> AsyncIterator[_Run]:
    # The fixture's direct tool is a name only; the real loop would try to load it.
    world.policy = dataclasses.replace(world.policy, _direct_tools=frozenset())
    model, steps = _Model(*calls, stops=stops), _Steps(world.engine, down=down)
    runner: Any = LiveAgentRunner(models=models or FixedModelSource(model), retry=RETRY)
    nora = process(world, runner, bridge=steps)
    run = _Run(nora, model, steps, asyncio.create_task(nora.run_next()))
    try:
        yield run
    finally:
        run.task.cancel()
        with contextlib.suppress(BaseException):
            await run.task
        await nora.close()


async def answers(door: Door, who: str = PERSON) -> list[tuple[str, str | None]]:
    """Each line of the person's own, oldest first: where its answer stands, and her step."""
    return [(m["answer"]["state"], m["answer"]["step"]) for m in reversed(await door.lines(who))
            if m["said_by"] == "person"]


async def newest_turn(world: World) -> int:
    async with world.engine.connect() as conn:
        return int((await conn.execute(sa.select(sa.func.max(BRIDGE_WORK.c.id)))).scalar_one())


class _Heard:
    def __init__(self) -> None:
        self.changes: asyncio.Queue[Change] = asyncio.Queue()

    def received(self, change: Change) -> None:
        self.changes.put_nowait(change)

    def listening(self, on: bool) -> None: ...

    def missed(self) -> None:
        raise AssertionError("a notice was missed")


@pytest.fixture
async def notices(world: World, clean_pg_url: str) -> AsyncIterator[Any]:
    """Reads the changes published since it was last asked, in the order they were committed."""
    heard = _Heard()
    listener = ChangeListener(listen_dsn(clean_pg_url), heard, health_interval=1,
                              health_timeout=15.0, backoff=(0.05,))
    await listener.start()

    async def since() -> list[Change]:
        async with world.engine.begin() as conn:
            await publish(conn, MARKER)
        seen: list[Change] = []
        while (change := await asyncio.wait_for(heard.changes.get(), SOON)) != MARKER:
            seen.append(change)
        return seen

    try:
        yield since
    finally:
        await listener.close()


async def test_a_message_says_each_step_once_while_she_works_and_none_before_or_after(
    world, door, notices,
):
    await door.send("Fixture question")
    seen = [await answers(door)]
    await notices()
    async with working(world, LOOK, ANSWER) as run:
        told = []
        for where in ("asked", "clock_read", "asked", "message_send"):
            await run.reaches(where)
            told.append(await run.told())
            seen.append(await answers(door))
            assert len(await notices()) == (2 if len(told) == 1 else 1)  # the claim, and each step
            run.model.on.put_nowait(None)
        await run.ends()
        assert run.steps.kept.empty()
    seen.append(await answers(door))

    assert told == [("reading", True), ("looking", True), ("reading", True), ("writing", True)]
    assert seen == [[("waiting", None)], [("working", "reading")], [("working", "looking")],
                    [("working", "reading")], [("working", "writing")], [("answered", None)]]


async def test_writing_is_told_while_her_answer_is_still_coming_in_from_the_provider(
    world, door, aiohttp_server,
):
    """With the model class she is run on, whose events name a call only once it is whole."""
    gateway, app = _Gateway(), web.Application()
    app.router.add_post("/v1/chat/completions", gateway.respond)
    client = factory.connect(address=str((await aiohttp_server(app)).make_url("/v1")),
                             api_key="generated", timeout_seconds=30)
    models = factory.ModelSource(client=client, spec=factory.ModelSpec(
        model="m", max_tokens=100, temperature=0))
    await door.send("Fixture question")
    try:
        async with working(world, models=models) as run:
            await asyncio.wait_for(gateway.named.wait(), SOON)
            told = [await run.told(), await run.told()]
            midway = await answers(door)
            gateway.on.set()
            await asyncio.wait_for(run.task, SOON)
            assert run.steps.kept.empty()
    finally:
        gateway.on.set()
        await client.close()

    assert told == [("reading", True), ("writing", True)] and midway == [("working", "writing")]
    assert [m["text"] for m in await door.lines()] == ["Fixture answer", "Fixture question"]


async def test_a_turn_taken_over_shows_no_step_of_the_run_before_and_keeps_none_from_it(
    world, door, notices,
):
    await door.send("Fixture question")
    turn = await newest_turn(world)
    async with working(world, LOOK, ANSWER) as first:
        await first.reaches("asked")
        first.model.on.put_nowait(None)
        await first.reaches("clock_read")
        assert [await first.told(), await first.told()] == [("reading", True), ("looking", True)]
        await died(world, first.process, turn)
        assert await answers(door) == [("waiting", None)]

        async with working(world, ANSWER, down=True) as second:
            await second.reaches("asked")
            assert await second.told() == ("reading", False)
            assert await answers(door) == [("working", None)]  # not the `looking` of the first

            await notices()
            first.model.on.put_nowait(None)  # the first is not dead after all, and goes on
            await first.reaches("asked")
            assert await first.told() == ("reading", False)
            assert await answers(door) == [("working", None)] and await notices() == []
            first.task.cancel()

            await second.ends()
    assert await answers(door) == [("answered", None)]


async def test_a_step_that_cannot_be_written_is_dropped_and_she_answers_all_the_same(
    world, door, caplog,
):
    await door.send("Fixture question")
    async with working(world, ANSWER, down=True) as run:
        await run.reaches("asked")
        assert await run.told() == ("reading", False)
        assert await answers(door) == [("working", None)]
        await run.ends()

    assert await answers(door) == [("answered", None)]
    assert [m["text"] for m in await door.lines()] == ["Fixture answer", "Fixture question"]
    assert (await turn_row(world, await newest_turn(world)))["attempts"] == 1
    assert "a turn's step was not recorded: ConnectionError" in caplog.text
    assert "was not written" not in caplog.text and PERSON not in caplog.text


@pytest.mark.parametrize(("attempts", "calls"), [(0, ()), (5, (FAILS,))], ids=["silent", "failed"])
async def test_a_turn_that_ends_without_a_line_tells_its_person_and_shows_no_step(
    world, door, notices, attempts, calls,
):
    await door.send("Fixture question")
    turn = await newest_turn(world)
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(BRIDGE_WORK).where(BRIDGE_WORK.c.id == turn).values(
            attempts=attempts))
    async with working(world, *calls) as run:
        await run.reaches("asked")
        assert await run.told() == ("reading", True)
        await notices()
        await run.ends()

    assert await notices() == [line_change(PERSON)]
    assert await answers(door) == [("ended", None)]
    assert [m["said_by"] for m in await door.lines()] == ["person"]


async def test_somebody_elses_turn_never_says_its_step_to_another(world, door, notices):
    _, asked = await door.send("Fixture question")
    await door.send("Fixture other question", who=OTHER)
    async with world.engine.begin() as conn:  # their turn names the person's line as its own
        await conn.execute(sa.update(BRIDGE_WORK).where(
            BRIDGE_WORK.c.conversation_id == OTHER).values(payload=BRIDGE_WORK.c.payload.concat(
                sa.cast({"message_row_id": int(asked["payload"]["message_id"])},
                        BRIDGE_WORK.c.payload.type))))
        await conn.execute(sa.update(BRIDGE_WORK).where(
            BRIDGE_WORK.c.conversation_id == PERSON).values(
                due_at=sa.func.now() + sa.text("interval '1 hour'")))
    await notices()
    async with working(world, ANSWER) as run:
        await run.reaches("asked")
        assert await run.told() == ("reading", True)
        assert await answers(door) == [("waiting", None)]
        assert set(await notices()) == {line_change(OTHER)}
        await run.ends()
