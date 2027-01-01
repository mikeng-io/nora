"""A door asked by an MCP client of one person: the routes a test gives it, with the mask of
coordinates the running Nora gives hers."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any
from uuid import uuid4

from nora.agent.egress import mask_coordinates
from nora.domain.api import Caller, CallerKind
from nora.web.v1 import build_door

#: A made-up point, and what of it no answer to an MCP client may hold.
LAT, LNG = 123456 / 10_000, 789012 / 10_000
WHERE = f"{LAT:.4f}, {LNG:.4f}"
OF_A_POINT = ("12.34", "78.90")
HEADERS = {"Authorization": "Bearer generated-outside-token"}


def client_of(person: str, kinds: Iterable[str] = ()) -> Caller:
    return Caller(CallerKind.MCP, person_id=person, client_sign_in_id="generated-sign-in",
                  kinds=frozenset(kinds))


class Outside:
    """What an MCP client of `person` is answered."""

    def __init__(self, client: Any) -> None:
        self._client = client

    async def get(self, path: str) -> tuple[int, Any]:
        async with self._client.get(path, headers=HEADERS) as resp:
            return resp.status, await resp.json()

    async def items(self, path: str) -> list[dict[str, Any]]:
        status, body = await self.get(path)
        assert (status, body["outcome"]) == (200, "ok"), body
        items: list[dict[str, Any]] = body["payload"]["items"]
        return items

    async def query(self, contract: str, collection: str, **body: Any) -> tuple[int, Any]:
        async with self._client.post(f"/v1/{contract}/queries", headers=HEADERS, json={
                "collection": collection, **body}) as resp:
            return resp.status, await resp.json()

    async def submit(self, contract: str, kind: str, **fields: Any) -> tuple[int, Any]:
        async with self._client.post(f"/v1/{contract}/operations", headers=HEADERS, json={
                "id": str(uuid4()), "kind": kind, **fields}) as resp:
            return resp.status, await resp.json()


async def outside(
    aiohttp_client: Any, person: str, *, routes: Sequence[Any] = (),
    operations: Sequence[Any] = (), blobs: Sequence[Any] = (), kinds: Iterable[str] = (),
) -> Outside:
    caller = client_of(person, kinds)

    async def identify(_token: str) -> Caller:
        return caller

    return Outside(await aiohttp_client(build_door(
        routes=routes, operations=operations, blobs=blobs, identify=identify,
        record=lambda *_: None, trace_id=lambda: None, mask=mask_coordinates)))
