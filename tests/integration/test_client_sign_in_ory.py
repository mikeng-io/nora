"""Integration: `nora login` and `nora logout` against the real pinned Hydra and Kratos and the
real public door. The test plays the person's browser: it carries the Kratos session cookie,
follows Hydra's redirects and posts each hand-off as the portal's pages would."""

from __future__ import annotations

import asyncio
import io
import socket
import stat
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import aiohttp
import pytest

from nora.app.api import build_public_door, public_routes
from nora.clients import run_get, run_login, run_logout, signed_in_token
from nora.clients.login import sign_in_dir
from nora.domain.api import SESSION_COOKIE_NAME
from nora.domain.managed import PersonLifecycle
from nora.infra.ory import HydraClient, KratosClient, KratosPublicClient
from nora.obs.health import serve
from nora.obs.metrics import Metrics
from nora.people import KratosSessionAuthority
from nora.testing.managed import FakeBindingStore
from tests.integration.managed_ory import _docker, hydra_service, kratos_service
from tests.integration.test_person_caller_ory import (
    _create_identity_with_password,
    _mint_session,
    _register_binding,
    _write_test_kratos_config,
)

pytestmark = pytest.mark.integration

PORTAL = "https://portal.example"
HAND_OFF = "/v1/sign-in/issuer"


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class _Browser:
    """One person's browser: Hydra's own cookies in a jar, Nora's session cookie by hand
    (a `__Host-` cookie is never stored by a jar over plain http)."""

    def __init__(self, http: aiohttp.ClientSession, door: str, session_token: str) -> None:
        self.http, self.door, self.token = http, door, session_token

    async def follow(self, url: str, param: str) -> str:
        async with self.http.get(url, allow_redirects=False) as resp:
            assert resp.status in (302, 303), await resp.text()
            return parse_qs(urlsplit(resp.headers["Location"]).query)[param][0]

    async def post(self, step: str, body: dict[str, Any], *, origin: str | None = PORTAL,
                   bearer: bool = False) -> tuple[int, dict[str, Any]]:
        headers = {"Origin": origin} if origin else {}
        if bearer:
            headers["Authorization"] = f"Bearer {self.token}"
        else:
            headers["Cookie"] = f"{SESSION_COOKIE_NAME}={self.token}"
        async with self.http.post(f"{self.door}{HAND_OFF}/{step}", json=body,
                                  headers=headers) as resp:
            return resp.status, await resp.json()


async def _code_from(output: io.StringIO) -> tuple[str, str]:
    url = ""
    for _ in range(200):
        for line in output.getvalue().splitlines():
            if line.startswith("Open "):
                url = line.split()[1]
            if line.startswith("and type this code: "):
                return url, line.rsplit(" ", 1)[1]
        await asyncio.sleep(0.05)
    raise AssertionError(f"nora login showed no code: {output.getvalue()!r}")


async def test_a_person_signs_the_command_line_in_from_the_browser_and_out_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NORA_SIGN_IN_DIR", str(tmp_path / "sign-ins"))
    cfg_dir = tmp_path / "kratos-cfg"
    _write_test_kratos_config(cfg_dir)
    with kratos_service(config_dir=cfg_dir) as kratos, hydra_service() as hydra:
        bindings = FakeBindingStore()
        jar = aiohttp.CookieJar(unsafe=True)
        async with aiohttp.ClientSession(cookie_jar=jar) as http:
            for person, name in (("person_alpha", "alpha"), ("person_beta", "beta")):
                kratos_id = await _create_identity_with_password(
                    http, admin_url=kratos.admin_url, external_id=person, username=name)
                await _register_binding(bindings, person_id=person,
                                        kratos_identity_id=kratos_id, account_val=f"d-{name}")
            alpha_token, _ = await _mint_session(http, public_url=kratos.public_url,
                                                 username="alpha")
            beta_token, _ = await _mint_session(http, public_url=kratos.public_url,
                                                username="beta")
            sessions = KratosSessionAuthority(public=KratosPublicClient(http, kratos.public_url),
                                              admin=KratosClient(http, kratos.admin_url))
            port = _free_port()
            server = f"http://127.0.0.1:{port}"
            door = build_public_door(
                routes=public_routes(bindings=bindings, sessions=sessions), metrics=Metrics(),
                bindings=bindings, sessions=sessions, portal_origin=PORTAL,
                issuer=HydraClient(http, hydra.admin_url), issuer_url=hydra.public_url,
                resource_url=server,
            )
            runner = await serve(door, port, host="127.0.0.1")
            try:
                alpha, beta = _Browser(http, server, alpha_token), _Browser(http, server,
                                                                              beta_token)
                output = io.StringIO()
                login = asyncio.create_task(asyncio.to_thread(
                    run_login, server=server, stderr=output,
                    sleep=lambda _seconds: time.sleep(0.2)))
                verify_url, user_code = await _code_from(output)

                device = await alpha.follow(verify_url, "device_challenge")
                wrong = {"challenge": device, "user_code": "WRONG123"}
                assert (await alpha.post("code", wrong))[0] == 403
                status, code = await alpha.post("code", {"challenge": device,
                                                         "user_code": user_code})
                assert status == 200, code
                login_challenge = await alpha.follow(code["redirect_to"], "login_challenge")
                # Hydra is told only who the browser's own session proves.
                assert (await alpha.post("login", {"challenge": login_challenge},
                                         bearer=True))[0] == 401
                status, answered = await alpha.post("login", {"challenge": login_challenge})
                assert status == 200, answered
                consent = await alpha.follow(answered["redirect_to"], "consent_challenge")

                # Another person cannot see or approve alpha's waiting sign-in.
                assert await beta.post("consent", {"challenge": consent}) == (
                    403, {"error": "refused"})
                status, shown = await alpha.post("consent", {"challenge": consent})
                assert status == 200 and shown["client"]["name"] == "nora command line"
                decision = {"challenge": consent, "client_id": shown["client"]["id"],
                            "approve": True}
                assert (await beta.post("decision", decision))[0] == 403
                assert (await alpha.post("decision", decision, origin=None))[0] == 403
                assert (await alpha.post("decision", decision,
                                         origin="https://evil.example"))[0] == 403
                status, approved = await alpha.post("decision", decision)
                assert status == 200, approved
                async with http.get(approved["redirect_to"], allow_redirects=False) as done:
                    assert done.status in (302, 303)
                assert await login == 0, output.getvalue()

                kept = next(sign_in_dir().iterdir())
                assert stat.S_IMODE(kept.stat().st_mode) == 0o600
                token, why, _ = signed_in_token(server)
                assert token is not None and token.startswith("ory_at_") and why is None
                read_out, read_err = io.StringIO(), io.StringIO()
                assert await asyncio.to_thread(
                    run_get, base_url=server, token=token, collection="identities",
                    stdout=read_out, stderr=read_err, signed_in=True) == 0
                assert "person_alpha" in read_out.getvalue()
                assert "this device's sign-in" in read_err.getvalue()

                async def status_with(credential: str) -> int:
                    async with http.get(f"{server}/v1/management/identities",
                                        headers={"Authorization": f"Bearer {credential}"}) as r:
                        return r.status

                await bindings.set_lifecycle(person_id="person_alpha",
                                             lifecycle=PersonLifecycle.SUSPENDED)
                assert await status_with(token) == 401
                await bindings.set_lifecycle(person_id="person_alpha",
                                             lifecycle=PersonLifecycle.ACTIVE)
                assert await status_with(token) == 200

                kept.chmod(0o644)  # a sign-in someone else can read is refused, never used
                assert signed_in_token(server)[0] is None
                kept.chmod(0o600)

                out = io.StringIO()
                assert await asyncio.to_thread(run_logout, server=server, stderr=out) == 0, \
                    out.getvalue()
                assert not kept.exists()
                assert await status_with(token) == 401

                # An issuer that cannot answer is unavailable, never «not signed in».
                assert await status_with("ory_at_invented") == 401
                _docker("stop", hydra.container)
                assert await status_with("ory_at_invented") == 503
            finally:
                await runner.cleanup()
