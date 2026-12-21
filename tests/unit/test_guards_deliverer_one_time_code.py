"""A one-time code's delivery failures never log its challenge or its code."""

import pytest

from nora.agent.guards import Deliverer
from nora.doctrine.loader import DoctrineStore
from nora.domain.audience import ONE_TIME_CODE
from nora.domain.models import ConversationTarget
from nora.obs.metrics import Metrics
from nora.testing import FakeRecordStore
from tests.fakes import SinkSender
from tests.test_doctrine_loader import write

CHALLENGE = "0f6c1d2e-challenge-canary"


@pytest.mark.parametrize("broken", ["append", "send", "set_delivery_outcome"])
async def test_a_one_time_code_failure_logs_no_challenge(tmp_path, monkeypatch, caplog, broken):
    """The tag names the code's challenge, and an error may quote the row: neither is logged."""
    doctrine_dir = tmp_path / "doctrine"
    doctrine_dir.mkdir()
    write(doctrine_dir, "constraints.md", name="guardrails", order=40, body="# Guardrails\nKind.")
    doctrine = DoctrineStore(doctrine_dir, canary="CANARY-1", display_name="Nora",
                             metrics=Metrics()).get()

    async def boom(*a, **kw):
        raise RuntimeError(f"row for otp-{CHALLENGE} failed")

    store, sink = FakeRecordStore(), SinkSender()
    monkeypatch.setattr(sink if broken == "send" else store, broken, boom)
    deliverer = Deliverer(
        store=store, adapter=sink, target=ConversationTarget("signal", "aci-1", "direct"),
        doctrine=doctrine, canary="CANARY-1", tag_id=f"otp-{CHALLENGE}", nora_sender_id="nora",
        message_cap=1, audience=ONE_TIME_CODE, metrics=Metrics(),
    )
    with caplog.at_level("DEBUG"):
        await deliverer.deliver("Your code is 123456")
    assert caplog.records
    assert CHALLENGE not in caplog.text and "123456" not in caplog.text
