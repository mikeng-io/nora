"""Telegram's app-side adapter for the shared platform contract suites.

Telegram has no direct mode: its adapter is the shared `BridgeAdapter`, so the
implementation under contract is that client, the real telegram bridge's action
API and the Bot API stand-in behind it, on a real Postgres action ledger."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
import redis.asyncio as aioredis
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from nora.domain.actions import ActionOwner
from nora.domain.models import ConversationTarget
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.schema import MESSAGES
from nora.platform.bridge.client import BridgeAdapter, BridgeEndpoint
from nora.platform.bridge.serving import bridge_services
from nora.platform.telegram.bot_api import BotApi
from nora.platform.telegram.bridge import TelegramBridge, TelegramBridgeConfig
from nora.testing.telegram_bot_api import FakeBotApi
from nora.web.v1.services import issue_service_credential

TOKEN = "7000000001:GENERATEDfakeTokenValue_0123456789abc"  # noqa: S105 — generated
BEARER, RECOGNISER = issue_service_credential()
GROUP_ID = -1009000000001
TELEGRAM_GROUP = ConversationTarget("telegram", str(GROUP_ID), "group")


@pytest.fixture
def telegram_database(request: Any) -> str | None:
    """A Postgres URL only for the telegram case: the other implementations need no database,
    and the database fixture cannot be set up from inside a running event loop."""
    params = getattr(request.node, "callspec", None)
    if params is None or "telegram" not in params.params.values():
        return None
    return request.getfixturevalue("clean_pg_url")


@asynccontextmanager
async def telegram_adapter(
    aiohttp_server: Any, database_url: str, tmp_path: Path, *,
    refusal: tuple[int, str, int | None] | None = None,
) -> AsyncIterator[BridgeAdapter]:
    """An adapter whose Telegram accepts every send, or refuses each with `refusal`."""
    fake = FakeBotApi(token=TOKEN)
    fake.add_chat({"id": GROUP_ID, "type": "supergroup", "title": "Sample"})
    if refusal is not None:
        fake.refuse_next.extend([refusal] * 50)
    api_url = str((await aiohttp_server(fake.app())).make_url("")).rstrip("/")
    engine = create_async_engine(database_url)
    bridge = TelegramBridge(
        TelegramBridgeConfig(
            account_key="tg-contract", services=bridge_services(RECOGNISER), bot_token=TOKEN,
            api_base=api_url,
            port=0, redis_url="redis://127.0.0.1:1", database_url=database_url,
            journal_path=tmp_path / "telegram.jsonl", projection_dir=tmp_path,
            correlation_key=b"generated-correlation-key", key_version=1),
        api=BotApi(TOKEN, base_url=api_url),
        redis_client=aioredis.from_url("redis://127.0.0.1:1"),  # actions never touch Redis
        store=SqlBridgeStore(engine))
    bridge_url = str((await aiohttp_server(bridge.routes())).make_url("")).rstrip("/")
    async with engine.begin() as conn:
        row = (await conn.execute(sa.insert(MESSAGES).values(
            platform="telegram", conversation_id=str(GROUP_ID), conversation_type="group",
            sender_id="7000000001", ts=1, body="pending", is_nora=1,
            delivery_status="pending", raw_json=json.dumps({"tag_id": "tag-contract"}))
            .returning(MESSAGES.c.id))).scalar_one()
    root = BridgeAdapter("telegram", BridgeEndpoint(bridge_url, BEARER))
    try:
        yield root.bind_owner(ActionOwner(kind="live_invocation", id=str(row)))
    finally:
        await root.close()
        await bridge.close()
        await bridge.redis.aclose()
        await engine.dispose()
