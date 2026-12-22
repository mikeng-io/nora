"""`GET /v1/changes` against what a browser can be made to send: a session cookie opens a stream
only with proof it comes from the portal's own origin; the method, the body and a failed start
take nothing; and every reference in the contract document resolves."""

from __future__ import annotations

from typing import Any

import pytest
from aiohttp import web

from nora.app.api import build_public_door, public_routes
from nora.domain.api import SESSION_COOKIE_NAME, Caller, CallerKind
from nora.web.v1 import ChangesRoute, build_door
from tests.web.test_live_changes_api import HEADERS, TIMINGS, TOKEN, _noop, _world

PORTAL = "https://portal.example"
COOKIE = {"Cookie": f"{SESSION_COOKIE_NAME}={TOKEN}"}


async def _client(aiohttp_client: Any, *, portal_origin: str | None = PORTAL) -> tuple[Any, Any]:
    world = await _world()
    app = build_public_door(
        routes=public_routes(bindings=world["bindings"], sessions=world["sessions"]),
        metrics=world["metrics"], bindings=world["bindings"], sessions=world["sessions"],
        portal_origin=portal_origin, changes=ChangesRoute(hub=world["hub"], start=_noop,
                                                          stop=_noop),
    )
    return await aiohttp_client(app), world["hub"]


REFUSED = {
    "a foreign origin": {"Origin": "https://attacker.example"},
    "a cross-site navigation": {"Sec-Fetch-Site": "cross-site"},
    "a same-site navigation": {"Sec-Fetch-Site": "same-site"},
    "neither header": {},
    "the portal origin but cross-site": {"Origin": PORTAL, "Sec-Fetch-Site": "cross-site"},
    "same-origin but a foreign origin": {"Origin": "https://attacker.example",
                                         "Sec-Fetch-Site": "same-origin"},
    "a null origin": {"Origin": "null"},
}
ALLOWED = {
    "an EventSource from the portal": {"Sec-Fetch-Site": "same-origin"},
    "the portal origin": {"Origin": PORTAL},
    "both, agreeing": {"Origin": PORTAL, "Sec-Fetch-Site": "same-origin"},
}


@pytest.mark.parametrize("case", list(REFUSED))
async def test_a_cookie_without_proof_of_the_portal_origin_opens_nothing(
    aiohttp_client: Any, case: str,
) -> None:
    client, hub = await _client(aiohttp_client)
    for _ in range(TIMINGS.per_person + 1):  # no refusal takes a slot
        resp = await client.get("/v1/changes", headers={**COOKIE, **REFUSED[case]})
        assert resp.status == 403 and await resp.json() == {"error": "forbidden"}
    held = [await client.get("/v1/changes", headers={**COOKIE, **ALLOWED["the portal origin"]})
            for _ in range(TIMINGS.per_person)]
    assert [r.status for r in held] == [200] * TIMINGS.per_person
    for resp in held:
        resp.close()
    await hub.shutdown()


@pytest.mark.parametrize("case", list(ALLOWED))
async def test_a_cookie_from_the_portal_origin_opens_a_stream(aiohttp_client: Any, case: str,
                                                              ) -> None:
    client, hub = await _client(aiohttp_client)
    resp = await client.get("/v1/changes", headers={**COOKIE, **ALLOWED[case]})
    assert resp.status == 200
    resp.close()
    await hub.shutdown()


async def test_a_door_with_cookies_and_no_portal_origin_refuses_every_cookie_stream(
    aiohttp_client: Any,
) -> None:
    client, hub = await _client(aiohttp_client, portal_origin=None)
    for headers in ALLOWED.values():
        assert (await client.get("/v1/changes", headers={**COOKIE, **headers})).status == 403
    bearer = await client.get("/v1/changes", headers={**HEADERS, **REFUSED["a foreign origin"]})
    assert bearer.status == 200  # a bearer token is not sent by a browser on its own
    bearer.close()
    await hub.shutdown()


async def test_another_method_or_a_body_opens_nothing(aiohttp_client: Any) -> None:
    client, hub = await _client(aiohttp_client)
    for method in ("HEAD", "OPTIONS", "POST", "PUT", "DELETE"):
        assert (await client.request(method, "/v1/changes", headers=HEADERS)).status == 405
    assert (await client.get("/v1/changes", headers=HEADERS, data=b"x")).status == 400
    assert hub._total == 0
    await hub.shutdown()


async def test_a_stream_whose_response_fails_to_start_frees_its_slot(
    aiohttp_client: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, hub = await _client(aiohttp_client)
    real = web.StreamResponse.prepare

    async def failing(self: web.StreamResponse, request: web.BaseRequest) -> Any:
        if self.headers.get("Content-Type") == "text/event-stream":
            raise ConnectionResetError("synthetic start failure")
        return await real(self, request)

    monkeypatch.setattr(web.StreamResponse, "prepare", failing)
    for _ in range(TIMINGS.per_person + 1):
        assert (await client.get("/v1/changes", headers=HEADERS)).status == 500
    assert hub._total == 0 and hub._per_person == {}
    await hub.shutdown()


def _refs(node: Any) -> list[str]:
    if isinstance(node, dict):
        own = [node["$ref"]] if "$ref" in node else []
        return own + [r for v in node.values() for r in _refs(v)]
    if isinstance(node, list):
        return [r for v in node for r in _refs(v)]
    return []


async def test_every_reference_in_the_contract_document_resolves(aiohttp_client: Any) -> None:
    client, _ = await _client(aiohttp_client)
    doc = await (await client.get("/v1/contract", headers=HEADERS)).json()
    schemas = doc["components"]["schemas"]
    refs = _refs(doc)
    assert "#/components/schemas/changes.notice" in refs
    assert [r for r in refs if r.removeprefix("#/components/schemas/") not in schemas] == []
    notice = schemas["changes.notice"]["properties"]
    assert notice["collection"]["enum"] == ["documents", "revisions"]
    kind = schemas[notice["kind"]["$ref"].removeprefix("#/components/schemas/")]
    assert kind["enum"] == ["content_changed", "access_changed"]
    get = doc["paths"]["/v1/changes"]["get"]
    assert get["description"].startswith("Open the stream first, then read")


async def test_a_stream_route_no_caller_may_use_is_not_found_for_every_method(
    aiohttp_client: Any,
) -> None:
    world = await _world()
    person = Caller(kind=CallerKind.PERSON, person_id="anyone", session_id="s")
    door = build_door(
        routes=(), identify=lambda _a: person, record=lambda *_: None, trace_id=lambda: None,
        changes=ChangesRoute(hub=world["hub"], start=_noop, stop=_noop, callers=frozenset()),
    )
    client = await aiohttp_client(door)
    for method in ("GET", "POST", "DELETE"):
        assert (await client.request(method, "/v1/changes")).status == 404, method
