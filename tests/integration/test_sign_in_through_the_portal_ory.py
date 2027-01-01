"""Integration: the command line and an MCP client sign in and out through the release's own way to
the issuer, which is the real pinned Caddy with its shipped files before the real pinned Hydra with
the released settings. The test plays the person's browser."""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import aiohttp
import yaml
from yarl import URL

from nora.clients import run_logout, signed_in_token
from nora.clients.login import COMMAND_LINE_SIGN_INS
from nora.clients.mcp_login import MCP_SIGN_INS
from scripts.ci_images import image_for_ci
from scripts.komodo_deploy import Issuer
from tests.integration.managed_ory import _docker
from tests.integration.test_client_sign_in_ory import (
    DEVICE_GRANT,
    PORTAL,
    _nora_login,
    _own_sign_ins,
    _World,
    _world,
    pytestmark,
)
from tests.integration.test_mcp_sign_in_ory import (
    _begun,
    _decide,
    _ended,
    _nora,
    _own_folders,
    _registered,
)
from tests.ports import lease_port
from tests.web.test_mcp_server_v1 import OpenedDesk

__all__ = ["_own_folders", "pytestmark"]

ROOT = Path(__file__).resolve().parents[2]
FILES = ROOT / "deploy/portal"
#: Said for the secrets that a host gives, which protect nothing here.
SECRETS = dict.fromkeys(
    ("SECRETS_SYSTEM", "SECRETS_COOKIE", "OIDC_SUBJECT_IDENTIFIERS_PAIRWISE_SALT"),
    "generated-" * 4)
CLIENT = {"client_name": "x", "token_endpoint_auth_method": "none"}


async def _ask(world: _World, method: str, url: str, **sent: Any) -> tuple[int, Any]:
    """The status and the answer, at the address exactly as it is written."""
    async with world.http.request(method, URL(url, encoded=True), allow_redirects=False,
                                  **sent) as resp:
        text = await resp.text()
        return resp.status, json.loads(text) if text.startswith("{") else text


@asynccontextmanager
async def _behind_the_portal(
    tmp_path: Path, desk: OpenedDesk | None = None,
) -> AsyncIterator[tuple[_World, str]]:
    """Nora's world with the released issuer, and the address of the file server before it."""
    port = lease_port()
    issuer = f"http://127.0.0.1:{port}"
    released = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["x-nora-issuer"]
    config = tmp_path / "hydra"
    config.mkdir()
    (config / "hydra.dev.yaml").write_text(released["configs"]["ory-hydra"]["content"])
    pages = tmp_path / "pages"  # without a page, an address left open would be a 404 as well
    pages.mkdir()
    (pages / "index.html").write_text("the portal's page")
    for made in (config, pages, *config.iterdir(), *pages.iterdir()):
        made.chmod(0o755 if made.is_dir() else 0o644)  # the container's user is nobody here
    told = Issuer(issuer, PORTAL).environment()
    opened = {} if desk is None else {"routes": desk.routes(), "operations": desk.operations()}
    # From its container the file server reaches no door on this machine's loopback.
    async with _world(tmp_path, told=told | SECRETS, hydra_config=config, host="0.0.0.0",
                      **opened) as world:
        hydra = _docker("inspect", "-f", "{{.NetworkSettings.Networks.bridge.IPAddress}}",
                        world.hydra.container).stdout.strip()
        name = f"nora-mit-{uuid.uuid4().hex[:10]}-portal"
        image = re.findall(r"^FROM (\S+)$", (FILES / "Dockerfile").read_text(), re.M)[-1]
        try:
            _docker("run", "-d", "--name", name, "-p", f"127.0.0.1:{port}:8080",
                    "--add-host", "host.docker.internal:host-gateway",
                    "--add-host", f"portal-issuer:{hydra}", "-v", f"{FILES}:/etc/caddy:ro",
                    "-v", f"{pages}:/srv:ro",
                    "-e", "NORA_ISSUER_ROUTES=/etc/caddy/issuer.caddy",
                    "-e", f"NORA_PUBLIC_DOOR=host.docker.internal:{urlsplit(world.server).port}",
                    image_for_ci(image))
            for _ in range(200):
                try:
                    if (await _ask(world, "GET", f"{issuer}/.well-known/jwks.json"))[0] == 200:
                        break
                except aiohttp.ClientError:
                    pass
                await asyncio.sleep(0.05)
            yield world, issuer
        finally:
            _docker("rm", "-f", "-v", name)


async def test_the_command_line_and_an_mcp_client_sign_in_and_out_through_the_file_server(
    tmp_path: Path,
) -> None:
    async with _behind_the_portal(tmp_path, OpenedDesk()) as (world, issuer):
        await _nora_login(world)
        token, why, _ = signed_in_token(world.server)
        assert token is not None and why is None and await world.status_with(token) == 200
        device = json.loads(COMMAND_LINE_SIGN_INS.file_for(world.server).read_text())

        login, address = await _begun(world)
        assert address.startswith(f"{issuer}/oauth2/auth?")
        await _decide(world, address)
        code, said = await _ended(login)
        assert code == 0, said
        model = json.loads(MCP_SIGN_INS.file_for(world.server).read_text())
        assert len(await _own_sign_ins(world)) == 2

        for kept in (device, model):
            assert kept["registration_client_uri"] == (
                f"{issuer}/oauth2/register/{kept['client_id']}")
            assert (await _registered(world, kept["client_id"]))[0] == 200
        assert await asyncio.to_thread(run_logout, server=world.server) == 0
        code, said = await _ended(await _nora("logout", world.server))
        assert code == 0 and "signed out" in said, said
        for kept in (device, model):
            assert (await _registered(world, kept["client_id"]))[0] == 404
            assert not (await world.introspect(kept["access_token"]))["active"]


async def test_the_released_issuer_opens_what_a_sign_in_needs_and_nothing_else(
    tmp_path: Path,
) -> None:
    async with _behind_the_portal(tmp_path) as (world, issuer):
        for name in ("openid-configuration", "oauth-authorization-server"):
            status, said = await _ask(world, "GET", f"{issuer}/.well-known/{name}")
            assert (status, said["issuer"]) == (200, issuer)
            assert await _ask(world, "HEAD", f"{issuer}/.well-known/{name}") == (200, "")
            assert said["registration_endpoint"] == f"{issuer}/oauth2/register"
            assert said["device_authorization_endpoint"] == f"{issuer}/oauth2/device/auth"
        # Nora's own, of the resource she is.
        status, said = await _ask(world, "GET", f"{issuer}/.well-known/oauth-protected-resource")
        assert (status, said["resource"], said["authorization_servers"]) == (
            200, world.server, [issuer])

        status, client = await _ask(world, "POST", f"{issuer}/oauth2/register", json={
            **CLIENT, "grant_types": [DEVICE_GRANT, "refresh_token"]})
        assert (status, client["scope"]) == (201, "offline_access"), client
        status, flow = await _ask(world, "POST", f"{issuer}/oauth2/device/auth", data={
            "client_id": client["client_id"], "scope": "offline_access"})
        assert (status, flow["verification_uri"]) == (200, f"{issuer}/oauth2/device/verify")

        own = client["registration_client_uri"]
        bearer = {"Authorization": f"Bearer {client['registration_access_token']}"}
        for method, url, headers in (
                ("DELETE", own, {}), ("GET", own, bearer), ("PUT", own, bearer),
                ("PUT", f"{issuer}/oauth2/auth", {}),
                ("POST", f"{issuer}/oauth2/device/verify", {}),
                ("POST", f"{issuer}/.well-known/jwks.json", {}),
                ("DELETE", f"{own}?access_token={client['registration_access_token']}", {}),
                ("DELETE", own.replace("register", "%72egister"), bearer),
                ("DELETE", f"{own}/", bearer), ("GET", f"{issuer}/oauth2/sessions/logout", {}),
                ("POST", f"{issuer}/oauth2/revoke", bearer),
                ("GET", f"{issuer}/oauth2/register", {}),
                ("GET", f"{issuer}/oauth2/fallbacks/error", {})):
            closed = await _ask(world, method, url, headers=headers)
            assert closed == (404, ""), (method, url)
        assert (await _registered(world, client["client_id"]))[0] == 200
        # Hydra's own word on a token that is not this client's.
        assert (await _ask(world, "DELETE", own, headers={"Authorization": "Bearer no"}))[0] == 401
        assert (await _ask(world, "DELETE", own, headers=bearer))[0] == 204
        assert (await _registered(world, client["client_id"]))[0] == 404


async def test_a_stranger_cannot_make_the_issuer_ask_its_own_network(tmp_path: Path) -> None:
    async with _behind_the_portal(tmp_path) as (world, issuer):
        code = {**CLIENT, "grant_types": ["authorization_code"], "response_types": ["code"],
                "redirect_uris": ["https://a.example/back"]}
        assert (await _ask(world, "POST", f"{issuer}/oauth2/register", json=code))[0] == 201
        for inside in ("http://127.0.0.1:4445/admin/clients", "http://172.17.0.1/x",
                       "http://10.0.0.1/x", "http://192.168.0.1/x"):
            for more in ({"request_uris": [inside]}, {
                    "token_endpoint_auth_method": "private_key_jwt", "jwks_uri": inside}):
                status, said = await _ask(
                    world, "POST", f"{issuer}/oauth2/register", json={**code, **more})
                assert (status, said["error"]) == (400, "invalid_client_metadata"), more
        # What it lets somebody register it still does not connect to.
        for inside in ("http://169.254.169.254/x", "http://100.64.0.1/x", "http://0.0.0.0:4445/x"):
            status, client = await _ask(world, "POST", f"{issuer}/oauth2/register", json={
                **code, "request_uris": [inside], "jwks_uri": inside})
            assert status == 201, client
            async with world.http.get(f"{issuer}/oauth2/auth", allow_redirects=False, params={
                    "client_id": client["client_id"], "response_type": "code", "scope": "openid",
                    "state": "generated-state", "redirect_uri": "https://a.example/back",
                    "request_uri": inside}) as resp:
                said = parse_qs(urlsplit(resp.headers["Location"]).query)
            assert said["error"] == ["invalid_request_uri"], said
            assert "prohibited IP address" in said["error_description"][0]
