"""What each call of a model leaves in the record: the row beside the span, and beside no span."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from openai.types.chat import ChatCompletionChunk
from opentelemetry import trace
from opentelemetry.trace import NoOpTracerProvider
from strands import Agent
from strands.telemetry import tracer as strands_tracer

from nora.agent.punctuation import DashFreeOpenAIModel
from nora.agent.telemetry import (
    end_raw_model_span,
    protect_strands_telemetry,
    start_raw_model_span,
)
from nora.app.lifecycle import _push_close_order
from nora.app.runtime import BackgroundTasks
from nora.app.usage import start_usage
from nora.domain.usage import Measured, ModelCall, measured, record_usage, usage_of_unit
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.migrations_runner import alembic_config, sync_url_for
from nora.infra.sql.schema_usage import MODEL_CALL
from nora.memory import WakeClosed
from nora.memory.app.act_scope import act_pass
from nora.memory.domain.acts import ActAuthority
from nora.memory.domain.admission_proposals import PassContext
from nora.obs.metrics import Metrics
from nora.testing.scripted_agent import ScriptedTurn
from tests.infra.test_retrieval_scope import UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_wake_runner import WakeModel, _stored_message, claim, observation, runner
from tests.process_logins import own_logins
from tests.unit.test_finished_answer import ScriptedModel
from tests.unit.test_signoz_telemetry import _strands_provider as _strands_provider

LOST = 'nora_errors_total{platform="",stage="usage_record"}'


def a_pass(id_: str = "p1", *, direct: bool = False, occasion: Any = "called") -> PassContext:
    return PassContext("family", "signal:room", direct, occasion, "engagement", id_,
                       *("",) * 8)


def within(context: PassContext) -> Any:
    return act_pass(ActAuthority(context.unit, room=context.room, pass_context=context))


class Kept:
    def __init__(self, engine: Any) -> None:
        self.engine, self.metrics, self.background = engine, Metrics(), BackgroundTasks()
        self.record = start_usage(engine, self.metrics, self.background.spawn)
        protect_strands_telemetry()

    async def rows(self) -> list[Any]:
        await self.background.drain()
        async with self.engine.connect() as conn:
            return list((await conn.execute(sa.select(MODEL_CALL).order_by(MODEL_CALL.c.id))).all())


@pytest.fixture
async def kept(clean_pg_url: str) -> AsyncIterator[Kept]:
    engine = create_sql_engine(clean_pg_url)
    try:
        yield Kept(engine)
    finally:
        await engine.dispose()


class Chat:
    """A chat-completions provider that streams these chunks, then what the call took."""

    def __init__(self, *chunks: dict[str, Any], usage: dict[str, Any]) -> None:
        self.chat = self.completions = self
        said = {"index": 0, "delta": {"role": "assistant", "content": "words"}}
        self._chunks = (*chunks, {"choices": [said]},
                        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                        {"choices": [], "usage": usage})

    async def create(self, **_: Any) -> Any:
        async def stream() -> AsyncIterator[ChatCompletionChunk]:
            for chunk in self._chunks:
                yield ChatCompletionChunk.model_validate({
                    "id": "c", "created": 1, "object": "chat.completion.chunk",
                    "model": "answered", **chunk})
        return stream()


def a_call() -> ModelCall:
    return ModelCall(datetime.now(UTC), "talking", "m", 1, "ok", 10, 4, 2)


async def ask(model: ScriptedModel, name: str = "nora") -> None:
    await Agent(model=model, tools=[], name=name, callback_handler=None).invoke_async("hello")


@pytest.fixture
def untraced(monkeypatch: pytest.MonkeyPatch) -> None:
    """No tracer, whatever a file before this one left in the process for good."""
    monkeypatch.setattr(trace, "get_tracer_provider", NoOpTracerProvider)
    monkeypatch.setattr(strands_tracer, "_tracer_instance", None)


async def test_a_reflection_leaves_one_row_for_each_call_with_nothing_traced(scenario, untraced):
    kept = Kept(scenario.engine)
    await _stored_message(scenario, "said", "The dinner is on Friday.")
    model = WakeModel([ScriptedTurn(tool_calls=[("graph_read", {"id": "said"})])])
    wake = claim(observation("said"))
    assert await runner(scenario, model).run(wake) == WakeClosed()
    rows = await kept.rows()
    assert len(rows) == len(model.seen) == 2
    assert all(row.wake_kinds == ["message"] and row.wake_key for row in rows)
    assert {(row.unit_key, row.pass_id, row.outcome, row.trace_id) for row in rows} == {
        (UNIT, wake.pass_id, "ok", None)}


async def test_the_row_and_the_span_of_a_call_hold_the_same_numbers(kept, _strands_provider):
    protect_strands_telemetry()
    with within(a_pass()):
        await ask(ScriptedModel("words"))
        span = start_raw_model_span(messages=[], model_id="helper", job="browsing")
        end_raw_model_span(span=span, content="", finish_reason="stop", input_tokens=900,
                           output_tokens=30, total_tokens=930, cached_tokens=600,
                           response_model="helper-1")
    spans = [s for s in _strands_provider.get_finished_spans() if s.name == "chat"]
    rows = await kept.rows()
    assert [(row.job, row.served_model) for row in rows] == [
        ("talking", None), ("browsing", "helper-1")]
    for row, traced in zip(rows, spans, strict=True):
        told = traced.attributes
        assert (row.input_tokens, row.output_tokens, row.cached_tokens) == (
            told["gen_ai.usage.input_tokens"], told["gen_ai.usage.output_tokens"],
            told.get("gen_ai.usage.cache_read.input_tokens"))
        assert row.trace_id == format(traced.context.trace_id, "032x")


async def test_a_cache_is_counted_once_where_the_total_holds_reasoning(kept, _strands_provider):
    protect_strands_telemetry()
    with within(a_pass()):
        await ask(DashFreeOpenAIModel(model_id="asked", client=Chat(usage={
            "prompt_tokens": 10_000, "completion_tokens": 500, "total_tokens": 11_000,
            "prompt_tokens_details": {"cached_tokens": 8_000}})))
        span = start_raw_model_span(messages=[], model_id="helper")
        end_raw_model_span(span=span, content="", finish_reason="stop", input_tokens=10_000,
                           output_tokens=500, total_tokens=11_000, cached_tokens=8_000)
    rows = await kept.rows()
    assert [(row.input_tokens, row.cached_tokens, row.output_tokens) for row in rows] == [
        (10_000, 8_000, 500)] * 2
    told = [s.attributes for s in _strands_provider.get_finished_spans() if s.name == "chat"]
    assert [(t["gen_ai.usage.input_tokens"], t["gen_ai.usage.prompt_tokens"],
             t["gen_ai.usage.total_tokens"]) for t in told] == [(10_000, 10_000, 11_000)] * 2


@pytest.mark.parametrize(("name", "job"), [
    ("her-own-name", "talking"), ("dreamer:wake", "remembering"), ("review", "reviewing"),
    ("subagent", "helping"), ("reaction", "reacting")])
async def test_a_row_says_what_the_call_was_for(kept, name, job):
    await ask(ScriptedModel("words"), name)
    assert [row.job for row in await kept.rows()] == [job]


async def test_tokens_a_provider_did_not_tell_are_empty_and_not_zero(kept):
    class Silent(ScriptedModel):
        async def stream(self, *args: Any, **kwargs: Any) -> Any:
            async for event in super().stream(*args, **kwargs):
                if "metadata" not in event:
                    yield event

    await ask(Silent("words"))
    with measured("listening", "ears"):
        pass
    assert [(row.input_tokens, row.cached_tokens, row.output_tokens)
            for row in await kept.rows()] == [(None, None, None)] * 2


@pytest.mark.parametrize(("error", "outcome"), [
    (ValueError("broken"), "failed"), (TimeoutError(), "timeout")])
async def test_a_call_that_fails_leaves_a_row_that_says_how(kept, error, outcome):
    class Broken(ScriptedModel):
        async def stream(self, *args: Any, **kwargs: Any) -> Any:
            raise error
            yield

    with pytest.raises(type(error)):
        await ask(Broken())
    assert [(row.outcome, row.input_tokens) for row in await kept.rows()] == [(outcome, None)]


HELD_OPEN = {"model": "keep-alive", "choices": [{"index": 0, "delta": {"role": "assistant"}}]}


@pytest.mark.parametrize(("chunks", "served"), [
    ((HELD_OPEN,), "answered"),
    (({"model": "another", "choices": [{"index": 0, "delta": {"content": "w"}}]},), None)])
async def test_a_row_and_its_span_name_the_model_that_answered(
    kept, _strands_provider, chunks, served,
):
    protect_strands_telemetry()
    usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
    await ask(DashFreeOpenAIModel(client=Chat(*chunks, usage=usage), model_id="asked"))
    assert [(row.model, row.served_model) for row in await kept.rows()] == [("asked", served)]
    [span] = [s for s in _strands_provider.get_finished_spans() if s.name == "chat"]
    assert span.attributes.get("gen_ai.response.model") == served


async def test_a_call_that_is_cancelled_leaves_a_row(kept):
    begun = asyncio.Event()

    class Client:
        """A provider that takes the request and never answers."""

        def __init__(self) -> None:
            self.chat = self.completions = self

        async def create(self, **_: Any) -> Any:
            begun.set()
            await asyncio.Event().wait()

    model = DashFreeOpenAIModel(client=Client(), model_id="slow")
    asked = asyncio.create_task(ask(model))
    await begun.wait()
    asked.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asked
    assert [(row.model, row.outcome, row.error_type) for row in await kept.rows()] == [
        ("slow", "failed", "error")]


async def test_nothing_leads_from_a_private_rooms_call_to_anybody(kept, _strands_provider):
    protect_strands_telemetry()
    for scope in (within(a_pass("theirs", direct=True)), within(a_pass("ours")), nullcontext(),
                  usage_of_unit("family")):
        with scope:
            await ask(ScriptedModel("words"))
    rows = await kept.rows()
    assert [(row.unit_key, row.pass_id, row.occasion) for row in rows] == [
        (None, None, None), ("family", "ours", "called"), (None, None, None),
        ("family", None, None)]
    assert [row.trace_id is None for row in rows] == [True, False, True, False]


async def test_a_record_that_cannot_be_written_is_counted_and_the_call_goes_on(kept):
    async with kept.engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE model_call RENAME TO model_call_away"))
    model = ScriptedModel("words")
    await ask(model)
    record_usage(a_call())
    await kept.background.drain()
    assert len(model.choices) == 1
    assert f"{LOST} 2.0" in kept.metrics.render()
    async with kept.engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE model_call_away RENAME TO model_call"))
    record_usage(a_call())
    assert len(await kept.rows()) == 1


@pytest.mark.parametrize("name", ["a\0b", "a\ud800b", "n" * 129, "a\nb"])
async def test_what_a_provider_tells_cannot_cost_other_calls_their_rows(
    kept, _strands_provider, name,
):
    protect_strands_telemetry()
    span = start_raw_model_span(messages=[], model_id="asked")
    end_raw_model_span(span=span, content="", finish_reason="stop", input_tokens=10**30,
                       output_tokens=-1, total_tokens=1, response_model=name)
    record_usage(a_call())
    assert [(row.model, row.served_model, row.input_tokens, row.output_tokens)
            for row in await kept.rows()] == [("asked", None, None, None), ("m", None, 10, 2)]
    [traced] = [s for s in _strands_provider.get_finished_spans() if s.name == "chat"]
    assert "gen_ai.response.model" not in traced.attributes


def test_the_names_of_one_answer_are_not_collected_without_end():
    call = Measured("talking", "asked")
    for n in range(100):
        call.answered(f"m{n}")
    assert (call.served, len(call._answered)) == (None, 2)


async def test_a_call_that_ends_while_the_door_closes_is_written(kept):
    async def cleanup() -> None:
        record_usage(a_call())

    async with AsyncExitStack() as closing:
        _push_close_order(closing, usage=kept.record, background=kept.background,
                          api_runner=SimpleNamespace(cleanup=cleanup))
    async with kept.engine.connect() as conn:  # at once: nothing runs on after the close
        assert await conn.scalar(sa.select(sa.func.count()).select_from(MODEL_CALL)) == 1


async def test_calls_that_wait_when_nora_stops_are_written(kept):
    record_usage(a_call())
    await kept.background.cancel_all()  # before the task that writes them has begun
    record_usage(a_call())
    await kept.record.close()
    assert len(await kept.rows()) == 2
    assert LOST not in kept.metrics.render()


async def test_the_main_process_keeps_the_record_and_the_door_tells_it_each_by_its_login(
    clean_pg_url,
):
    from nora.app.usage_api import UsageQuery, UsageReads
    from nora.infra.sql.usage import SqlUsage

    with own_logins(clean_pg_url) as logins:
        main, door = create_sql_engine(logins["main"]), create_sql_engine(logins["door"])
        try:
            kept = Kept(main)
            await kept.record.add_list_prices()
            with usage_of_unit("family"):
                record_usage(a_call())
            await kept.background.drain()
            assert await kept.record.prune_all() == 0
            assert LOST not in kept.metrics.render()
            told = await UsageReads(SqlUsage(door), "UTC", str.title).usage(
                UsageQuery(grouping="unit", days=14))
            assert [item.value for item in told.items] == ["family"]
        finally:
            await main.dispose()
            await door.dispose()


async def test_calls_are_deleted_once_they_are_older_than_they_are_kept(kept):
    from nora.infra.sql.usage import KEPT, CallRow, SqlUsage

    old, new = a_call(), a_call()
    store = SqlUsage(kept.engine)
    await store.add_calls([
        CallRow(ModelCall(old.at - KEPT, "talking", "old", 1, "ok"), "family", "p"),
        CallRow(new, "family", "p")])
    assert await store.prune_all() == 1
    assert [row.model for row in await kept.rows()] == ["m"]


def test_the_upgrade_gives_up_on_the_claims_rather_than_hold_up_a_running_nora(clean_pg_url):
    config, engine = alembic_config(clean_pg_url), sa.create_engine(sync_url_for(clean_pg_url))
    command.downgrade(config, "0229_setting_request")
    try:
        with engine.begin() as nora:
            nora.execute(sa.text("LOCK TABLE graph_stimulus_claim IN ROW EXCLUSIVE MODE"))
            nora.execute(sa.text("SET LOCAL idle_in_transaction_session_timeout = '10s'"))
            with pytest.raises(sa.exc.OperationalError, match="lock timeout"):
                command.upgrade(config, "0230_model_usage")
        command.upgrade(config, "0230_model_usage")
    finally:
        engine.dispose()


async def test_only_a_stop_signal_makes_a_cancelled_call_a_restart(kept, monkeypatch):
    import signal

    from nora.app.stopping import until_stopped

    handlers = {}
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "add_signal_handler",
                        lambda sig, callback, *args: handlers.update({sig: (callback, args)}))
    monkeypatch.setattr(loop, "remove_signal_handler", lambda sig: handlers.pop(sig, None))

    async def running():
        with within(a_pass()), measured("talking", "model"):
            callback, args = handlers[signal.SIGTERM]
            loop.call_soon(callback, *args)
            await asyncio.Event().wait()

    assert await until_stopped(running())
    [call] = await kept.rows()
    assert (call.outcome, call.error_type) == ("failed", "restarted")


async def test_only_the_same_occurrences_in_the_same_unit_link_a_later_pass(kept):
    from dataclasses import replace

    from nora.app.usage import took_up
    from nora.app.usage_api import PassesQuery, UsageReads
    from nora.infra.sql.usage import SqlUsage

    start = a_call().at
    first = observation("generated")
    post = replace(first, source="social_item", graph_id="post")
    items = (first, post, replace(first, graph_id="second"))
    for i, (name, unit, agenda) in enumerate((
        ("first", "family", items), ("private", "family", items),
        ("near", "family", (*items[:-1], replace(items[-1], occurrence="later"))),
        ("away", "north", items), ("again", "family", tuple(reversed(items))),
        ("last", "family", items), ("empty", "family", ()), ("empty2", "family", ()),
    )):
        context = replace(a_pass(name, direct=name == "private", occasion="wake"), unit=unit)
        with within(context), took_up(name, agenda):
            record_usage(replace(a_call(), at=start + timedelta(minutes=i)))
    rows = await kept.rows()
    assert rows[1].wake_key is rows[1].wake_kinds is None
    reads = UsageReads(SqlUsage(kept.engine), "UTC", str)
    all_passes = (await reads.passes(PassesQuery(), None, 50)).items
    assert {p.id: p.taken_up_again.id if p.taken_up_again else None for p in all_passes} == {
        "first": "again", "near": None, "away": None, "again": "last", "last": None,
        "empty": None, "empty2": None}
    one = await reads.one("first")
    assert one.taken_up_again.began_at == start + timedelta(minutes=4)
    assert [(w.kind, w.count) for w in one.woken_by] == [("message", 2), ("post", 1)]
    assert (one.outcome, one.reason) == ("failed", "error")
    assert first.graph_id not in one.model_dump_json()


async def test_a_proactive_call_keeps_the_due_occurrence(scenario):
    from tests.infra.test_proactive_claims import seed_due
    from tests.infra.test_proactive_pass import ScriptedRunner, setup

    class MeasuringRunner(ScriptedRunner):
        async def invoke(self, **call):
            record_usage(a_call())
            return await super().invoke(**call)

    kept = Kept(scenario.engine)
    await seed_due(scenario)
    poller, _, _ = setup(scenario, MeasuringRunner(()))
    await poller.poll()
    [call] = await kept.rows()
    assert call.wake_key and call.wake_kinds == ["due"]


async def test_only_the_triggering_message_can_link_answers_and_a_late_helper_cannot(kept):
    from dataclasses import replace

    from nora.app.usage_api import UsageReads
    from nora.infra.sql.usage import SqlUsage
    from nora.memory import record_pass_started_by

    start = a_call().at
    for i, name in enumerate(("first", "second", "first", "private", "other")):
        with within(a_pass(name, direct=name == "private")):
            await record_pass_started_by("generated" if name != "other" else None)
            record_usage(replace(a_call(), at=start + timedelta(seconds=i),
                                 job="helping" if i == 2 else "talking"))
    rows = await kept.rows()
    assert rows[3].wake_key is rows[3].wake_kinds is None
    reads = UsageReads(SqlUsage(kept.engine), "UTC", str)
    first = await reads.one("first")
    assert [(w.kind, w.count) for w in first.woken_by] == [("message", 1)]
    assert first.taken_up_again.id == "second"
    assert first.reason is None
    assert (await reads.one("second")).taken_up_again is None
    assert (await reads.one("other")).woken_by is None
