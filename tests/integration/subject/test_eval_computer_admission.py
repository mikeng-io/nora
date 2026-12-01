from __future__ import annotations

from dataclasses import replace

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from nora.domain.computer import SandboxStatus, computer_unit_scope
from nora.domain.computer_vms import ScopedEndpoint
from nora.infra.computer.browser import connect_browser_cdp
from nora.infra.computer.scoped import ScopedComputerdRuntime
from nora.subject.computer_dependency import EvalComputer
from nora.subject.computer_manifest import ComputerManifest
from nora.subject.environment import IsolatedServices
from nora.subject.eval_evidence import EvidenceError
from nora.subject.url_world import UrlWorld
from nora.testing import FakeScopeEndpoints
from tests.contract.test_sandbox_runtime_contract import load_computerd
from tests.infra.computer.test_computerd_browser import _serve, fakes  # noqa: F401

SCOPE = "e7a1c0de" + "ab" * 12
INSTANCE = "generated-eval-boot"
TOKEN = "generated-eval-auth"  # noqa: S105
HEADERS = {"Authorization": f"Bearer {TOKEN}", "X-Computerd-Instance": INSTANCE}


@pytest.fixture
async def server(tmp_path):
    app = load_computerd().create_app(
        root=tmp_path, token=TOKEN, isolate_scopes=False, bound_scope=SCOPE, boot_id=INSTANCE)
    async with TestServer(app) as listening:
        yield listening


def _environment(computer, *, applications=None, **kwargs):
    return IsolatedServices(
        database_url="postgresql:///", applications=applications or {},
        computer=computer, url_world=UrlWorld({}), **kwargs)


def _computer(server) -> EvalComputer:
    return EvalComputer(ScopedEndpoint(SCOPE, str(server.make_url("")), instance=INSTANCE), TOKEN)


@pytest.mark.parametrize("wrong", ["scope", "instance"])
async def test_identity_verified_before_admission(server, wrong):
    computer = _computer(server)
    mismatch = replace(computer, endpoint=replace(
        computer.endpoint, **{wrong: "e7a1c0de" + "ff" * 12 if wrong == "scope" else "old-boot"}))
    bad = _environment(mismatch)
    with pytest.raises(EvidenceError, match="identity does not match"):
        async with bad:
            pytest.fail("an unverified computer was admitted")
    assert bad.computer_endpoint is None
    async with _environment(computer) as good:
        assert good.computer_endpoint == computer.endpoint


async def test_ordinary_operation_admitted(server, tmp_path):
    computer = _computer(server)
    endpoints = FakeScopeEndpoints()
    endpoints.by_scope[SCOPE] = computer.endpoint
    runtime = ScopedComputerdRuntime(endpoints=endpoints, token=TOKEN)
    async with _environment(computer) as env:
        write = await runtime.write_text(scope=SCOPE, path="readback.txt", content="generated")
        assert write.status == SandboxStatus.OK, write
        env.check()
    assert (tmp_path / SCOPE / "readback.txt").read_text() == "generated"


async def test_browser_websocket_handshake_and_frames_admitted(
    fakes, tmp_path, monkeypatch,  # noqa: F811
):
    from tests.infra.computer.test_computerd_browser import TOKEN as BROWSER_TOKEN

    monkeypatch.setenv("NORA_COMPUTER_STATE_DIR", str(tmp_path))
    manifest = ComputerManifest.create(SCOPE)
    monkeypatch.setenv("https_proxy", f"http://127.0.0.1:{manifest.port}")
    monkeypatch.setenv("COMPUTERD_EVAL_CA_SPKI", manifest.spki)
    monkeypatch.setenv("COMPUTERD_EVAL_REQUEST_TOKEN", manifest.request_token)
    monkeypatch.setenv("COMPUTERD_EVAL_BROWSER_TOKEN", manifest.browser_token)
    daemon = load_computerd()

    async def authenticate(_browser, _target, _proxy, _password):
        pass

    monkeypatch.setattr(daemon.Browser, "_authenticate_eval_proxy", authenticate)
    server = await _serve(fakes, daemon=daemon, bound_scope=SCOPE,
                          boot_id=INSTANCE, isolate_scopes=False)
    endpoint = _computer(server).endpoint
    computer = EvalComputer(endpoint, BROWSER_TOKEN)

    def connect():
        return connect_browser_cdp(
            base_url=endpoint.base_url, token=BROWSER_TOKEN, scope=SCOPE, instance=INSTANCE)

    try:
        # Start the fake Chrome outside the subject's subprocess guard. The live
        # in-process computerd relays each guarded client frame through its pipe.
        async with connect():
            pass
        async with _environment(computer) as env:
            for _ in range(2):
                async with connect() as cdp:
                    version = await cdp.call("Browser.getVersion")
                    assert "--remote-debugging-pipe" in version["argv"]
            env.check()
    finally:
        await server.close()


async def test_wrong_scope_refused(server):
    async with _environment(_computer(server)) as env, aiohttp.ClientSession() as client:
        wrong = computer_unit_scope("generated")
        with pytest.raises(aiohttp.ClientOSError):
            await client.post(server.make_url("/v1/state"), json={"scope": wrong}, headers=HEADERS)
        with pytest.raises(aiohttp.ClientOSError):
            await client.ws_connect(server.make_url(f"/v1/browser?scope={wrong}"), headers=HEADERS)
        assert [row["operation"] for row in env.denied] == ["computer_scope", "computer_scope"]


async def test_other_host_or_port_refused(server):
    async def sentinel(_):
        pytest.fail("the external listener received a computer request")

    app = web.Application()
    app.router.add_post("/v1/state", sentinel)
    env = _environment(_computer(server), applications={"llm.base_url": app})
    async with env, aiohttp.ClientSession() as client:
        targets = (
            env.urls["llm.base_url"] + "/v1/state",
            server.make_url("/v1/state").with_host("127.0.0.2"),
        )
        for url in targets:
            with pytest.raises(aiohttp.ClientOSError):
                await client.post(url, json={"scope": SCOPE}, headers=HEADERS)
        assert [row["operation"] for row in env.denied] == ["computer_origin"] * 2
