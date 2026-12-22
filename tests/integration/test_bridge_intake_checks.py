"""The bridge's check before it sends and Nora's owner, as a pair, on the real private door and a
real Postgres (docs/design/platform/README.md, «Inbound» 4): whatever odd event a bridge holds is
either set aside unsent or answered complete or rejected, never 400 or 503, so no broken event
holds the journal. Also: the queue route answers as it did, and a redirect is never followed."""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from sqlalchemy.ext.asyncio import create_async_engine

from nora.app.api import build_private_door, private_operations
from nora.app.bridge_reader import record_event, stream_name
from nora.domain.api import ContractName, ServiceRegistration
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.obs.metrics import Metrics
from nora.platform.bridge.envelope import Envelope
from nora.platform.bridge.intake import (
    EventSetAside,
    IntakeRefusedError,
    IntakeSettings,
    sendable,
)
from nora.web.v1.services import Services, issue_service_credential

pytestmark = pytest.mark.integration

REAL = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "bridge_envelopes.json")
                  .read_text())
BASES = [next(f for f in REAL if (f["platform"], f["kind"]) == key) for key in (
    ("discord", "message"), ("discord", "room"), ("signal", "message"), ("telegram", "message"))]
ACCOUNTS = sorted({(f["platform"], f["account_key"]) for f in BASES})
CREDENTIALS = {account: issue_service_credential() for account in ACCOUNTS}


def _deep(levels: int) -> Any:
    value: Any = "x"
    for _ in range(levels):
        value = [value]
    return value


ODD: list[Any] = [
    None, True, 0, -1, 2**63, 2**70, -(2**63) - 1, 1.5, float("nan"), float("inf"), "",
    "a\x00b", "\ud83d cut", "\U0001F600", "x" * 1000, "\\u0000", [], {}, [None],
    {"a": {"b": ["c"]}}, _deep(10), _deep(40),
]
_MISSING = object()


def _paths(fields: dict[str, Any]) -> Iterator[str]:
    for key, value in fields.items():
        yield key
        if key in ("message", "observation") and isinstance(value, dict):
            yield from (f"{key}.{inner}" for inner in value)


def _odd(base: dict[str, Any], path: str, value: Any) -> dict[str, Any]:
    fields = copy.deepcopy(base)
    *parents, last = path.split(".")
    node = fields
    for part in parents:
        node = node[part]
    if value is _MISSING:
        node.pop(last, None)
    else:
        node[last] = value
    return fields


@pytest.fixture
async def door(clean_pg_url, aiohttp_client):
    store = SqlBridgeStore(create_async_engine(clean_pg_url))
    services = Services([(ServiceRegistration(
        name=f"{platform}-bridge", contracts=frozenset({ContractName.INTAKE}),
        kinds=frozenset({"intake.event"}), sources=frozenset({platform}),
        platform_account=f"{platform}:{account}"), CREDENTIALS[(platform, account)][1])
        for platform, account in ACCOUNTS])
    client = await aiohttp_client(build_private_door(
        routes=(), metrics=Metrics(), token="", services=services,
        operations=private_operations(SimpleNamespace(bridge_runtime=SimpleNamespace(
            store=store)))))
    yield SimpleNamespace(store=store, client=client, url=str(client.server.make_url("")))
    await store._engine.dispose()


async def test_every_odd_event_is_set_aside_unsent_or_answered_complete_or_rejected(
    door, tmp_path,
) -> None:
    producers = {account: IntakeSettings(door.url, credential).producer(tmp_path / "j.log")
                 for account, (credential, _) in CREDENTIALS.items()}
    unsent = IntakeSettings("http://127.0.0.1:9", "unused").producer(tmp_path / "u.log")
    answers: dict[tuple[int, str], int] = {}
    held: list[str] = []
    try:
        for base in BASES:
            producer = producers[(base["platform"], base["account_key"])]
            for path in _paths(base):
                for value in [*ODD, _MISSING]:
                    try:
                        envelope = Envelope.from_fields(_odd(base, path, value))
                    except (AttributeError, KeyError, OverflowError, TypeError, ValueError):
                        continue  # the bridge's publisher can never hold this one
                    if not sendable(envelope):
                        with pytest.raises(EventSetAside):  # before any post: none could land
                            await unsent.hand_over(envelope)
                        continue
                    status, answer = await producer._post(envelope)
                    outcome = (answer or {}).get("outcome", "")
                    answers[(status, outcome)] = answers.get((status, outcome), 0) + 1
                    if (status, outcome) not in ((200, "complete"), (200, "rejected")):
                        held.append(f"{base['kind']} {path}={value!r:.40}: {status} {outcome}")
    finally:
        for producer in (*producers.values(), unsent):
            await producer.close()
    assert held == []
    assert answers.get((200, "rejected"), 0) > 50 and answers.get((200, "complete"), 0) > 10


async def test_the_loser_of_two_ids_posted_at_once_for_different_sources_ends_in_conflict(
    door, tmp_path,
) -> None:
    first = copy.deepcopy(BASES[0])
    other = _odd(first, "source_key", first["source_key"][:-1] + "9")
    producer = IntakeSettings(door.url, CREDENTIALS[(first["platform"], first["account_key"])][0]
                              ).producer(tmp_path / "j.log")
    envelopes = [Envelope.from_fields(f) for f in (first, other)]
    try:
        answers = await asyncio.gather(*(producer._post(e) for e in envelopes))
        outcomes = [(a or {}).get("outcome") for _, a in answers]
        assert outcomes.count("complete") == 1
        loser = envelopes[outcomes.index("complete") ^ 1]
        with pytest.raises(EventSetAside) as again:
            await producer.hand_over(loser)
    finally:
        await producer.close()
    assert again.value.reason == "source_conflict"


async def test_a_redelivered_first_seen_id_on_the_queue_route_is_new_as_before(door) -> None:
    envelope = Envelope.from_fields(BASES[0])
    entry = (stream_name(envelope.platform, envelope.account_key), "1-0")
    seen = []
    for _ in range(2):
        async with door.store._engine.begin() as conn:
            seen.append(await record_event(door.store, conn, envelope, entry=entry))
    assert [(r.event_id, r.is_new, r.open_work) for r in seen] == [
        (envelope.event_id, True, True), (envelope.event_id, True, True)]


async def test_a_redirect_is_never_followed_and_holds_the_journal(aiohttp_server, tmp_path):
    elsewhere: list[bytes] = []

    async def _keep(request: web.Request) -> web.Response:
        elsewhere.append(await request.read())
        return web.json_response({"outcome": "complete", "payload": {"event_id": "x"}})

    other = web.Application()
    other.router.add_post("/v1/intake/operations", _keep)
    target = await aiohttp_server(other)

    async def _redirect(_request: web.Request) -> web.Response:
        raise web.HTTPTemporaryRedirect(str(target.make_url("/v1/intake/operations")))

    nora = web.Application()
    nora.router.add_post("/v1/intake/operations", _redirect)
    door = await aiohttp_server(nora)
    producer = IntakeSettings(str(door.make_url("")), "unused").producer(tmp_path / "j.log")
    try:
        with pytest.raises(IntakeRefusedError):
            await producer.hand_over(Envelope.from_fields(BASES[0]))
    finally:
        await producer.close()
    assert (producer.refused, elsewhere) == ("redirected", [])
