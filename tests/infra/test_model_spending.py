"""The month's spending limit through the real wire gates and a real PostgreSQL count."""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import json
import logging
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import httpx
import pytest
import sqlalchemy as sa

from nora.agent import factory
from nora.agent.run_budget_transport import gate_client
from nora.agent.web_browse import BrowseSettings, WebBrowseRunner, _Budget
from nora.app.composition_media import _direct_describer_clients
from nora.app.composition_models import lane, model_spending
from nora.app.raw_clients import _AgentCompletionClient, _StructuredCompletionClient
from nora.domain.model_spending import (
    ModelPrice,
    ModelSpending,
    SpendingRefusedError,
    background_work,
)
from nora.domain.run_budget import RunBudget, RunBudgetError, active_run_budget
from nora.infra.embedder import EmbedderUnavailableError, LlamaEmbedder
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.model_spending import MODEL_SPENDING, SqlModelSpending
from nora.infra.vision.client import VisionClient
from nora.obs.metrics import Metrics
from tests.builders import override_config
from tests.unit.bedrock_wire import NOVA, BedrockWire, answer, made_up_sign_in

DECEMBER = datetime(2026, 12, 31, 23, 59, tzinfo=UTC)
#: One dollar for each input token, a tenth when cached, two for each output token.
PRICE = ModelPrice(Decimal(1_000_000), Decimal(100_000), Decimal(2_000_000))
PLENTY = 1_000_000
USAGE = {"prompt_tokens": 11, "completion_tokens": 4, "total_tokens": 15,
         "prompt_tokens_details": {"cached_tokens": 10}}
REAL_COST = Decimal(1 + 1 + 8)
HELLO = [{"role": "user", "content": "hi"}]


@pytest.fixture
async def engine(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    yield engine
    await engine.dispose()


def spending(engine, *, limit=PLENTY, share="0.8", prices=None, metrics=None,
             clock=lambda: DECEMBER) -> ModelSpending:
    return ModelSpending(
        SqlModelSpending(engine), limit=Decimal(limit), background_share=Decimal(share),
        prices=prices or {"m": PRICE, NOVA: PRICE}, metrics=metrics or Metrics(), clock=clock)


async def rows(engine) -> dict[date, Decimal]:
    async with engine.connect() as conn:
        found = await conn.execute(sa.select(MODEL_SPENDING.c.month, MODEL_SPENDING.c.usd).where(
            MODEL_SPENDING.c.database_name == sa.func.current_database()))
        return dict(found.all())


async def spent(engine) -> Decimal:
    return sum((await rows(engine)).values(), Decimal(0))


class Wire:
    """A chat-completions server: each attempt gets the next reply, the last one repeated."""

    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies) or [httpx.Response(200, json={
            "id": "c", "object": "chat.completion", "created": 1, "model": "m",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": "{}"}}], "usage": USAGE})]
        self.bodies: list[bytes] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.bodies.append(request.content)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, BaseException):
            raise reply
        return reply

    @property
    def http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self))

    def client(self, limit: ModelSpending | None) -> Any:
        return factory.create_client(base_url="https://generated.invalid/v1", api_key="generated",
                                     http_client=self.http, spending=limit)

    def largest(self, max_tokens: int = 100) -> Decimal:
        return Decimal(sum(len(body) + 2 * max_tokens for body in self.bodies))


class Chunks(httpx.AsyncByteStream):
    """A streamed answer that may break or hang after its chunks."""

    def __init__(self, *events: Any, end: BaseException | None = None, hang: bool = False) -> None:
        self.events, self.end, self.hang = events, end, hang

    async def __aiter__(self):
        for event in self.events:
            yield b"data: " + (event if isinstance(event, bytes) else json.dumps(event).encode()) \
                + b"\n\n"
        if self.hang:
            await asyncio.Event().wait()
        if self.end is not None:
            raise self.end


def _piece(text: str | None = None, *, usage: Any = None) -> dict[str, Any]:
    return {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": "m",
            "choices": [] if text is None else [{"index": 0, "delta": {"content": text}}],
            "usage": usage}


def streamed(*events: Any, **kw: Any) -> httpx.Response:
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          stream=Chunks(*events, **kw))


async def ask(client: Any, **kw: Any) -> Any:
    return await client.chat.completions.create(
        **{"model": "m", "max_tokens": 100, "messages": HELLO, **kw})


async def read(client: Any) -> None:
    async for _ in await ask(client, stream=True):
        pass


# ---- the count ---------------------------------------------------------------------------


async def test_twenty_calls_at_once_never_pass_the_limit(engine):
    """Each is its own process's gate; the first hundred of the limit is already spent."""
    price = {"m": ModelPrice(Decimal(0), Decimal(0), Decimal(1_000_000))}
    await spending(engine, limit=170, prices=price).admit(
        model="m", input_bytes=1, output_ceiling=100)
    results = await asyncio.gather(*(
        spending(engine, limit=170, prices=price).admit(
            model="m", input_bytes=1, output_ceiling=10)
        for _ in range(20)), return_exceptions=True)
    refused = [r for r in results if isinstance(r, SpendingRefusedError)]
    assert len(refused) == 13 and len(results) - len(refused) == 7
    assert await spent(engine) == 170


async def test_a_months_first_call_larger_than_the_limit_is_refused(engine):
    with pytest.raises(SpendingRefusedError, match="2026-12"):
        await spending(engine, limit=10).admit(model="m", input_bytes=11, output_ceiling=0)
    assert await rows(engine) == {}


async def test_a_new_month_and_a_raised_limit_count_at_the_next_call(engine):
    now = [DECEMBER]
    gate = spending(engine, limit=10, clock=lambda: now[0])
    call = {"model": "m", "input_bytes": 10, "output_ceiling": 0}
    held = await gate.admit(**call)
    with pytest.raises(SpendingRefusedError):
        await gate.admit(**call)
    await spending(engine, limit=20).admit(**call)
    now[0] = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)
    await gate.admit(**call)
    # An answer that arrives after midnight settles the month its call was admitted in.
    await gate.settle(held, input_tokens=1, output_tokens=0)
    assert await rows(engine) == {date(2026, 12, 1): 11, date(2027, 1, 1): 10}


async def test_a_copied_database_neither_spends_nor_refuses_on_its_sources_count(engine):
    async with engine.begin() as conn:
        await conn.execute(sa.insert(MODEL_SPENDING).values(
            database_name="the_source", month=date(2026, 12, 1), usd=1000))
    await spending(engine, limit=10).admit(model="m", input_bytes=10, output_ceiling=0)
    async with engine.connect() as conn:
        assert dict((await conn.execute(sa.select(
            MODEL_SPENDING.c.database_name, MODEL_SPENDING.c.usd))).all()) == {
                "the_source": 1000, await conn.scalar(sa.select(sa.func.current_database())): 10}


async def test_background_stops_at_its_share_while_conversation_goes_on(engine, caplog):
    metrics = Metrics()
    gate = spending(engine, limit=100, metrics=metrics)
    call = {"model": "m", "output_ceiling": 0}
    with background_work():
        await gate.admit(input_bytes=79, **call)
        for _ in range(2):
            with pytest.raises(SpendingRefusedError):
                await gate.admit(input_bytes=2, **call)
    await gate.admit(input_bytes=21, **call)
    for _ in range(2):
        with pytest.raises(SpendingRefusedError):
            await gate.admit(input_bytes=1, **call)
    # The operator hears of each mark once, however many calls follow.
    assert [record.levelno for record in caplog.records
            if record.name == "nora.model_spending"] == [logging.WARNING, logging.ERROR]
    exported = metrics.render()
    assert 'nora_model_calls_refused_total{reason="background_share"} 2.0' in exported
    assert 'nora_model_calls_refused_total{reason="limit"} 2.0' in exported
    assert "nora_model_spending_limit_ratio 1.0" in exported


async def test_a_count_that_cannot_be_reached_refuses_the_call():
    nowhere = create_sql_engine("postgresql+asyncpg://nobody@127.0.0.1:1/none")
    wire = Wire()
    try:
        with pytest.raises(SpendingRefusedError, match="could not be reached"):
            await ask(wire.client(spending(nowhere)))
    finally:
        await nowhere.dispose()
    assert wire.bodies == []


# ---- what one attempt costs --------------------------------------------------------------


@pytest.mark.parametrize("stream", [False, True])
async def test_a_finished_call_ends_at_its_real_cost(engine, stream):
    wire = Wire(*([streamed(_piece("hi"), _piece(usage=USAGE), b"[DONE]")] if stream else []))
    client = wire.client(spending(engine))
    await (read(client) if stream else ask(client))
    assert await rows(engine) == {date(2026, 12, 1): REAL_COST}


async def test_a_compressed_answer_is_read_too(engine):
    body = json.dumps({"choices": [], "usage": USAGE}).encode()

    class Zipped(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield gzip.compress(body)

    wire = Wire(httpx.Response(200, stream=Zipped(), headers={
        "content-type": "application/json", "content-encoding": "gzip"}))
    await ask(wire.client(spending(engine)))
    assert await spent(engine) == REAL_COST


@pytest.mark.parametrize("ending", ["killed", "timeout", "broken", "no usage", "server error"])
async def test_a_call_that_never_reports_stays_at_its_largest_cost(engine, ending):
    reply = {
        "killed": lambda: streamed(_piece("hi"), hang=True),
        "timeout": lambda: httpx.ReadTimeout("generated"),
        "broken": lambda: streamed(_piece("hi"), end=httpx.ReadError("generated")),
        "no usage": lambda: streamed(_piece("hi"), b"[DONE]"),
        "server error": lambda: httpx.Response(500, json={"error": "generated"}),
    }[ending]()
    wire = Wire(reply)
    client = wire.client(spending(engine)).with_options(max_retries=0)
    if ending == "no usage":
        await read(client)
    else:
        with pytest.raises(Exception):  # noqa: B017 — each ending has its own error
            await asyncio.wait_for(read(client), 1 if ending == "killed" else 10)
    assert len(wire.bodies) == 1
    assert await spent(engine) == wire.largest() > REAL_COST


@pytest.mark.parametrize("reply", [
    httpx.Response(429, json={"error": "slow down"}, headers={"retry-after-ms": "1"}),
    httpx.ConnectError("generated"),
])
async def test_an_attempt_no_model_ran_costs_nothing_and_its_retry_is_its_own(engine, reply):
    wire = Wire(reply, *Wire().replies)
    await ask(wire.client(spending(engine)))
    assert len(wire.bodies) == 2
    assert await spent(engine) == REAL_COST


async def test_a_refused_call_is_not_sent_again_and_not_an_outage(engine):
    metrics, wire = Metrics(), Wire()
    with pytest.raises(SpendingRefusedError) as refused:
        await ask(wire.client(spending(engine, limit=1, metrics=metrics)))
    assert isinstance(refused.value, RunBudgetError)
    assert wire.bodies == []
    assert 'nora_model_calls_refused_total{reason="limit"} 1.0' in metrics.render()


async def test_a_call_without_an_output_ceiling_or_a_price_is_refused(engine):
    wire = Wire()
    client = wire.client(spending(engine))
    with pytest.raises(SpendingRefusedError, match="output ceiling"):
        await client.chat.completions.create(model="m", messages=HELLO)
    with pytest.raises(SpendingRefusedError, match="'other' has no price"):
        await ask(client, model="other")
    assert wire.bodies == [] and await rows(engine) == {}


async def test_no_limit_writes_nothing_and_changes_no_request(engine, example_config):
    statements: list[str] = []
    sa.event.listen(engine.sync_engine, "before_cursor_execute",
                    lambda *args: statements.append(args[2]))
    cfg = example_config
    assert model_spending(cfg, engine, Metrics()) is None
    free = {"m": ModelPrice(Decimal(0), Decimal(0), Decimal(0))}
    sent = []
    for limit in (None, spending(engine, prices=free), spending(engine)):
        wire = Wire()
        before = len(statements)
        await ask(wire.client(limit))
        sent.append((wire.bodies, len(statements) - before))
    assert sent[0] == sent[1] == (sent[2][0], 0)
    assert sent[2][1] > 0 and await spent(engine) == REAL_COST


# ---- the run budget of an evaluation -----------------------------------------------------


@pytest.mark.parametrize("limited", [False, True])
async def test_an_evaluations_own_budget_counts_alone_and_with_the_limit(engine, limited):
    wire = Wire()
    client = wire.client(spending(engine) if limited else None)
    budget = RunBudget(max_requests=1, max_output_tokens=1000)
    token = active_run_budget.set(budget)
    try:
        client = gate_client(client)  # browsing and the raw clients meet the budget at the call
        await ask(client)
        with pytest.raises(RunBudgetError, match="model requests"):
            await ask(client)
    finally:
        active_run_budget.reset(token)
    assert (budget.input_tokens, budget.output_tokens, len(wire.bodies)) == (11, 4, 1)
    assert await spent(engine) == (REAL_COST if limited else 0)


async def test_the_limit_refuses_under_a_run_budget_with_room_left(engine):
    wire = Wire()
    token = active_run_budget.set(RunBudget(max_requests=9, max_output_tokens=1000))
    try:
        with pytest.raises(SpendingRefusedError):
            await ask(wire.client(spending(engine, limit=1)))
    finally:
        active_run_budget.reset(token)
    assert wire.bodies == []


# ---- every way a model is called ---------------------------------------------------------


async def _by_address(wire: Wire, limit: ModelSpending) -> None:
    models = factory.ModelSource(client=wire.client(limit), spec=factory.ModelSpec(
        model="m", max_tokens=100, temperature=0.0))
    async for _ in models.create().stream([{"role": "user", "content": [{"text": "hi"}]}]):
        pass


async def _raw(wire: Wire, limit: ModelSpending) -> None:
    await _StructuredCompletionClient(
        client=wire.client(limit), model="m", max_tokens=100, temperature=0.0,
        timeout_seconds=10, reasoning_effort="none").complete(system="s", prompt="p")


async def _raw_agent(wire: Wire, limit: ModelSpending) -> None:
    client = _AgentCompletionClient(
        base_url="https://generated.invalid/v1", api_key="generated", model="m", max_tokens=100,
        temperature=0.0, timeout_seconds=10, reasoning_effort="none", agent_name="reaction",
        spending=limit)
    client._provider.client_args["http_client"] = wire.http
    await client.complete(system="s", prompt="p")


async def _browsing(wire: Wire, limit: ModelSpending) -> None:
    runner = WebBrowseRunner(client=wire.client(limit), model="m", max_tokens=100,
                             settings=BrowseSettings(), manager=None)  # type: ignore[arg-type]
    await runner._ask(_Budget(9, 1000, 100_000), "s", "p", 100)


async def _picture(wire: Wire, limit: ModelSpending) -> None:
    await VisionClient(
        client=wire.client(limit), model="m", max_tokens=100, reasoning_effort="none",
        max_bytes=1000, timeout_seconds=10, loop_timeout_seconds=100,
    ).describe(data=b"generated", media_type="image/png")


@pytest.mark.parametrize("call", [_by_address, _raw, _raw_agent, _browsing, _picture])
async def test_every_chat_call_asks_the_count(engine, call):
    reply = [streamed(_piece("hi"), _piece(usage=USAGE), b"[DONE]")]
    streams = call in (_by_address, _raw_agent)
    wire, metrics = Wire(*(reply if streams else [])), Metrics()
    with contextlib.suppress(Exception):  # reading a picture answers unavailable instead
        await call(wire, spending(engine, limit=1, metrics=metrics))
    # Asked once: neither the SDK, the agent loop nor the caller tries a refused call again.
    assert 'nora_model_calls_refused_total{reason="limit"} 1.0' in metrics.render()
    assert wire.bodies == [] and await spent(engine) == 0
    wire = Wire(*(reply if streams else []))
    await call(wire, spending(engine))
    assert len(wire.bodies) == 1 and await spent(engine) == REAL_COST


async def test_bedrock_asks_the_count(engine, monkeypatch, tmp_path):
    made_up_sign_in(monkeypatch, tmp_path)
    usage = {"inputTokens": 1, "cacheReadInputTokens": 10, "outputTokens": 4, "totalTokens": 15}
    params = {"max_tokens": 100, "temperature": 0.7, "tool_choice": "auto",
              "reasoning_effort": "none"}

    async def call(wire: BedrockWire) -> None:
        model = wire.connection.model(model_id=NOVA, params=params)
        async for _ in model.stream([{"role": "user", "content": [{"text": "hi"}]}]):
            pass

    refusing = BedrockWire(answer({"text": "hi"}), spending=spending(engine, limit=1))
    with pytest.raises(SpendingRefusedError):
        await call(refusing)
    with pytest.raises(SpendingRefusedError, match="outside a model call"):
        refusing.connection.client.converse(modelId=NOVA, messages=[])
    assert refusing.requests == [] and await spent(engine) == 0

    wire = BedrockWire(answer({"text": "hi"}, usage=usage), (429, "ThrottlingException"),
                       answer({"text": "hi"}, usage=None), spending=spending(engine))
    await call(wire)
    assert await spent(engine) == REAL_COST
    with pytest.raises(Exception, match="429"):
        await call(wire)
    assert await spent(engine) == REAL_COST
    await call(wire)
    assert await spent(engine) == REAL_COST + wire.sizes[-1] + 200


async def test_embeddings_ask_the_count(engine):
    embedder = LlamaEmbedder("http://127.0.0.1:1", spending=spending(engine, limit=1), model="m")
    with pytest.raises(EmbedderUnavailableError, match="model spending"):
        await embedder.embed_document("hi")
    # A free embedder at home goes on to its server, and nothing is counted.
    free = {"m": ModelPrice(Decimal(0), Decimal(0), Decimal(0))}
    embedder = LlamaEmbedder("http://127.0.0.1:1", model="m",
                             spending=spending(engine, limit=1, prices=free))
    with pytest.raises(EmbedderUnavailableError, match="ClientConnectorError"):
        await embedder.embed_document("hi")
    assert await rows(engine) == {}


async def test_the_composed_clients_carry_the_configured_limit(engine, example_config):
    """What composition builds from `[model_spending]` refuses on every client it hands out."""
    cfg = override_config(example_config, {
        "media.describe.image.provider": "kimi", "media.describe.image.model": "m",
        "media.describe.image.api_key_env": "OMNIROUTE_API_KEY"})
    limit = spending(engine, limit=1, prices={"m": PRICE})
    wiring = lane(cfg, limit)
    clients = {"tag": wiring.client, "vision": wiring.model_client_for("vision"),
               **_direct_describer_clients(cfg, limit)}
    assert len(clients) >= 3
    for client in clients.values():
        with pytest.raises(SpendingRefusedError):
            await ask(client)
