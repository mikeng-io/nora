"""Ory admin credentials stay on the private listener calls alone —
the real `managed_services` composition's positive control — and never
reach a result a caller or a model-facing surface could serialize
(`authorization.md`: every URL names a private listener; credentials
never appear inside a URL or a reply)."""

from types import SimpleNamespace

from aiohttp import web

from nora.config.identity import ManagedOryConfig
from nora.domain.access_contract import Action, Identity, Question
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.domain.management import Actor, ActorKind, Scope, ScopeKind
from nora.domain.resource_registry import room_address
from nora.infra.sql.engine import create_sql_engine
from nora.obs.metrics import Metrics
from nora.people.adapters.tools import _make_member_update
from nora.people.app.managed import ManagedServices
from nora.people.wire import managed_services
from nora.policy import load_policy
from nora.testing.grant_store import fake_access
from nora.testing.managed import FakeBindingStore
from nora.web.management_api import ProvisioningCredential, register_management_routes
from tests.unit.test_managed_admission import POLICY

KRATOS_KEY = "generated-kratos-admin-77e2af"
PROVISION = "generated-provisioning-credential"
SENTINELS = (KRATOS_KEY,)
ROOM = Scope(ScopeKind.ROOM, "signal/generated-room-a")


class _Response:
    def __init__(self, status=200, body=b"{}"):
        self.status = status
        self._body = body
        self.headers = {}
        self.links = {}

    async def read(self):
        return self._body


class _Call:
    def __init__(self, response):
        self._response = response

    async def __aenter__(self):
        return self._response

    async def __aexit__(self, *exc):
        return False


class _OrySession:
    """The aiohttp-session stand-in `managed_services` injects into both
    Ory clients: it records every request's headers, then answers or
    fails as scripted — never a live service."""

    def __init__(self, *, status=200, body=b"{}", error=None):
        self.seen = []
        self._response = _Response(status, body)
        self._error = error

    def request(self, method, url, **kwargs):
        self.seen.append((method, str(url), dict(kwargs.get("headers") or {})))
        if self._error is not None:
            raise self._error
        status = 201 if method.upper() == "PUT" else self._response.status
        return _Call(_Response(status, self._response._body))


def _managed(session, tmp_path):
    path = tmp_path / "policy.toml"
    path.write_text(POLICY)
    return managed_services(
        managed=ManagedOryConfig(
            kratos_admin_url="http://127.0.0.1:4434",
            kratos_public_url="http://127.0.0.1:4433",
            keto_read_url="http://127.0.0.1:4466",
            keto_write_url="http://127.0.0.1:4467",
            kratos_admin_key_env="KRATOS_ADMIN_KEY",
        ),
        session=session,
        policy=load_policy(path),
        engine=create_sql_engine("postgresql+asyncpg://nobody@127.0.0.1:9/none"),  # never opened
        credentials={"KRATOS_ADMIN_KEY": KRATOS_KEY},
    )


async def _surface(aiohttp_client, session, tmp_path):
    """The composed services over a scripted Ory transport, on the real management routes."""
    wired = _managed(session, tmp_path)
    # Same real Ory adapters the composition built, re-assembled over the
    # fake store every web test uses.
    statements, grants = fake_access()
    services = ManagedServices(
        bindings=(store := FakeBindingStore()),
        statements=statements,
        grants=grants,
        topology=wired.topology,
        registry=wired.registry,
        links=wired.links,
        freshness=wired.freshness,
    )
    account = Identifier(platform="discord", kind="user_id", value="generated-account")
    await store.register(
        person=ManagedPerson("generated-person", PersonLifecycle.ACTIVE),
        account=ManagedAccount(
            "generated-account", "generated-person", "discord",
            frozenset({account}), AccountState.BOUND),
    )
    app = web.Application()
    register_management_routes(
        app, services=services,
        credentials=(
            ProvisioningCredential(
                actor=Actor(ActorKind.SERVICE, service_id="generated-bridge",
                            sources={"signal", "discord"}),
                token=PROVISION, scopes={ROOM}),
        ),
    )
    return await aiohttp_client(app), services, store


async def test_the_ory_admin_key_rides_only_its_private_call(tmp_path):
    """Positive control: the admin key reaches its own listener as a
    private `Authorization` header — and nothing carries it in a URL."""
    session = _OrySession()
    services = _managed(session, tmp_path)
    await services.registry.drop_sessions(external_id="generated-person")
    (_method, url, headers), = session.seen
    assert ":4434" in url and KRATOS_KEY not in url
    assert headers.get("Authorization") == f"Bearer {KRATOS_KEY}"


async def test_ory_admin_keys_never_reach_an_outcome(tmp_path):
    """Normal and failure paths alike: no `CheckResult`/`Outcome` — the
    values a reply or a model-facing diagnostic serializes — carries an
    admin key."""
    for session in (
        _OrySession(),
        _OrySession(error=OSError("generated-outage")),
    ):
        services = _managed(session, tmp_path)
        registry = await services.topology.registry()
        results = [
            await services.grants.ask(
                (Question(Identity("generated-person"), False, Action.SPEAK,
                          room_address("signal", "generated-room-a")),),
                registry,
            ),
            await services.registry.drop_sessions(external_id="generated-person"),
        ]
        for result in results:
            for sentinel in SENTINELS:
                assert sentinel not in repr(result)


async def test_ory_admin_keys_never_reach_a_reply_body(tmp_path, aiohttp_client):
    """Every reply carries only its declared fields: the operations route a fixed outage label,
    resolve a status and an id."""
    client, _, _ = await _surface(
        aiohttp_client, _OrySession(error=OSError("generated-outage")), tmp_path)
    newcomer = {"platform": "signal", "kind": "uuid", "value": "generated-uuid"}
    registration = {
        "operation_id": "generated-registration", "kind": "register_account",
        "target": {"kind": "account", "account": newcomer},
        "payload": {"person_id": "generated-newcomer", "identifiers": [newcomer],
                    "scope": {"kind": ROOM.kind.value, "id": ROOM.id}},
        "observed_revisions": {"ownership": "0", "authority": "0"},
    }
    # The write path surfaces the outcome's detail — pinned to its fixed
    # outage label so the echo path stays honest.
    response = await client.post(
        "/app/v1/management/operations",
        headers={"Authorization": f"Bearer {PROVISION}"}, json=registration)
    body = await response.json()
    assert response.status == 409
    assert body["detail"] == "transport:OSError"
    resolve = await client.post(
        "/app/v1/management/accounts/resolve",
        headers={"Authorization": f"Bearer {PROVISION}"},
        json={
            "account": {"platform": "discord", "kind": "user_id",
                        "value": "generated-account"},
            "scope": {"kind": ROOM.kind.value, "id": ROOM.id},
        })
    assert resolve.status == 200  # who holds an account is Nora's record alone
    assert set(await resolve.json()) == {"status", "person_id"}
    for emitted in (response, resolve):
        text = await emitted.text()
        headers = str(emitted.headers)
        for sentinel in (*SENTINELS, PROVISION):
            assert sentinel not in text
            assert sentinel not in headers


async def test_ory_admin_keys_never_reach_a_tool_result(tmp_path):
    """The model-facing surface serializes an `Outcome` the same way —
    the member tool's result dict carries the fixed outage label, never
    the credential the failed call was authenticated with."""
    services = _managed(_OrySession(error=OSError("generated-outage")), tmp_path)
    outcome = await services.registry.drop_sessions(external_id="generated-person")
    assert outcome.status is OutcomeStatus.UNAVAILABLE
    assert outcome.detail == "transport:OSError"
    deps = SimpleNamespace(
        metrics=Metrics(),
        room_management=SimpleNamespace(
            invoke=lambda *_args, **_kw: outcome,
            render=lambda _result: "generated-render"),
        message=SimpleNamespace(platform="signal"),
    )
    async def invoke(*_args, **_kw):
        return outcome
    deps.room_management.invoke = invoke
    result = await _make_member_update(deps)(action="add")
    assert result["status"] == "unavailable"
    assert "transport:OSError" in result["note"]
    for sentinel in (*SENTINELS, PROVISION):
        assert sentinel not in str(result)
