"""A first account's code on its way through the real Signal bridge."""

import asyncio
import json
import uuid
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from nora.app.link_notices import DirectNotices
from nora.doctrine.loader import Doctrine
from nora.engagement.slots import ConversationSlots
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import BRIDGE_ACTION, MESSAGES
from nora.obs.metrics import Metrics
from nora.platform.bridge.client import BridgeAdapter
from tests.fixtures.http_sessions import close_http_sessions  # noqa: F401 - autouse
from tests.integration.test_signal_bridge_routes import (  # noqa: F401 — fixtures
    SENDER,
    _endpoint,
    _otp_owner,
    bridge_app,
    daemon,
)

pytestmark = pytest.mark.integration


async def test_a_first_accounts_code_leaves_for_the_chat_that_asked_and_rests_nowhere(
    bridge_app,  # noqa: F811
):
    """The way `FirstAccountChat` sends: to somebody no list admits, under its own challenge."""
    bridge, client, signal = bridge_app

    async def nobody(address: str) -> bool:
        return False

    _owner, cid = await _otp_owner(bridge, with_pending=False)
    adapter = BridgeAdapter("signal", _endpoint(client), dm_gate=nobody)
    engine = bridge.store._engine
    notices = DirectNotices(
        adapters={"signal": adapter}, records=SqlRecordStore(engine), canary="CANARY",
        doctrine_store=SimpleNamespace(get=lambda: Doctrine(
            sections=(), text="<nora_doctrine>otp</nora_doctrine>", doctrine_text="otp",
            sha256="deadbeef", runtime_context="", loaded_at=0.0)), metrics=Metrics(),
        slots=ConversationSlots(maxlen=1, spawn=asyncio.ensure_future))
    assert await notices.say_code("signal", SENDER, "type AB12-CD34-EF56 in the portal",
                                  hidden="type ····-····-···· in the portal",
                                  challenge_id=uuid.UUID(cid))
    assert await notices.say_in("signal", SENDER, "it is done")
    assert len(signal.sent) == 2 and "AB12-CD34-EF56" in json.dumps(signal.sent[0])
    async with engine.connect() as conn:
        rows = [dict(row) for table in (BRIDGE_ACTION, MESSAGES)
                for row in (await conn.execute(sa.select(table))).mappings()]
    assert "AB12" not in repr(rows) and len(rows) == 4
    await adapter.close()
