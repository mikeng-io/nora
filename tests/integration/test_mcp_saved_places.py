"""What an MCP client may do about saved places, none of which it is told
(docs/design/api/clients.md «MCP»)."""

from __future__ import annotations

from typing import Any

from nora.location import place_operations_route, places_route
from tests.integration.test_saved_places import UNIT, World, _primary, save
from tests.integration.test_saved_places import world as world
from tests.web.outside_door import outside


async def test_an_mcp_client_saves_a_place_and_hears_no_place_of_anybodys(
    world: World, aiohttp_client: Any,
) -> None:
    client = await outside(
        aiohttp_client, "ada",
        routes=(places_route(world.places.reads, lambda _p, _r: "Family", _primary, lambda: UNIT),),
        operations=(place_operations_route(world.places.operations),),
        kinds=("intake.save_place", "intake.rename_place", "intake.remove_place"))
    ask = save()
    status, body = await client.submit("intake", "save_place", **{
        key: value for key, value in ask.items() if key not in ("id", "kind")})
    assert (status, body["outcome"]) == (200, "complete"), body
    assert "22.31" not in str(body) and "Climbing hall" not in str(body)
    place, revision = body["payload"]["subject"], body["payload"]["revision"]
    assert await world.names("ada") == ["Climbing hall"]
    assert (await client.get("/v1/presence/places"))[0] == 404
    assert (await client.get(f"/v1/presence/places/{place}"))[0] == 404
    _, body = await client.submit(
        "intake", "rename_place", subject=place, revision=revision, name="Wall")
    assert body["outcome"] == "complete", body
    _, body = await client.submit("intake", "remove_place", subject=place,
                                  revision=body["payload"]["revision"])
    assert (body["outcome"], await world.names("ada")) == ("complete", [])
