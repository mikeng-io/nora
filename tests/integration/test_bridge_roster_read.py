"""Who can read a room, as a bridge in another language answers: whole, or not known at all."""

from __future__ import annotations

from typing import Any

import pytest
from aiohttp import web

from nora.platform.bridge.calls import BridgeEndpoint
from nora.platform.bridge.client import BridgeRoster

pytestmark = pytest.mark.integration
ROOM, PHONE, LID = "120000000000000001@g.us", "+85290000101", "60000000000001"
MEMBER = {"id": PHONE, "name": None, "names": [], "accounts": [PHONE, LID], "bot": None}


def _page(*items: Any, **more: Any) -> dict[str, Any]:
    return {"outcome": "ok", "when": "2026-01-01T00:00:00Z",
            "payload": {"items": list(items), "next_cursor": None, "complete": True, **more}}


@pytest.mark.parametrize(("told", "known"), [
    (_page(MEMBER), (frozenset({PHONE, LID}),)),
    (_page(), ()),
    (_page({**MEMBER, "accounts": [PHONE, 7]}), None),
    (_page({**MEMBER, "accounts": [PHONE, ""]}), None),
    (_page({**MEMBER, "accounts": []}), None),
    (_page({**MEMBER, "accounts": PHONE}), None),
    (_page(PHONE), None),
    (_page(MEMBER, complete=False), None),
    (_page(MEMBER, items={}), None),
    ({"outcome": "nothing_found", "payload": None}, None),
    ({"outcome": "unavailable", "payload": None}, None),
    ("not json", None),
    (["a list"], None),
])
async def test_a_room_is_known_whole_or_not_at_all(aiohttp_server, told, known):
    async def queries(request: web.Request) -> web.Response:
        asked = await request.json()
        assert asked["room"] == ROOM
        if asked["collection"] == "rooms":
            return web.json_response(_page({"id": ROOM, "name": "Ridge walkers", "server": None}))
        if isinstance(told, str):
            return web.Response(text=told, content_type="application/json")
        return web.json_response(told)

    app = web.Application()
    app.router.add_post("/v1/platform/queries", queries)
    server = await aiohttp_server(app)
    endpoint = BridgeEndpoint(str(server.make_url("")), "generated-token")

    roster = await BridgeRoster("whatsapp", endpoint).roster(conversation_id=ROOM)

    assert (roster.available, roster.members) == (known is not None, known or ())
    assert roster.room_name == "Ridge walkers"
