"""A room tells the place form whether it can take a saved place."""

from __future__ import annotations

from typing import Any

import pytest

from nora.domain.identity import room_handle
from nora.domain.rollup import room_key
from tests.web.test_management_reads_api import HEADERS_A, _seed_two_people_world


@pytest.mark.parametrize("shares", [True, False, None])
async def test_a_room_says_whether_it_takes_a_place_and_an_unread_answer_is_partial_not_no(
    aiohttp_client: Any, shares: bool | None,
) -> None:
    async def _shares(person: str, rooms: Any) -> dict[tuple[str, str], bool | None]:
        assert person == "alice"
        return dict.fromkeys(rooms, shares)

    app, *_, room_a, _room_b = await _seed_two_people_world(_shares)
    client = await aiohttp_client(app)
    path = "/v1/management/rooms"
    listed = await (await client.get(path, headers=HEADERS_A)).json()
    one = await (
        await client.get(f"{path}/{room_handle(room_key(*room_a))}", headers=HEADERS_A)
    ).json()
    assert [item["shares_location"] for item in listed["payload"]["items"]] == [shares]
    assert one["payload"]["shares_location"] is shares
    failed = ["presence.places"] if shares is None else []
    for body in (listed, one):
        assert body["outcome"] == "ok"
        assert (body["from"]["complete"], body["from"]["failed"]) == (not failed, failed)
