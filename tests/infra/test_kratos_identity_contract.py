"""Real HTTP preserves opaque correlation keys and refuses foreign identities."""

import asyncio
from urllib.parse import unquote
from uuid import uuid4

import aiohttp
import pytest
from aiohttp import web

from nora.domain.managed import OutcomeStatus
from nora.infra.ory.kratos import KratosClient, KratosPublicClient
from nora.people.adapters.kratos_registry import KratosIdentityRegistry
from nora.people.adapters.managed_handoff import KratosAdmission


@pytest.fixture
async def api(aiohttp_server):
    state = {"external": "generated-person", "identity": str(uuid4()),
             "body": None, "paths": [], "session_delete": 204, "sessions": [],
             "identity_get": 200, "supplied": None}

    async def handler(request):
        state["paths"].append(request.raw_path)
        if request.headers.get("Authorization") != "Bearer generated-key":
            return web.json_response({"error": "unauthorized"}, status=401)
        body = {"id": state["identity"], "external_id": state["external"],
                "state": "active", "traits": {"display_name": "Generated"}}
        if request.method == "POST" and request.path == "/admin/identities":
            supplied = await request.json()
            assert supplied["external_id"] == state["external"]
            state["supplied"] = supplied
            if "metadata_admin" in supplied:
                body["metadata_admin"] = supplied["metadata_admin"]
            return web.json_response(body if state["body"] is None else state["body"], status=201)
        prefix = "/admin/identities/by/external/"
        if request.method == "GET" and request.raw_path.startswith(prefix):
            segment = request.raw_path[len(prefix):]
            if "/" not in segment and "?" not in segment and unquote(segment) == state["external"]:
                return web.json_response(body if state["body"] is None else state["body"])
        if request.path == "/admin/identities/" + state["identity"] + "/sessions":
            if request.method == "DELETE":
                return web.Response(status=state["session_delete"])
            if request.method == "GET":
                return web.json_response(state["sessions"])
        if request.path == "/admin/identities/" + state["identity"]:
            if request.method == "GET":
                if state["identity_get"] != 200:
                    return web.Response(status=state["identity_get"])
                return web.json_response(body if state["body"] is None else state["body"])
            if request.method == "PATCH":
                patch = await request.json()
                body["state"] = patch[0]["value"]
                return web.json_response(body if state["body"] is None else state["body"])
        return web.json_response({"error": "absent"}, status=404)

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handler)
    server = await aiohttp_server(app)
    async with aiohttp.ClientSession() as session:
        yield KratosClient(session, str(server.make_url("")).rstrip("/"),
                           api_key="generated-key"), state


@pytest.mark.parametrize("external", [
    "generated-person", "namespace/person", "../other", ".", "..",
    "name.with.dots", "name?state=active", "name#fragment", "literal%2Fvalue", "生成身份",
])
async def test_opaque_external_id_reaches_one_exact_admin_resource(api, external):
    client, state = api
    state["external"] = external
    outcome, identity = await client.get_by_external_id(external)
    assert outcome.status is OutcomeStatus.COMPLETE
    assert identity is not None and identity.external_id == external
    assert len(state["paths"]) == 1


@pytest.mark.parametrize("field,value", [
    ("id", ""), ("state", "unknown"), ("state", []), ("state", {}),
    ("traits", []), ("external_id", "another-person"),
])
async def test_malformed_or_foreign_identity_is_unavailable_not_an_active_person(api, field, value):
    client, state = api
    healthy, identity = await client.get_by_external_id(state["external"])
    assert healthy.status is OutcomeStatus.COMPLETE and identity is not None
    state["body"] = {"id": state["identity"], "external_id": state["external"],
                     "state": "active", "traits": {}}
    state["body"][field] = value
    failed, identity = await client.get_by_external_id(state["external"])
    assert failed.status is OutcomeStatus.UNAVAILABLE and identity is None


async def test_create_cannot_correlate_the_person_to_a_foreign_response(api):
    client, state = api
    state["body"] = {"id": state["identity"], "external_id": "another-person",
                     "state": "active", "traits": {}}
    outcome, identity = await client.create_identity(external_id=state["external"], traits={})
    assert outcome.status is OutcomeStatus.UNAVAILABLE and identity is None


async def test_create_writes_admin_metadata_and_the_read_surfaces_it(api):
    """The durable admission marker rides the remote write itself and comes
    back on both the create response and the external-id read."""
    client, state = api
    marker = {"nora_admission": {
        "import_id": "file-admission:generated", "effect_sha256": "generated-effect"}}
    outcome, identity = await client.create_identity(
        external_id=state["external"], traits={}, metadata_admin=marker)
    assert outcome.status is OutcomeStatus.COMPLETE
    assert state["supplied"].get("metadata_admin") == marker
    assert identity is not None and identity.metadata_admin == marker
    state["body"] = {"id": state["identity"], "external_id": state["external"],
                     "state": "active", "traits": {}, "metadata_admin": marker}
    outcome, identity = await client.get_by_external_id(state["external"])
    assert outcome.status is OutcomeStatus.COMPLETE
    assert identity is not None and identity.metadata_admin == marker


async def test_admission_seam_moves_the_marker_as_typed_values(api):
    """`KratosAdmission` carries the owner marker into the remote create and
    returns the concrete record — typed values only, the judgement stays
    with the caller."""
    client, state = api
    admission = KratosAdmission(client)
    marker = {"nora_admission": {
        "import_id": "file-admission:generated", "effect_sha256": "generated-effect"}}
    outcome, view = await admission.create(
        external_id=state["external"], traits={}, owner=marker)
    assert outcome.status is OutcomeStatus.COMPLETE
    assert state["supplied"].get("metadata_admin") == marker
    assert view is not None and view.metadata_admin == marker
    state["body"] = {"id": state["identity"], "external_id": state["external"],
                     "state": "active", "traits": {}, "metadata_admin": marker}
    outcome, view = await admission.read(external_id=state["external"])
    assert outcome.status is OutcomeStatus.COMPLETE
    assert (view is not None and view.kratos_identity_id == state["identity"]
            and view.metadata_admin == marker)


async def test_a_non_object_admin_metadata_is_malformed(api):
    client, state = api
    state["body"] = {"id": state["identity"], "external_id": state["external"],
                     "state": "active", "traits": {}, "metadata_admin": "not-an-object"}
    outcome, identity = await client.get_by_external_id(state["external"])
    assert outcome.status is OutcomeStatus.UNAVAILABLE and identity is None


async def test_get_by_id_cannot_return_another_identity(api):
    client, state = api
    state["body"] = {"id": str(uuid4()), "external_id": state["external"],
                     "state": "active", "traits": {}}
    outcome, identity = await client.get_identity(state["identity"])
    assert outcome.status is OutcomeStatus.UNAVAILABLE and identity is None


async def test_state_update_requires_the_returned_identity_and_state_to_agree(api):
    client, state = api
    good = await client.set_state(kratos_identity_id=state["identity"], active=False)
    assert good.status is OutcomeStatus.COMPLETE
    state["body"] = {"id": state["identity"], "external_id": state["external"],
                     "state": "active", "traits": {}}
    refused = await client.set_state(kratos_identity_id=state["identity"], active=False)
    assert refused.status is OutcomeStatus.UNAVAILABLE


async def test_session_deletion_accepts_zero_rows_only_after_empty_readback(api):
    client, state = api
    assert (await client.drop_sessions(kratos_identity_id=state["identity"])
            ).status is OutcomeStatus.COMPLETE
    state["session_delete"] = 404
    assert (await client.drop_sessions(kratos_identity_id=state["identity"])
            ).status is OutcomeStatus.COMPLETE
    for left_behind in (
        _session_payload(identity_id=state["identity"], external_id=state["external"]),
        {"id": "malformed-session"},
    ):
        state["sessions"] = [left_behind]
        assert (await client.drop_sessions(kratos_identity_id=state["identity"])
                ).status is OutcomeStatus.UNAVAILABLE


async def test_empty_sessions_cannot_hide_a_mismatched_identity_readback(api):
    client, state = api
    state["session_delete"] = 404
    state["body"] = {"id": str(uuid4()), "external_id": state["external"],
                     "state": "active", "traits": {}}
    assert (await client.drop_sessions(kratos_identity_id=state["identity"])
            ).status is OutcomeStatus.UNAVAILABLE


async def test_registry_never_reports_a_missing_identity_readback_as_revocation_success(api):
    client, state = api
    registry = KratosIdentityRegistry(client)
    assert (await registry.drop_sessions(external_id=state["external"])
            ).status is OutcomeStatus.COMPLETE
    state["session_delete"] = 404
    state["identity_get"] = 404
    assert (await registry.drop_sessions(external_id=state["external"])
            ).status is OutcomeStatus.DENIED


def _session_payload(
    *,
    session_id: str = "sess-1",
    identity_id: str = "ident-1",
    external_id: str | None = "person-1",
    active: bool = True,
    state: str = "active",
) -> dict:
    return {
        "id": session_id,
        "active": active,
        "authenticated_at": "2026-12-20T12:00:00.123456789Z",
        "expires_at": "2026-12-21T12:00:00.123456789Z",
        "authentication_methods": [{"method": "code", "aal": "aal1"}],
        "identity": {
            "id": identity_id,
            "external_id": external_id,
            "state": state,
            "traits": {"display_name": "Generated"},
        },
        "devices": [
            {"id": "dev-1", "ip_address": "198.51.100.7", "user_agent": "UA/1.0"},
        ],
    }


async def test_public_whoami_maps_statuses_and_omits_devices_and_token(aiohttp_server):
    expected_token = "synthetic-session-token-canary-77"  # noqa: S105
    state: dict = {"status": 200, "body": _session_payload(), "seen_token": None}

    async def handler(request):
        if request.path != "/sessions/whoami":
            return web.Response(status=404)
        state["seen_token"] = request.headers.get("X-Session-Token")
        if state["status"] == 302:
            raise web.HTTPFound("/elsewhere")
        if isinstance(state["body"], str):
            return web.Response(text=state["body"], status=state["status"])
        return web.json_response(state["body"], status=state["status"])

    app = web.Application()
    app.router.add_get("/sessions/whoami", handler)
    server = await aiohttp_server(app)
    base = str(server.make_url("")).rstrip("/")
    async with aiohttp.ClientSession() as http:
        client = KratosPublicClient(http, base)

        outcome, sess = await client.whoami(expected_token)
        assert outcome.status is OutcomeStatus.COMPLETE
        assert state["seen_token"] == expected_token
        assert sess is not None
        assert sess.session_id == "sess-1"
        assert sess.identity.external_id == "person-1"
        assert sess.methods == ("code",)
        assert "198.51.100.7" not in repr(sess)
        assert expected_token not in repr(sess)

        for denied_status in (401, 403):
            state["status"] = denied_status
            state["body"] = {"error": {"code": denied_status}}
            out, s = await client.whoami(expected_token)
            assert out.status is OutcomeStatus.DENIED and s is None
            assert expected_token not in out.detail

        for bad_status, bad_body in (
            (302, {}),
            (500, {"error": "boom"}),
            (200, "not-json"),
            (200, {"id": "sess-1"}),
        ):
            state["status"] = bad_status
            state["body"] = bad_body
            out, s = await client.whoami(expected_token)
            assert out.status is OutcomeStatus.UNAVAILABLE and s is None
            assert expected_token not in out.detail

        # Inactive session or identity in a 200 response is still denied.
        state["status"] = 200
        state["body"] = _session_payload(active=False)
        out, s = await client.whoami(expected_token)
        assert out.status is OutcomeStatus.DENIED and s is None

        state["body"] = _session_payload(state="inactive")
        out, s = await client.whoami(expected_token)
        assert out.status is OutcomeStatus.DENIED and s is None

        # Blank or control-character token is denied before touching HTTP.
        for invalid in ("", "   ", f"{expected_token}\r\nX-Injected: 1"):
            out, s = await client.whoami(invalid)
            assert out.status is OutcomeStatus.DENIED and s is None
            assert expected_token not in out.detail


async def test_public_whoami_timeout_is_unavailable_without_token_in_detail(aiohttp_server):
    release = asyncio.Event()
    canary = "synthetic-timeout-token-canary-88"

    async def slow_handler(_request):
        await release.wait()
        return web.json_response(_session_payload())

    app = web.Application()
    app.router.add_get("/sessions/whoami", slow_handler)
    server = await aiohttp_server(app)
    base = str(server.make_url("")).rstrip("/")
    try:
        async with aiohttp.ClientSession() as http:
            client = KratosPublicClient(http, base, timeout_seconds=0.05)
            out, sess = await client.whoami(canary)
        assert out.status is OutcomeStatus.UNAVAILABLE and sess is None
        assert canary not in out.detail
    finally:
        release.set()


async def test_admin_list_sessions_parses_identically_and_refuses_foreign_identity(api):
    client, state = api
    own = _session_payload(
        session_id="sess-own",
        identity_id=state["identity"],
        external_id=state["external"],
    )
    state["sessions"] = [own]
    outcome, sessions = await client.list_sessions(
        kratos_identity_id=state["identity"], active=True,
    )
    assert outcome.status is OutcomeStatus.COMPLETE
    assert sessions is not None and len(sessions) == 1
    assert sessions[0].session_id == "sess-own"
    assert sessions[0].methods == ("code",)

    # Foreign identity in the list fails closed as unavailable.
    foreign = _session_payload(
        session_id="sess-foreign",
        identity_id=str(uuid4()),
        external_id="other-person",
    )
    state["sessions"] = [foreign]
    bad, none_sessions = await client.list_sessions(kratos_identity_id=state["identity"])
    assert bad.status is OutcomeStatus.UNAVAILABLE and none_sessions is None
