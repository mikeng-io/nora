"""A one-time code sent through the real bridge leaves its challenge id out of every log field
and span attribute: the challenge and the code together sign someone in."""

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
from nora.obs.metrics import Metrics
from nora.platform.bridge.client import BridgeAdapter, BridgeEndpoint
from tests.integration.test_signal_bridge_routes import (  # noqa: F401 — fixtures
    OWN,
    ROOM,
    _otp_owner,
    bridge_app,
    daemon,
)


async def test_a_bridge_code_send_names_no_challenge_in_logs_or_spans(
    bridge_app, caplog, monkeypatch,  # noqa: F811
) -> None:
    spans = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(spans))
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", provider)
    caplog.set_level("DEBUG")
    bridge, client, _daemon = bridge_app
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
            "314159 is your Nora sign-in code.", source=ONE_TIME_CODE,
            record_text="······ is your Nora sign-in code.") is True
    finally:
        await adapter.close()
    finished = spans.get_finished_spans()
    assert finished and caplog.records
    assert not [s.name for s in finished if cid in str(dict(s.attributes or {}))]
    assert not [r.msg for r in caplog.records if cid in str(vars(r))]
