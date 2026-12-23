"""The operator sees how many events a bridge set aside, and the oldest's age, in the bridge's
health and in `system` (docs/design/platform/README.md, «Inbound» 4), and never their content."""

from __future__ import annotations

import json
from typing import Any

from aiohttp import web

from nora.domain.api import Caller, CallerKind, ReadRequest
from nora.domain.models import NormalizedMessage
from nora.domain.ports import AdapterHealth
from nora.obs.health_api import health_route
from nora.platform.bridge.client import BridgeAdapter, BridgeEndpoint
from nora.platform.bridge.envelope import Envelope, canonical_source_key, event_id
from nora.platform.bridge.intake import IntakeSettings, IntakeSpool
from nora.platform.bridge.journal import Journal
from nora.platform.bridge.rehydrate import message_to_dict
from nora.platform.bridge.service import JournalPublisher, hand_over_health

PRIVATE_LINE = "a line nobody should read in health"


def _envelope() -> Envelope:
    source = canonical_source_key("discord", "example-account", "100/200", "message", "1")
    return Envelope(
        platform="discord", account_key="example-account", kind="message", source_key=source,
        event_id=event_id(source, key=b"k", key_version=1), conversation_id="100/200",
        conversation_type="group", sender_id="300", sender_name=None, sent_ms=1,
        received_ms=1, queued_ms=1, time_quality="upstream",
        message=message_to_dict(NormalizedMessage(
            platform="discord", conversation_id="100/200", conversation_type="group",
            sender_id="300", sender_name=None, timestamp=1, body=PRIVATE_LINE, raw={})))


class _Store:
    async def stats(self) -> dict[str, int]:
        return {"messages": 0}


class _Doctrine:
    def get(self) -> Any:
        return type("D", (), {"sha256": "d" * 64})()


async def test_system_health_shows_the_set_aside_count_and_age_without_content(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    producer = IntakeSettings("http://nora.invalid", "unused").producer(tmp_path / "journal.log")
    producer.spool.set_aside(_envelope(), "broken", at_ms=0)
    publisher = JournalPublisher(journal=Journal(tmp_path / "journal.log"), producer=producer)

    async def _health(_request: web.Request) -> web.Response:
        return web.json_response(hand_over_health({"ok": True, "detail": None}, publisher))

    app = web.Application()
    app.router.add_get("/v1/health", _health)
    bridge = await aiohttp_client(app)
    adapter = BridgeAdapter("discord", BridgeEndpoint(str(bridge.server.make_url("")), "t"))
    try:
        route = health_route(adapters={"discord": adapter}, store=_Store(),
                             doctrine_store=_Doctrine())
        assert route.item_handler is not None
        read = await route.item_handler(ReadRequest(
            caller=Caller(kind=CallerKind.OPERATOR), item_id="platform.discord"))
    finally:
        await adapter.close()
    part = read.payload
    assert part is not None and part.set_aside == 1
    assert part.set_aside_oldest_seconds is not None and part.set_aside_oldest_seconds > 0
    assert PRIVATE_LINE not in json.dumps(part.model_dump())
    assert IntakeSpool(tmp_path / "journal.log.intake").set_aside_entries()  # kept by the bridge


async def test_system_health_counts_what_nora_keeps_of_the_queue_for_a_bridge_that_keeps_nothing(
) -> None:
    class _Adapter:
        def __init__(self, platform: str, own: int | None = None) -> None:
            self.platform, self._own = platform, own

        async def health(self) -> AdapterHealth:
            return AdapterHealth(platform=self.platform, connected=True, set_aside=self._own)

    async def queue() -> dict[str, tuple[int, float | None]]:
        return {"signal": (2, 60.0), "discord": (9, 9.0)}

    route = health_route(
        adapters={"signal": _Adapter("signal"), "discord": _Adapter("discord", own=1),
                  "telegram": _Adapter("telegram")},
        store=_Store(), doctrine_store=_Doctrine(), queue_set_aside=queue)
    assert route.list_handler is not None
    read = await route.list_handler(ReadRequest(caller=Caller(kind=CallerKind.OPERATOR)))
    parts = {part.id: (part.set_aside, part.set_aside_oldest_seconds)
             for part in read.payload.items}
    assert parts["platform.signal"] == (2, 60.0)
    assert parts["platform.discord"] == (1, None), "a bridge's own word stands"
    assert parts["platform.telegram"] == (None, None), "nobody measured it"
