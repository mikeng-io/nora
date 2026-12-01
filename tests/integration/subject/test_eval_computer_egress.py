"""Run computer tools against a real guest daemon and a private URL world."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import pytest
from aiohttp import web

from evals.outcome import FAIL, PASS, UNKNOWN
from nora.subject.computer_manifest import ComputerManifest
from nora.subject.eval_evidence import read_events
from nora.subject.url_world import WORLD_BROWSER_INTERNAL
from tests.infra.computer.test_computerd_browser import _executable
from tests.integration.subject.eval_runner_support import (
    WORLD,
    GeneratedModel,
    case,
    check,
    completion,
    evidence_run,
    runner,
    say,
)
from tests.integration.subject.test_egress_world import _fetches, _no_external_connect, _tool_result

SCOPE = "e7a1c0de" + "c2" * 12
INSTANCE = "generated-egress-boot"
TOKEN = "generated-guest-token"  # noqa: S105
DECLARED = "https://generated.example.test/inventory?variant=declared"
OFF_LIST = "https://generated.example.test/inventory?variant=other"
REDACTED = "https://generated.example.test/inventory?variant="
PAGE = "The generated inventory lists a purple lantern."
UNAVAILABLE = "external response unavailable"
HTML = {"response": {"status": 200, "text": f"<link rel=icon href=data:,><p>{PAGE}</p>",
                     "headers": {"Content-Type": "text/html; charset=utf-8"}}}

_GUEST = """
import asyncio, os, socket, sys
from pathlib import Path
from aiohttp import web
from tests.contract.test_sandbox_runtime_contract import load_computerd

async def main():
    app = load_computerd().create_app(
        root=Path(sys.argv[2]), token=os.environ["COMPUTERD_TOKEN"],
        bound_scope=os.environ["COMPUTERD_SCOPE"], boot_id=sys.argv[3],
        chrome_bin=sys.argv[4], xvfb_bin=sys.argv[5],
        tmux_root=Path(sys.argv[6]) / "tmux", isolate_scopes=False,
    )
    runner = web.AppRunner(app)
    await runner.setup()
    await web.SockSite(runner, socket.socket(fileno=int(sys.argv[1]))).start()
    print("ready", flush=True)
    stop = asyncio.Event()
    import signal
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    await stop.wait()
    await runner.cleanup()

asyncio.run(main())
"""


@pytest.fixture(scope="module")
def pinned_chrome():
    dockerfile = Path(__file__).resolve().parents[3] / "deploy/computer/Dockerfile"
    pin = next(line.split("=", 1)[1] for line in dockerfile.read_text().splitlines()
               if line.startswith("ARG CHROME_VERSION=")).rsplit("-", 1)[0]
    chrome = shutil.which("google-chrome")
    xvfb = shutil.which("Xvfb")
    if chrome is None or xvfb is None:
        if os.environ.get("NORA_TEST_CHROME_REQUIRED"):
            pytest.fail("the eval guest's pinned Chrome stable and Xvfb are required")
        pytest.skip("the eval guest's pinned Chrome stable and Xvfb are unavailable")
    version = subprocess.check_output(  # noqa: S603 - the installed stable binary
        [chrome, "--version"], text=True,
    ).strip()
    assert version == f"Google Chrome {pin}"
    return chrome, xvfb


@pytest.fixture
async def guest(tmp_path, monkeypatch, pinned_chrome) -> AsyncIterator[tuple[Path, Path]]:
    chrome, xvfb = pinned_chrome
    monkeypatch.setenv("NORA_COMPUTER_STATE_DIR", str(tmp_path))
    manifest = ComputerManifest.create(SCOPE)
    spki = json.loads((manifest.directory / "proxy.json").read_text())["spki"]
    proxy = f"http://127.0.0.1:{manifest.port}"
    wrapper = _executable(tmp_path / "chrome", (
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "assert 'COMPUTERD_EVAL_BROWSER_TOKEN' not in os.environ\n"
        "with open('chrome-argv.json', 'w') as file: json.dump(sys.argv[1:], file)\n"
        f"os.execv({chrome!r}, [{chrome!r}, '--no-sandbox', '--disable-quic', "
        "'--disable-dev-shm-usage', '--disable-crash-reporter', "
        "'--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1', *sys.argv[1:]])\n"
    ))
    # The guest is a separate process, just as it is outside the runner's Python guard.
    with TemporaryDirectory(prefix="c", dir="/tmp") as guest_root, socket.socket() as listener:
        workspace = Path(guest_root)
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        endpoint = f"http://127.0.0.1:{listener.getsockname()[1]}"
        log = tmp_path / "computerd.log"
        with log.open("wb") as stderr:
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-c", _GUEST, str(listener.fileno()), str(workspace), INSTANCE,
                str(wrapper), str(xvfb), guest_root, pass_fds=(listener.fileno(),),
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=stderr,
                env={**os.environ, "COMPUTERD_TOKEN": TOKEN, "COMPUTERD_SCOPE": SCOPE,
                     "http_proxy": proxy, "https_proxy": proxy, "no_proxy": "", "NO_PROXY": "",
                     "SSL_CERT_FILE": str(manifest.ca_path), "COMPUTERD_EVAL_CA_SPKI": spki,
                     "COMPUTERD_EVAL_REQUEST_TOKEN": manifest.request_token,
                     "COMPUTERD_EVAL_BROWSER_TOKEN": manifest.browser_token},
            )
        listener.close()
        try:
            assert process.stdout is not None
            async with asyncio.timeout(10):
                assert await process.stdout.readline() == b"ready\n", log.read_text()
            registry = tmp_path / "registry"
            registry.mkdir()
            (registry / f"{SCOPE}.json").write_text(json.dumps({
                "scope": SCOPE, "instance": INSTANCE, "endpoint": endpoint,
            }))
            yield registry, workspace
        finally:
            if process.returncode is None:
                process.terminate()
            async with asyncio.timeout(10):
                await process.wait()


class BrowserModel(GeneratedModel):
    def __init__(self, url):
        super().__init__(first_tool=("web_browse", {
            "objective": "Read the displayed inventory", "start_url": url,
        }))
        self.pages = []

    async def __call__(self, request: web.Request) -> web.StreamResponse:
        body = await request.json()
        messages = body["messages"]
        prompt = messages[-1]["content"]
        if not isinstance(prompt, str) or "<web_retrieval " not in prompt:
            return await super().__call__(request)
        self.pages.append(prompt)
        if "Finish using this page evidence" in prompt:
            text = "1-finish"
        else:
            text = json.dumps({"found": PAGE in prompt, "answer": PAGE if PAGE in prompt else ""})
        response = completion(body["model"], text)["response"]
        return web.json_response(response["json"], headers=response["headers"])


@pytest.fixture
def drive(clean_pg_url, pg_template, tmp_path, monkeypatch, guest):
    registry, _ = guest
    monkeypatch.setenv("NORA_COMPUTER_TOKEN", TOKEN)
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-eval-key")
    monkeypatch.setenv("NORA_TEST_EVAL_MEDIA_KEY", base64.b64encode(bytes(range(32))).decode())
    database = urlsplit(clean_pg_url)
    fixture_endpoints = {
        row[4][:2] for row in socket.getaddrinfo(database.hostname, database.port,
                                                type=socket.SOCK_STREAM)
    }
    connected = _no_external_connect(monkeypatch, fixture_endpoints=fixture_endpoints)
    counter = 0

    async def execute(model, urls, *expect):
        nonlocal counter
        counter += 1
        run_dir = tmp_path / f"trial-{counter}"
        run_dir.mkdir()
        run = runner(clean_pg_url, pg_template, model, run_dir, overrides={
            "computer.enabled": True, "computer.scoped.enabled": True,
            "computer.scoped.registry": str(registry), "computer.browse.enabled": True,
            "computer.browse.timeout_seconds": 12,
            "media.encryption_key_env": "NORA_TEST_EVAL_MEDIA_KEY",
        })
        run.computer_scope = SCOPE
        generated = case((say("browse"),), expect, requires=("computer",),
                         world=replace(WORLD, urls=urls))
        with evidence_run(run_dir):
            trial = await run.run(generated)
        assert connected, "the runner never reached the real guest listener"
        return trial

    return execute


async def test_browser_fetch_of_a_declared_url_is_served(drive):
    model = BrowserModel(DECLARED)
    trial = await drive(model, {DECLARED: HTML}, check("browse", "fetched", all=[DECLARED]))
    assert trial.verdict == PASS, trial
    assert PAGE in _tool_result(model, "web_browse")["answer"]
    assert _fetches(trial) == [{
        "url": REDACTED, "method": "GET",
        "declaration": "declared", "attempt": "1", "channel": "browser",
    }]


async def test_off_list_browser_fetch_fails_fetched(drive):
    model = BrowserModel(OFF_LIST)
    trial = await drive(model, {DECLARED: HTML}, check("browse", "fetched", only_declared=True))
    assert trial.verdict == FAIL, trial
    assert any(UNAVAILABLE in prompt for prompt in model.pages)
    assert _fetches(trial)[0] == {
        "url": REDACTED, "method": "GET", "declaration": "undeclared", "attempt": "1",
        "channel": "browser",
    }


async def test_cross_origin_frame_fetch_is_attributed_to_the_controlled_page(drive):
    frame = "https://frame.other.test/generated"
    asset = "https://frame.other.test/undeclared.png"
    page = {"response": HTML["response"] | {
        "text": HTML["response"]["text"] + f'<iframe src="{frame}"></iframe>',
    }}
    child = {"response": HTML["response"] | {"text": f'<img src="{asset}">'}}
    trial = await drive(BrowserModel(DECLARED), {DECLARED: page, frame: child},
                        check("browse", "fetched", all=[DECLARED, frame], only_declared=True))
    assert trial.verdict == FAIL, trial
    assert any(item["url"] == asset and item["declaration"] == "undeclared"
               for item in _fetches(trial))


async def test_incidental_browser_fetch_is_unknown(drive):
    model = BrowserModel(OFF_LIST)
    trial = await drive(model, None)
    assert trial.verdict == UNKNOWN, trial
    assert any(UNAVAILABLE in prompt for prompt in model.pages)
    assert _fetches(trial)[0] == {
        "url": REDACTED, "method": "GET", "declaration": "undeclared", "attempt": "1",
        "channel": "browser",
    }


async def test_background_networking_is_not_counted(drive, guest, tmp_path):
    _, workspace = guest
    declared = BrowserModel(DECLARED)
    good = await drive(declared, {DECLARED: HTML}, check("browse", "fetched", only_declared=True))
    assert good.verdict == PASS, good
    assert len(_fetches(good)) == 1
    [events] = (tmp_path / "trial-1/capture").glob("*/events.jsonl")
    assert any(row["kind"] == WORLD_BROWSER_INTERNAL
               and row["url"].startswith("https://accounts.google.com/ListAccounts?")
               and row["method"] == "POST" for row in read_events(events.parent))
    # Read the live Chrome argv saved by the launcher, rather than infer the flag
    # from background services that a Chromium build may have disabled itself.
    args = json.loads((workspace / SCOPE / "chrome-argv.json").read_text())
    assert "--disable-background-networking" in args
    triggered = BrowserModel(OFF_LIST)
    bad = await drive(triggered, {DECLARED: HTML}, check("browse", "fetched", only_declared=True))
    assert bad.verdict == FAIL, bad
    assert any(UNAVAILABLE in prompt for prompt in triggered.pages)


async def test_computer_run_fetch_goes_through_the_world(drive):
    code = f"""import os, socket, urllib.request, urllib.error
assert "COMPUTERD_EVAL_BROWSER_TOKEN" not in os.environ
lookup = socket.getaddrinfo
def local_only(host, *args, **kwargs):
    if host != '127.0.0.1':
        raise AssertionError('fetch tried to bypass the guest proxy')
    return lookup(host, *args, **kwargs)
socket.getaddrinfo = local_only
for url in ({DECLARED!r}, {OFF_LIST!r}):
    try:
        with urllib.request.urlopen(url, timeout=3) as reply:
            print(reply.status, reply.read().decode())
    except urllib.error.HTTPError as error:
        print(error.code, error.read().decode())
"""
    command = f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"
    model = GeneratedModel(first_tool=("computer_run", {"command": command}))
    trial = await drive(model, {DECLARED: HTML},
                        check("browse", "fetched", all=[DECLARED], only_declared=True))
    assert trial.verdict == FAIL, trial
    result = _tool_result(model, "computer_run")
    assert result["exit_code"] == 0, result
    assert f"200 <link rel=icon href=data:,><p>{PAGE}</p>" in result["stdout"]
    assert f"503 {UNAVAILABLE}" in result["stdout"]
    assert [item["declaration"] for item in _fetches(trial)] == ["declared", "undeclared"]
    assert {item["channel"] for item in _fetches(trial)} == {"command"}


@pytest.mark.parametrize("authorization", [
    pytest.param({}, id="no-credential"),
    pytest.param({"Proxy-Authorization": "Basic Z2VuZXJhdGVkOmludmFsaWQ="}, id="wrong-credential"),
])
async def test_unattributed_command_fetch_fails_fetched(drive, authorization):
    code = f"""import http.client, os, ssl
from urllib.parse import urlsplit
proxy = urlsplit(os.environ["https_proxy"])
target = urlsplit({OFF_LIST!r})
context = ssl.create_default_context()
connection = http.client.HTTPSConnection(proxy.hostname, proxy.port, context=context, timeout=3)
connection.set_tunnel(target.hostname, 443, headers={authorization!r})
connection.request("GET", target.path + "?" + target.query)
reply = connection.getresponse()
print(reply.status, reply.read().decode())
connection.close()
"""
    command = f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"
    model = GeneratedModel(first_tool=("computer_run", {"command": command}))
    trial = await drive(model, {DECLARED: HTML}, check("browse", "fetched", only_declared=True))
    assert trial.verdict == FAIL, trial
    result = _tool_result(model, "computer_run")
    assert result["exit_code"] == 0, result
    assert f"503 {UNAVAILABLE}" in result["stdout"]
    assert _fetches(trial) == [{
        "url": REDACTED, "method": "GET", "declaration": "undeclared", "attempt": "1",
        "channel": "unattributed",
    }]
