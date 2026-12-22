"""A one-time code sent through the real bridge leaves its challenge id out of every log field
and span attribute, and its code out of every row and stored hash: the challenge and the code
together sign someone in."""

import sqlalchemy as sa
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nora.doctrine.loader import Doctrine
from nora.domain.actions import ActionOwner
from nora.domain.audience import ONE_TIME_CODE
from nora.domain.ports import ConversationTarget
from nora.engagement.stages import deliver
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.bridge_store import request_hash
from nora.infra.sql.schema import BRIDGE_ACTION
from nora.obs.metrics import Metrics
from nora.platform.bridge.client import BridgeAdapter, BridgeEndpoint
from tests.infra.test_otp_sender import every_row
from tests.integration.test_signal_bridge_routes import (  # noqa: F401 — fixtures
    OWN,
    ROOM,
    _otp_owner,
    bridge_app,
    daemon,
)

_TEXT = "{} is your Nora sign-in code."


async def _send_code(bridge, client, code: str) -> str:
    """Deliver one code through the real bridge, bound to a real challenge; its id."""
    _owner, cid = await _otp_owner(bridge, with_pending=False)
    adapter = BridgeAdapter(
        "signal", BridgeEndpoint(base_url=str(client.make_url("")).rstrip("/"),
                                 token="test-token"))  # noqa: S106
    handle = deliver.build(
        store=SqlRecordStore(bridge.store._engine),
        adapter=adapter.bind_owner(ActionOwner(kind="otp_challenge", id=cid)),
        target=ConversationTarget("signal", ROOM, "group"),
        doctrine=Doctrine(sections=(), text="<nora_doctrine>otp</nora_doctrine>",
                          doctrine_text="otp", sha256="deadbeef", runtime_context="",
                          loaded_at=0.0),
        canary="CANARY", tag_id=f"otp-{cid}", nora_sender_id=OWN, conversation_id=ROOM,
        budgets={"message_send": 1}, terminal=frozenset(), metrics=Metrics(),
        audience=ONE_TIME_CODE, composer=None)
    try:
        assert await handle.deliverer.deliver(
            _TEXT.format(code), source=ONE_TIME_CODE,
            record_text=_TEXT.format("······")) is True
    finally:
        await adapter.close()
    return cid


async def test_a_bridge_code_send_names_no_challenge_in_logs_or_spans(
    bridge_app, caplog, monkeypatch,  # noqa: F811
) -> None:
    spans = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(spans))
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", provider)
    caplog.set_level("DEBUG")
    bridge, client, _daemon = bridge_app
    cid = await _send_code(bridge, client, "314159")
    finished = spans.get_finished_spans()
    assert finished and caplog.records
    assert not [s.name for s in finished if cid in str(dict(s.attributes or {}))]
    assert not [r.msg for r in caplog.records if cid in str(vars(r))]


async def test_a_bridge_code_send_leaves_its_code_in_no_row_and_no_stored_hash(
    bridge_app,  # noqa: F811
) -> None:
    bridge, client, signal = bridge_app
    await _send_code(bridge, client, "314159")
    assert "314159" in str(signal.sent)
    engine = bridge.store._engine
    assert "314159" not in await every_row(engine)
    async with engine.connect() as conn:
        stored, digest = (await conn.execute(sa.select(
            BRIDGE_ACTION.c.request, BRIDGE_ACTION.c.request_hash).where(
            BRIDGE_ACTION.c.owner_kind == "otp_challenge"))).one()
    assert digest == request_hash(stored)
    # What an attacker with the row would do: try every code against the stored hash.
    assert not [n for n in range(10**6)
                if request_hash({**stored, "text": _TEXT.format(f"{n:06d}")}) == digest]
