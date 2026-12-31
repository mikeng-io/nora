"""The drafts an MCP client of their asker reads (docs/design/api/clients.md «MCP»)."""

from __future__ import annotations

from typing import Any

from nora.conversation.domain.drafts import DraftRoom
from tests.infra.test_drafts import ADA, WORDS, World
from tests.infra.test_drafts import world as world
from tests.infra.test_item_registration import engine as engine
from tests.web.outside_door import outside


async def test_an_mcp_client_reads_no_draft_that_was_asked_for_in_private(
    world: World, aiohttp_client: Any,
) -> None:
    here = await world.propose()
    chat = await world.propose(text="Said in my chat", source=DraftRoom("portal", ADA))
    unseen = await world.propose(room="generated-lost")
    client = await outside(aiohttp_client, ADA, routes=world.routes, kinds=("intake.approval",))
    [told] = await client.items("/v1/graph/drafts")
    assert (told["id"], told["text"]) == (str(here.id), WORDS)
    assert "message" not in told and "message" in await world.shown(here)
    assert (await world.shown(chat))["text"] == "Said in my chat"
    for draft in (chat, unseen):
        _, body = await client.get(f"/v1/graph/drafts/{draft.id}")
        assert (body["outcome"], body["payload"]) == ("nothing_found", None)
    assert (await client.submit("intake", "approval", subject=str(here.id)))[0] == 404
