"""Integration test: real pinned Kratos v26.2.0 and the real public API door."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import struct
import time
import uuid
from pathlib import Path
from typing import Any

import aiohttp
import pytest

from nora.app.api import build_public_door, public_operations, public_routes
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.infra.ory import KratosClient, KratosPublicClient
from nora.obs.health import serve
from nora.obs.metrics import Metrics
from nora.people import KratosSessionAuthority, KratosSessionOpener
from nora.testing.managed import FakeBindingStore
from nora.testing.statement_record import FakeStatementRecord
from tests.integration.managed_ory import _docker, kratos_service

pytestmark = pytest.mark.integration

_TEST_PASSWORD = "synthetic-kratos-test-pass-987!"  # noqa: S105 — synthetic test fixture


def _write_test_kratos_config(cfg_dir: Path) -> None:
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg_dir.chmod(0o755)  # Kratos runs as its own user, and pytest's own folders are private
    schema = {
        "$id": "https://schema.nora.local/test-person-caller/identity.schema.json",
        "$schema": "http://json-schema.org/draft-07/schema#",
        "title": "Test Nora identity",
        "type": "object",
        "properties": {
            "traits": {
                "type": "object",
                "properties": {
                    "display_name": {"type": "string"},
                    "username": {
                        "type": "string",
                        "ory.sh/kratos": {
                            "credentials": {
                                "password": {"identifier": True},
                                "totp": {"account_name": True},
                            },
                        },
                    },
                },
                "additionalProperties": False,
            },
        },
        "additionalProperties": False,
    }
    (cfg_dir / "identity.schema.json").write_text(json.dumps(schema), encoding="utf-8")
    (cfg_dir / "kratos.dev.yaml").write_text(
        "dsn: sqlite:///home/ory/data/kratos.db?_fk=true\n"
        "serve:\n"
        "  public:\n"
        "    host: 0.0.0.0\n"
        "    port: 4433\n"
        "  admin:\n"
        "    host: 0.0.0.0\n"
        "    port: 4434\n"
        "identity:\n"
        "  default_schema_id: nora_identity\n"
        "  schemas:\n"
        "    - id: nora_identity\n"
        "      url: file:///etc/kratos/identity.schema.json\n"
        "selfservice:\n"
        "  default_browser_return_url: http://127.0.0.1:4455/return\n"
        "  allowed_return_urls:\n"
        "    - http://127.0.0.1:4455/return\n"
        "  methods:\n"
        "    password:\n"
        "      enabled: true\n"
        "    totp:\n"
        "      enabled: true\n"
        "  flows:\n"
        "    registration:\n"
        "      enabled: false\n",
        encoding="utf-8",
    )


async def _create_identity_with_password(
    http: aiohttp.ClientSession,
    *,
    admin_url: str,
    external_id: str,
    username: str,
) -> str:
    payload = {
        "schema_id": "nora_identity",
        "external_id": external_id,
        "state": "active",
        "traits": {"display_name": username, "username": username},
        "credentials": {"password": {"config": {"password": _TEST_PASSWORD}}},
    }
    async with http.post(f"{admin_url}/admin/identities", json=payload) as resp:
        assert resp.status == 201, await resp.text()
        body: dict[str, Any] = await resp.json()
        return str(body["id"])


async def _mint_session(
    http: aiohttp.ClientSession,
    *,
    public_url: str,
    username: str,
) -> tuple[str, str]:
    async with http.get(f"{public_url}/self-service/login/api") as flow_resp:
        assert flow_resp.status == 200, await flow_resp.text()
        flow_id = (await flow_resp.json())["id"]
    async with http.post(
        f"{public_url}/self-service/login",
        params={"flow": flow_id},
        json={
            "method": "password",
            "identifier": username,
            "password": _TEST_PASSWORD,
        },
    ) as login_resp:
        assert login_resp.status == 200, await login_resp.text()
        body = await login_resp.json()
        return str(body["session_token"]), str(body["session"]["id"])


def _totp_code(secret: str, at: float) -> str:
    """RFC 6238: the six-digit SHA-1 code for the 30-second step holding `at`."""
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    digest = hmac.new(key, struct.pack(">Q", int(at // 30)), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    return f"{(struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


async def _enroll_totp(http: aiohttp.ClientSession, *, public_url: str, token: str) -> str:
    """Set up a second factor through Kratos's own settings flow; returns its secret."""
    headers = {"X-Session-Token": token}
    async with http.get(f"{public_url}/self-service/settings/api", headers=headers) as resp:
        assert resp.status == 200, await resp.text()
        flow = await resp.json()
    secret = next(
        node["attributes"]["text"]["text"] for node in flow["ui"]["nodes"]
        if node["attributes"].get("id") == "totp_secret_key"
    )
    async with http.post(
        f"{public_url}/self-service/settings", params={"flow": flow["id"]}, headers=headers,
        json={"method": "totp", "totp_code": _totp_code(secret, time.time())},
    ) as resp:
        assert resp.status == 200, await resp.text()
    return str(secret)


async def _reauthenticate(
    http: aiohttp.ClientSession, *, public_url: str, token: str, body: dict[str, Any],
    aal2: bool = False,
) -> None:
    """Prove again inside the same session: a Kratos login flow with `refresh=true`."""
    headers = {"X-Session-Token": token}
    params = {"refresh": "true", **({"aal": "aal2"} if aal2 else {})}
    async with http.get(
        f"{public_url}/self-service/login/api", params=params, headers=headers,
    ) as resp:
        assert resp.status == 200, await resp.text()
        flow_id = (await resp.json())["id"]
    async with http.post(
        f"{public_url}/self-service/login", params={"flow": flow_id}, headers=headers, json=body,
    ) as resp:
        assert resp.status == 200, await resp.text()


async def _code_person(
    http: aiohttp.ClientSession, *, admin_url: str, external_id: str,
) -> str:
    """A person as Nora creates one on the deploy config: no credentials at all."""
    admin = KratosClient(http, admin_url)
    outcome, identity = await admin.create_identity(
        external_id=external_id, traits={"display_name": external_id})
    assert outcome.status is OutcomeStatus.COMPLETE and identity is not None
    return identity.kratos_identity_id


async def _sign_in_by_code(
    http: aiohttp.ClientSession, *, public_url: str, admin_url: str, external_id: str,
) -> tuple[str, str]:
    """Open a session the way a redeemed sign-in code does; returns its token and id."""
    opener = KratosSessionOpener(
        public=KratosPublicClient(http, public_url), admin=KratosClient(http, admin_url))
    outcome, opened = await opener.open_session(external_id=external_id)
    assert outcome.status is OutcomeStatus.COMPLETE and opened is not None
    return opened.token, opened.session.session_id


async def _register_binding(
    bindings: FakeBindingStore,
    *,
    person_id: str,
    kratos_identity_id: str,
    account_val: str,
) -> None:
    ident = Identifier("discord", "user_id", account_val)
    await bindings.register(
        person=ManagedPerson(
            person_id=person_id,
            lifecycle=PersonLifecycle.ACTIVE,
            kratos_identity_id=kratos_identity_id,
        ),
        account=ManagedAccount(
            account_id=f"acct-{person_id}",
            person_id=person_id,
            platform="discord",
            identifiers=frozenset({ident}),
            state=AccountState.BOUND,
        ),
    )


async def test_person_reads_own_sessions_suspension_refuses_and_stopped_kratos_is_503(
    tmp_path: Path,
) -> None:
    cfg_dir = tmp_path / "kratos-cfg"
    _write_test_kratos_config(cfg_dir)

    with kratos_service(config_dir=cfg_dir) as kratos:
        bindings = FakeBindingStore()
        async with aiohttp.ClientSession() as http:
            kratos_id_a = await _create_identity_with_password(
                http, admin_url=kratos.admin_url, external_id="person_alpha", username="alpha",
            )
            kratos_id_b = await _create_identity_with_password(
                http, admin_url=kratos.admin_url, external_id="person_beta", username="beta",
            )
            await _register_binding(
                bindings,
                person_id="person_alpha",
                kratos_identity_id=kratos_id_a,
                account_val="disc-alpha",
            )
            await _register_binding(
                bindings,
                person_id="person_beta",
                kratos_identity_id=kratos_id_b,
                account_val="disc-beta",
            )

            token_a1, sess_a1 = await _mint_session(
                http, public_url=kratos.public_url, username="alpha",
            )
            _token_a2, sess_a2 = await _mint_session(
                http, public_url=kratos.public_url, username="alpha",
            )
            token_b1, sess_b1 = await _mint_session(
                http, public_url=kratos.public_url, username="beta",
            )

            admin_client = KratosClient(http, kratos.admin_url)
            public_client = KratosPublicClient(http, kratos.public_url)
            authority = KratosSessionAuthority(public=public_client, admin=admin_client)
            door = build_public_door(
                routes=public_routes(bindings=bindings, sessions=authority),
                metrics=Metrics(),
                bindings=bindings,
                sessions=authority,
            )
            runner = await serve(door, 0, host="127.0.0.1")
            try:
                base = f"http://127.0.0.1:{runner.addresses[0][1]}"
                headers_a = {"Authorization": f"Bearer {token_a1}"}
                headers_b = {"Authorization": f"Bearer {token_b1}"}

                # Person A reads their own sessions (A1 current, A2 not current) and never B's.
                async with http.get(f"{base}/v1/management/sessions", headers=headers_a) as resp:
                    assert resp.status == 200
                    raw = await resp.text()
                    assert token_a1 not in raw
                    assert "127.0.0.1" not in raw
                    body = json.loads(raw)
                    assert body["outcome"] == "ok"
                    assert body["scope"] == {"kind": "self"}
                    items = body["payload"]["items"]
                    by_id = {item["id"]: item for item in items}
                    assert set(by_id) == {sess_a1, sess_a2}
                    assert sess_b1 not in by_id
                    for item in items:
                        assert set(item) == {
                            "id", "opened_at", "expires_at", "method", "current",
                        }
                        assert item["method"] == "other"
                    assert by_id[sess_a1]["current"] is True
                    assert by_id[sess_a2]["current"] is False

                # Person A asking for Person B's session id gets nothing_found.
                async with http.get(
                    f"{base}/v1/management/sessions/{sess_b1}", headers=headers_a,
                ) as other_resp:
                    assert other_resp.status == 200
                    other_body = await other_resp.json()
                    assert other_body["outcome"] == "nothing_found"
                    assert other_body["payload"] is None

                # After suspension, the next request is refused (401).
                assert (
                    await admin_client.set_state(kratos_identity_id=kratos_id_a, active=False)
                ).status is OutcomeStatus.COMPLETE
                assert (
                    await admin_client.drop_sessions(kratos_identity_id=kratos_id_a)
                ).status is OutcomeStatus.COMPLETE
                await bindings.set_lifecycle(
                    person_id="person_alpha", lifecycle=PersonLifecycle.SUSPENDED,
                )
                async with http.get(
                    f"{base}/v1/management/sessions", headers=headers_a,
                ) as after_susp:
                    assert after_susp.status == 401
                    assert await after_susp.json() == {"error": "unauthorized"}

                # Person B still works before Kratos stops (positive control).
                async with http.get(
                    f"{base}/v1/management/sessions", headers=headers_b,
                ) as b_ok:
                    assert b_ok.status == 200
                    b_body = await b_ok.json()
                    assert [item["id"] for item in b_body["payload"]["items"]] == [sess_b1]

                # With Kratos stopped, the answer is 503, not 401.
                _docker("stop", kratos.container)
                async with http.get(
                    f"{base}/v1/management/sessions", headers=headers_b,
                ) as stopped_resp:
                    assert stopped_resp.status == 503
                    assert await stopped_resp.json() == {"error": "unavailable"}
            finally:
                await runner.cleanup()


async def test_a_person_ends_another_of_their_sessions_and_then_the_one_they_use(
    tmp_path: Path,
) -> None:
    cfg_dir = tmp_path / "kratos-cfg"
    _write_test_kratos_config(cfg_dir)

    with kratos_service(config_dir=cfg_dir) as kratos:
        bindings = FakeBindingStore()
        async with aiohttp.ClientSession() as http:
            kratos_id = await _create_identity_with_password(
                http, admin_url=kratos.admin_url, external_id="person_gamma", username="gamma",
            )
            await _register_binding(
                bindings, person_id="person_gamma", kratos_identity_id=kratos_id,
                account_val="disc-gamma",
            )
            asking, asking_id = await _mint_session(
                http, public_url=kratos.public_url, username="gamma")
            other, other_id = await _mint_session(
                http, public_url=kratos.public_url, username="gamma")
            authority = KratosSessionAuthority(
                public=KratosPublicClient(http, kratos.public_url),
                admin=KratosClient(http, kratos.admin_url),
            )
            door = build_public_door(
                routes=public_routes(bindings=bindings, sessions=authority),
                operations=public_operations(
                    bindings=bindings, sessions=authority,
                    statements=FakeStatementRecord(), fresh_proof_seconds=300),
                metrics=Metrics(),
                bindings=bindings,
                sessions=authority,
            )
            runner = await serve(door, 0, host="127.0.0.1")
            try:
                base = f"http://127.0.0.1:{runner.addresses[0][1]}"

                async def end(token: str, session_id: str) -> dict[str, Any]:
                    async with http.post(
                        f"{base}/v1/management/operations",
                        json={"id": str(uuid.uuid4()), "kind": "end_session",
                              "subject": session_id},
                        headers={"Authorization": f"Bearer {token}"},
                    ) as resp:
                        assert resp.status == 200
                        body: dict[str, Any] = await resp.json()
                        return body

                async def status(token: str) -> int:
                    async with http.get(
                        f"{base}/v1/management/sessions",
                        headers={"Authorization": f"Bearer {token}"},
                    ) as resp:
                        return resp.status

                assert (await end(asking, other_id))["outcome"] == "complete"
                assert (await status(other), await status(asking)) == (401, 200)
                assert (await end(asking, asking_id))["outcome"] == "complete"
                assert await status(asking) == 401
            finally:
                await runner.cleanup()
