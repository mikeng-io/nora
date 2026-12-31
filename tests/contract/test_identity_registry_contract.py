"""The `IdentityRegistry` contract, shared by the Kratos adapter and the fake."""

from urllib.parse import unquote

import aiohttp
import pytest
from aiohttp import web

from nora.domain.managed import OutcomeStatus
from nora.infra.ory.kratos import KratosClient
from nora.people.adapters.kratos_registry import KratosIdentityRegistry
from nora.testing.managed import FakeIdentityRegistry


@pytest.fixture(params=["memory", "kratos"])
async def registry(request, aiohttp_server):
    """`(registry, down)` — `down(True)` is each implementation's outage
    shape: the fake's flag, or the generated admin API answering 503."""
    if request.param == "memory":
        fake = FakeIdentityRegistry()
        yield fake, lambda down: setattr(fake, "down", down)
        return
    identities: dict[str, dict] = {}
    state = {"fail": False, "counter": 0}

    async def handler(request):
        if state["fail"]:
            return web.json_response({"error": "down"}, status=503)
        if request.method == "POST" and request.path == "/admin/identities":
            supplied = await request.json()
            external = supplied["external_id"]
            if external in identities:
                return web.json_response({"error": "conflict"}, status=409)
            state["counter"] += 1
            identities[external] = {
                "id": f"kratos-{state['counter']}",
                "external_id": external,
                "state": "active",
                "traits": dict(supplied["traits"]),
            }
            return web.json_response(identities[external], status=201)
        if request.method == "GET" and request.path == "/admin/identities":
            asked = request.query.getall("ids")
            return web.json_response([i for i in identities.values() if i["id"] in asked])
        prefix = "/admin/identities/by/external/"
        if request.method == "GET" and request.path.startswith(prefix):
            ident = identities.get(unquote(request.path[len(prefix):]))
            if ident is not None:
                return web.json_response(ident)
            return web.json_response({"error": "absent"}, status=404)
        if request.method == "PATCH":
            kratos_identity_id = request.path.rsplit("/", 1)[-1]
            for ident in identities.values():
                if ident["id"] == kratos_identity_id:
                    patch = await request.json()
                    for entry in patch:
                        if entry["path"] == "/state":
                            ident["state"] = entry["value"]
                    return web.json_response(ident)
            return web.json_response({"error": "absent"}, status=404)
        return web.json_response({"error": "absent"}, status=404)

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handler)
    server = await aiohttp_server(app)
    session = aiohttp.ClientSession()
    reg = KratosIdentityRegistry(
        KratosClient(session, str(server.make_url("")).rstrip("/"))
    )
    yield reg, lambda down: state.update(fail=down)
    await session.close()


async def test_it_is_reachable_while_it_answers_whoever_it_does_not_know(registry):
    reg, down = registry
    assert await reg.reachable()
    down(True)
    assert not await reg.reachable()


async def test_letting_somebody_in_again_who_never_signed_in_is_complete(registry):
    reg, down = registry
    assert (await reg.let_in_again(external_id="generated-absent")).status is (
        OutcomeStatus.COMPLETE)
    down(True)
    assert (await reg.let_in_again(external_id="generated-absent")).status is (
        OutcomeStatus.UNAVAILABLE)


async def test_making_an_identity_again_answers_with_the_one_that_is_there(registry):
    reg, down = registry
    made, first = await reg.ensure_identity(external_id="generated-person")
    again, second = await reg.ensure_identity(external_id="generated-person")
    assert made.status is again.status is OutcomeStatus.COMPLETE and first == second is not None
    down(True)
    outcome, none = await reg.ensure_identity(external_id="generated-person")
    assert outcome.status is OutcomeStatus.UNAVAILABLE and none is None
