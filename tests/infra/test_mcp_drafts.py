"""The drafts an MCP client of their asker reads (docs/design/api/clients.md «MCP»)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from nora.conversation.domain.drafts import DraftRoom
from nora.domain.api import decode_cursor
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


async def test_no_page_of_drafts_or_cursor_tells_an_mcp_client_of_a_private_one(
    world: World, aiohttp_client: Any,
) -> None:
    chat, made = DraftRoom("portal", ADA), []
    for n, source in enumerate((None, chat, None, chat, chat)):
        world.now += timedelta(minutes=1)
        made.append(await world.propose(text=f"Draft {n}", source=source))
    shared = [str(made[2].id), str(made[0].id)]
    client = await outside(aiohttp_client, ADA, routes=world.routes)

    seen, cursors, after = [], [], ""
    while True:
        _, body = await client.get(f"/v1/graph/drafts?limit=1{after}")
        page = body["payload"]
        seen.append([item["id"] for item in page["items"]])
        if page["next_cursor"] is None:
            break
        cursors.append(decode_cursor(page["next_cursor"])["id"])
        after = f"&cursor={page['next_cursor']}"
    # The two newest are private, and the first page is as if they were not there.
    assert (seen, cursors) == ([[one] for one in shared], shared[:1])
    _, own = await world.ask("GET", "/v1/graph/drafts")
    assert len(own["payload"]["items"]) == len(made)
