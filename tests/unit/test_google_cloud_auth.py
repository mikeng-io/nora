"""Unit tests for `GoogleCloudCredentials` (`nora.infra.google.cloud_auth`)."""

from __future__ import annotations

import json
import urllib.parse
from pathlib import Path

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from nora.infra.google.cloud_auth import (
    CLOUD_PLATFORM_SCOPE,
    TOKEN_URL,
    GoogleCloudAuthError,
    GoogleCloudCredentials,
)


@pytest.fixture(scope="module")
def rsa_keypair() -> tuple[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    public_pem = key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("ascii")
    return private_pem, public_pem


def _sa_json(private_pem: str, *, project_id: str = "nora-test-proj") -> str:
    return json.dumps({
        "type": "service_account",
        "project_id": project_id,
        "client_email": "nora-cloud@example.org",
        "private_key": private_pem,
        "token_uri": TOKEN_URL,
    })


async def test_mints_verified_rs256_jwt_and_caches_token_until_margin(rsa_keypair):
    private_pem, public_pem = rsa_keypair
    calls: list[httpx.Request] = []
    now = [100.0]

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        form = urllib.parse.parse_qs(request.content.decode("utf-8"))
        assert form["grant_type"] == ["urn:ietf:params:oauth:grant-type:jwt-bearer"]
        claims = jwt.decode(
            form["assertion"][0],
            public_pem,
            algorithms=["RS256"],
            audience=TOKEN_URL,
            options={"verify_exp": False},
        )
        assert claims["iss"] == "nora-cloud@example.org"
        assert claims["scope"] == CLOUD_PLATFORM_SCOPE
        assert claims["iat"] == 1_700_000_000
        assert claims["exp"] == 1_700_003_600
        return httpx.Response(200, json={"access_token": f"tok-{len(calls)}", "expires_in": 3600})

    creds = GoogleCloudCredentials.from_env_value(
        _sa_json(private_pem),
        transport=httpx.MockTransport(handler),
        clock=lambda: now[0],
        wall_clock=lambda: 1_700_000_000.0,
    )
    assert creds.project_id == "nora-test-proj"

    t1 = await creds.access_token()
    t2 = await creds.access_token()
    assert t1 == "tok-1"
    assert t2 == "tok-1"
    assert len(calls) == 1

    # Advance past expiry minus 60s margin -> must mint a fresh token.
    now[0] += 3545.0
    t3 = await creds.access_token()
    assert t3 == "tok-2"
    assert len(calls) == 2


async def test_loads_from_file_path_and_honors_project_override(tmp_path: Path, rsa_keypair):
    private_pem, _ = rsa_keypair
    key_file = tmp_path / "sa.json"
    key_file.write_text(_sa_json(private_pem, project_id="orig-proj"), encoding="utf-8")

    creds = GoogleCloudCredentials.from_env_value(str(key_file), project_id="override-proj")
    assert creds.project_id == "override-proj"


@pytest.mark.parametrize("bad_value", ["", "not-a-path-or-json", "{bad json", "{}"])
def test_invalid_credentials_fail_closed(bad_value: str):
    with pytest.raises(GoogleCloudAuthError) as exc_info:
        GoogleCloudCredentials.from_env_value(bad_value)
    assert exc_info.value.reason == "invalid_credentials"


async def test_rejected_token_exchange_maps_to_auth_rejected(rsa_keypair):
    private_pem, _ = rsa_keypair

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "invalid_grant"})

    creds = GoogleCloudCredentials.from_env_value(
        _sa_json(private_pem),
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(GoogleCloudAuthError) as exc_info:
        await creds.access_token()
    assert exc_info.value.reason == "auth_rejected"


async def test_transport_error_maps_to_token_failed(rsa_keypair):
    private_pem, _ = rsa_keypair

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    creds = GoogleCloudCredentials.from_env_value(
        _sa_json(private_pem),
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(GoogleCloudAuthError) as exc_info:
        await creds.access_token()
    assert exc_info.value.reason == "token_failed"
