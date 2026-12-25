"""What the shared base gives a server beyond the door it wraps: its own health, the addresses at
its root, the operator by a recogniser of its own, and kinds it says it does not offer."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from aiohttp import web

from nora.domain.api import ContractName
from nora.web.v1 import CollectionRoute, build_part
from nora.web.v1.services import Services, issue_service_credential
from tests.web.api_part_example import (
    APP,
    FILE,
    LISTENER,
    NORA,
    MemberItem,
    MembersQuery,
    Platform,
    example_part,
)

CREDENTIAL, RECOGNISER = issue_service_credential()
OPERATOR, OPERATOR_RECOGNISER = issue_service_credential()


def _bearer(credential: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {credential}"}


def _services() -> Services:
    return Services([(APP, RECOGNISER)], operator=OPERATOR_RECOGNISER)


async def _ready(_request: web.Request) -> web.Response:
    return web.json_response({"ready": True})


async def test_readiness_asks_nobody_who_they_are_and_everything_else_does(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    client = await aiohttp_client(example_part(
        Platform(), tmp_path, _services(), root={"/ready": _ready}).app)

    assert (await client.get("/ready")).status == 200
    assert (await client.post("/ready")).status == 401
    assert (await client.get("/v1/system/health")).status == 401
    assert (await client.get("/v1/contract")).status == 401


@pytest.mark.parametrize("path", ["/v1/open", "/v1", "health"])
def test_nothing_of_a_contract_is_open_at_the_root(tmp_path: Path, path: str) -> None:
    with pytest.raises(ValueError, match="outside /v1"):
        example_part(Platform(), tmp_path, _services(), root={path: _ready})


async def test_the_operator_reads_health_with_a_credential_of_this_server(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    client = await aiohttp_client(example_part(Platform(), tmp_path, _services()).app)

    for credential, sees in ((OPERATOR, 200), (CREDENTIAL, 200),
                             (issue_service_credential()[0], 401)):
        answer = await client.get("/v1/system/health/session", headers=_bearer(credential))
        assert answer.status == sees
    assert (await client.get("/v1/voice/connections", headers=_bearer(OPERATOR))).status == 404


def test_a_service_and_the_operator_never_share_a_credential() -> None:
    with pytest.raises(ValueError, match="share one credential"):
        Services([(APP, RECOGNISER)], operator=RECOGNISER)


async def test_a_part_says_what_it_is_and_what_a_registration_limits(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    for more, about in (({}, "An example bridge"), ({"about": None}, "What one process of Nora's")):
        client = await aiohttp_client(
            example_part(Platform(), tmp_path, _services(), **more).app)
        document = await (await client.get("/v1/contract", headers=_bearer(CREDENTIAL))).json()

        assert document["info"]["description"].startswith(about)
        assert "contracts, collections and kinds" in document["components"]["securitySchemes"][
            "service"]["description"]


async def test_a_kind_that_is_not_offered_is_said_before_and_never_reaches_the_platform(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    platform = Platform()
    client = await aiohttp_client(example_part(platform, tmp_path, _services()).app)
    document = await (await client.get("/v1/contract", headers=_bearer(CREDENTIAL))).json()
    assert document["paths"]["/v1/platform/operations"]["post"]["x-nora-unsupported"] == ["vote"]

    answer = await client.post("/v1/platform/operations", headers=_bearer(CREDENTIAL), json={
        "id": str(uuid4()), "kind": "vote", "subject": "post/1", "choice": 1})

    assert (answer.status, (await answer.json())["outcome"]) == (200, "unsupported")
    assert platform.taken == []


async def test_a_service_reads_only_the_collections_it_is_registered_for(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    credential, recogniser = issue_service_credential()
    client = await aiohttp_client(example_part(
        Platform(), tmp_path, Services([(LISTENER, recogniser)])).app)

    members = await client.post("/v1/platform/queries", headers=_bearer(credential),
                                json={"collection": "members", "room": "room/1"})
    assert members.status == 200
    for path in ("/v1/voice/connections", "/v1/voice/connections/voice",
                 "/v1/platform/blobs/picture", "/v1/system/health"):
        answer = await client.get(path, headers=_bearer(credential))
        assert (answer.status, await answer.json()) == (404, {"error": "not_found"})


async def test_a_query_names_no_collection_its_service_is_not_registered_for(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    credential, recogniser = issue_service_credential()
    files_only = replace(LISTENER, collections=frozenset({"platform.blobs"}))
    client = await aiohttp_client(example_part(
        Platform(), tmp_path, Services([(files_only, recogniser)])).app)

    answer = await client.post("/v1/platform/queries", headers=_bearer(credential),
                               json={"collection": "members", "room": "room/1"})
    assert (answer.status, await answer.json()) == (404, {"error": "not_found"})
    file = await client.get("/v1/platform/blobs/picture", headers=_bearer(credential))
    assert (file.status, await file.read()) == (200, FILE)


def test_a_collection_the_server_does_not_serve_stops_its_start(tmp_path: Path) -> None:
    unserved = replace(LISTENER, collections=frozenset({"platform.rooms"}))
    with pytest.raises(ValueError, match=r"collection 'platform\.rooms', which this server"):
        example_part(Platform(), tmp_path, Services([(unserved, RECOGNISER)]))


def test_a_part_serves_its_own_health_and_only_that_as_health() -> None:
    route = CollectionRoute(
        contract=ContractName.PLATFORM, collection="members", stable_name="room_members",
        summary="List who is in a room.", item_type=MemberItem, callers=NORA,
        query_body_type=MembersQuery,
        query_handler=lambda _request: None)  # type: ignore[arg-type, return-value]
    with pytest.raises(ValueError, match="`system` `health` for itself"):
        build_part(services=_services(), health=route, record=lambda *_: None,
                   trace_id=lambda: None)


async def test_a_collection_without_a_list_is_asked_for_by_a_query_alone(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    client = await aiohttp_client(example_part(Platform(), tmp_path, _services()).app)

    assert (await client.get("/v1/platform/members", headers=_bearer(CREDENTIAL))).status == 404
    found = await client.post("/v1/platform/queries", headers=_bearer(CREDENTIAL),
                              json={"collection": "members", "room": "room/1"})
    assert (await found.json())["payload"]["items"][0] == {
        "id": "room/1/0", "name": "Example"}


def test_a_collection_that_nobody_can_ask_for_is_refused() -> None:
    with pytest.raises(ValueError, match="a query's alone"):
        CollectionRoute(contract=ContractName.PLATFORM, collection="members",
                        stable_name="room_members", summary="List who is in a room.",
                        item_type=MemberItem, callers=NORA)
