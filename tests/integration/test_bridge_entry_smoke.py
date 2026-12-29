"""Entry smoke — the deployed entry modules against GENERATED config and
fake/absent transports, with env/mount/command taken from the RENDERED
compose service (`docker compose config`), never a handmade env that could
mask a missing DATABASE_URL or a dropped config.toml mount. Each assertion
pins an honest boundary: rendered env parses, the bridge collaborators
construct, and the process stops exactly at the one boundary a smoke cannot
fake (the signal-cli binary, Discord's real auth) — never earlier on a
config or import error, never later pretending the platform connected.
"""
from __future__ import annotations

import asyncio
import http.client
import http.server
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import aiohttp
import pytest

from nora.platform.bridge.calls import BridgeCalls, BridgeEndpoint, BridgeUnavailableError
from nora.web.v1.services import issue_service_credential
from tests.hang_guard import ends
from tests.ports import lease_port

REPO_ROOT = Path(__file__).resolve().parents[2]
WRAPPER = REPO_ROOT / "deploy" / "signal-bridge" / "wrapper.py"
DISCORD_ENTRY = REPO_ROOT / "deploy" / "discord-bridge" / "entry.py"
CORRELATION_KEY = "ab" * 32
GUILD_ID = "999999999999999999"

CREDENTIAL, RECOGNISER = issue_service_credential()
CONTROLLER_CREDENTIAL, CONTROLLER_RECOGNISER = issue_service_credential()

# Every `:?` var docker-compose.yml interpolates — placeholder-but-valid
# shapes: the redis entrypoint refuses passwords outside [A-Za-z0-9_-],
# the correlation key is 64 hex chars.
_DOTENV = {
    "DISCORD_BOT_TOKEN": "fake-token",
    "DISCORD_BRIDGE_ACCOUNT_KEY": "dc-1",
    "INSTAGRAM_BRIDGE_ACCOUNT_KEY": "ig-1",
    "NORA_BRIDGE_CORRELATION_KEY": CORRELATION_KEY,
    "NORA_BRIDGE_TOKEN": "test-bridge-token",
    "NORA_REDIS_CONSUMER_PASSWORD": "consumer-pw",
    "NORA_REDIS_INSPECTOR_PASSWORD": "inspector-pw",
    "NORA_REDIS_PRODUCER_PASSWORD": "producer-pw",
    "POSTGRES_PASSWORD": "postgres-pw",
    "RUSTFS_ROOT_PASSWORD": "rustfs-pw",
    "RUSTFS_ROOT_USER": "rustfs",
    "SIGNAL_ACCOUNT": "+85290000102",
    "SIGNAL_BRIDGE_RECOGNISER": RECOGNISER,
    "DISCORD_BRIDGE_RECOGNISER": RECOGNISER,
    "SIGNAL_BRIDGE_ACCOUNT_KEY": "sig-1",
    "VOICE_CONTROLLER_CREDENTIAL": CREDENTIAL,
    "VOICE_OWNER_RECOGNISER": CONTROLLER_RECOGNISER,
    "WHATSAPP_BRIDGE_ACCOUNT_KEY": "wa-1",
}

# Keys whose ambient host value must NOT leak into the child — a host
# DATABASE_URL filling the gap is exactly the masking a rendered-env test
# exists to prevent.
_STRIP_PREFIXES = (
    "NORA_", "DATABASE_URL", "DISCORD_", "SIGNAL_", "XDG_DATA_HOME",
    "POSTGRES_", "PYTHONUNBUFFERED")



def _redis_url(container) -> str:
    return (f"redis://{container.get_container_host_ip()}:"
            f"{container.get_exposed_port(6379)}/0")


def _rendered_service(name: str, env_file: Path) -> dict:
    """`docker compose config --format json` — the deployment's own rendered
    service: env after interpolation, mounts, command, depends_on."""
    result = subprocess.run(  # noqa: S603 — fixed argv, repo compose file
        ["docker", "compose", "--env-file", str(env_file),
         "config", "--format", "json"],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, f"compose config failed: {result.stderr[-500:]}"
    services = json.loads(result.stdout).get("services") or {}
    assert name in services, f"{name} absent from rendered compose"
    return services[name]


def _write_dotenv(tmp_path: Path) -> Path:
    env_file = tmp_path / "compose.env"
    env_file.write_text(
        "\n".join(f"{k}={v}" for k, v in _DOTENV.items()) + "\n")
    return env_file


def _write_config(
    example_config_path: Path, path: Path, *,
    sidecar_endpoint: str | None = None, music_enabled: bool = False,
) -> Path:
    """The deployment config a test hands `--config` — the shipped template
    (via the `example_config_path` fixture, R-B) with the discord leg
    enabled in bridge mode, so the file is the contract `config.py` is
    written against rather than a bespoke fixture."""
    text = example_config_path.read_text()
    text = text.replace(
        "[platforms.discord]\nenabled = false",
        '[platforms.discord]\nenabled = true\nmode = "bridge"\n'
        'account_key = "dc-1"')
    if sidecar_endpoint is not None:
        text = text.replace(
            "sidecars = []",
            f'sidecars = [{{guild = "{GUILD_ID}", '
            f'endpoint = "{sidecar_endpoint}"}}]')
    if music_enabled:
        text = text.replace(
            "[music]\nenabled = false", "[music]\nenabled = true")
    path.write_text(text)
    return path


def _compose_run(
    clean_pg_url: str, redis_url: str, tmp_path: Path, *,
    service: str, entry: Path, needs_config_mount: bool,
) -> tuple[dict, list[str]]:
    """`(env, argv)` for a host-side run of a deployed entry — the RENDERED
    compose environment verbatim except the two things a smoke is allowed
    to substitute (fixture endpoints, container paths → tmp_path). A var or
    mount the deployment forgot FAILS here, never silently defaults."""
    svc = _rendered_service(service, _write_dotenv(tmp_path))
    rendered = svc.get("environment") or {}
    for required in (
            "DATABASE_URL", "NORA_BRIDGE_ATTACH_DIR", "NORA_BRIDGE_JOURNAL",
            "NORA_REDIS_URL", "NORA_BRIDGE_RECOGNISER",
            "NORA_BRIDGE_ACCOUNT_KEY", "NORA_BRIDGE_CORRELATION_KEY"):
        assert required in rendered, (
            f"rendered {service} lost {required} — the entry reads it")
    mounts = {v.get("target") for v in svc.get("volumes") or []}
    env = {
        k: v for k, v in os.environ.items()
        if not k.startswith(_STRIP_PREFIXES)}
    for key, raw in rendered.items():
        if raw is None:
            continue
        if key == "DATABASE_URL":
            env[key] = clean_pg_url                       # fixture endpoint
        elif key == "NORA_REDIS_URL":
            env[key] = redis_url                    # fixture endpoint
        elif key == "DISCORD_BOT_TOKEN":
            env[key] = "fake-token"                 # never a platform connect
        elif raw.startswith("/"):
            env[key] = str(tmp_path / "container-root" / raw.lstrip("/"))
        else:
            env[key] = raw
    env["NORA_BRIDGE_PORT"] = str(lease_port())     # fixture endpoint
    # The projection volume target, mapped to a host path like the rest.
    env.setdefault(
        "NORA_BRIDGE_PROJECTION_DIR", str(tmp_path / "projection"))
    env["PYTHONUNBUFFERED"] = "1"
    argv = [sys.executable, str(entry)]
    if needs_config_mount:
        assert "/app/config.toml" in mounts, (
            f"{service} lost its read-only config.toml mount — the entry "
            "reads [platforms.discord]/[speech.tts]/[music] from it")
        command = svc.get("command") or []
        assert command, f"{service} lost its --config command"
        argv += [
            str(tmp_path / "config.toml") if a == "/app/config.toml" else a
            for a in command]
    return env, argv


def _run(argv: list[str], env: dict, *, timeout: float = 30) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 — fixed argv, generated env only
        argv, cwd=REPO_ROOT, env=env, capture_output=True, text=True,
        timeout=timeout)


def test_signal_wrapper_refuses_without_account_key(
        clean_pg_url, _redis_container, tmp_path):
    env, argv = _compose_run(
        clean_pg_url, _redis_url(_redis_container), tmp_path,
        service="signal-bridge", entry=WRAPPER, needs_config_mount=False)
    del env["NORA_BRIDGE_ACCOUNT_KEY"]
    result = _run(argv, env)
    assert result.returncode != 0
    assert "ACCOUNT_KEY" in result.stderr


def test_signal_wrapper_reaches_the_cli_boundary(
        clean_pg_url, _redis_container, tmp_path):
    """Full rendered env: journal preflight + replay spawn + bridge
    construction all succeed; the process stops at `/usr/local/bin/signal-cli`
    — the image's one real prerequisite — with the honest spawn error, never a
    config/import failure first."""
    env, argv = _compose_run(
        clean_pg_url, _redis_url(_redis_container), tmp_path,
        service="signal-bridge", entry=WRAPPER, needs_config_mount=False)
    result = _run(argv, env)
    assert result.returncode == 1
    assert "signal-cli" in result.stderr
    assert "ACCOUNT_KEY" not in result.stderr
    # The preflight probed the journal before ever touching the binary.
    journal = Path(env["NORA_BRIDGE_JOURNAL"])
    assert journal.parent.exists()


@pytest.mark.parametrize("asked", [False, True], ids=["mended", "asked to stop"])
async def test_signal_wrapper_tells_a_broken_journal_and_never_starts_signal_cli(
        clean_pg_url, _redis_container, tmp_path, asked):
    env, argv = _compose_run(
        clean_pg_url, _redis_url(_redis_container), tmp_path,
        service="signal-bridge", entry=WRAPPER, needs_config_mount=False)
    folder = Path(env["NORA_BRIDGE_JOURNAL"]).parent
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.write_text("in the way")
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=REPO_ROOT, env=env,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    health = None
    try:
        async with asyncio.timeout(30), BridgeCalls(BridgeEndpoint(
                f"http://127.0.0.1:{env['NORA_BRIDGE_PORT']}", CREDENTIAL)) as calls:
            while health is None:
                assert proc.returncode is None, "it ended before it could tell"
                try:
                    health = await calls.health()
                except BridgeUnavailableError:
                    await asyncio.sleep(0.1)
        assert (health["session"]["reason"], health["capture"]["reason"]) == (
            "daemon_unreachable", "journal_broken")
        if asked:
            proc.send_signal(signal.SIGTERM)
        else:
            folder.unlink()  # mended: it ends, and Compose starts it anew
        async with asyncio.timeout(30):
            out, err = await proc.communicate()
        assert (proc.returncode, b"journal broken" in out) == (0 if asked else 1, True)
        assert b"FileNotFoundError" not in err, "signal-cli, which is not here, was started"
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


def test_discord_entry_refuses_without_account_key(
        clean_pg_url, _redis_container, tmp_path, example_config_path):
    _write_config(example_config_path, tmp_path / "config.toml")
    env, argv = _compose_run(
        clean_pg_url, _redis_url(_redis_container), tmp_path,
        service="discord-bridge", entry=DISCORD_ENTRY, needs_config_mount=True)
    del env["NORA_BRIDGE_ACCOUNT_KEY"]
    result = _run(argv, env)
    assert result.returncode != 0
    assert "ACCOUNT_KEY" in result.stderr


class _Refuses(http.server.BaseHTTPRequestHandler):
    """Discord's answer to a made-up token, whatever is asked."""

    def do_GET(self) -> None:
        said = b'{"message": "401: Unauthorized", "code": 0}'
        self.send_response(401)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(said)))
        self.end_headers()
        self.wfile.write(said)

    def log_message(self, *_args: object) -> None: ...


@pytest.fixture
def refusing_discord() -> Iterator[str]:
    """Where Discord is for an entry: the real one, or a name server on the way to it, would decide
    how long the entry takes to connect and to stop."""
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Refuses) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}/api/v10"
        server.shutdown()


def test_discord_entry_serves_v1_before_connecting(
        clean_pg_url, _redis_container, tmp_path, example_config_path, refusing_discord):
    """Its part of the API answers before `bridge.start()` has finished its attempt to connect: a
    real `discord.Client` is refused with a made-up token and tries again with the site up."""
    _write_config(example_config_path, tmp_path / "config.toml")
    env, argv = _compose_run(
        clean_pg_url, _redis_url(_redis_container), tmp_path,
        service="discord-bridge", entry=DISCORD_ENTRY, needs_config_mount=True)
    env["DISCORD_API_BASE"] = refusing_discord
    port = int(env["NORA_BRIDGE_PORT"])
    proc = subprocess.Popen(  # noqa: S603 — fixed argv, rendered env only
        argv, cwd=REPO_ROOT, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        served = False
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and proc.poll() is None:
            try:
                conn = http.client.HTTPConnection(
                    "127.0.0.1", port, timeout=2)
                conn.request("GET", "/ready")
                status = conn.getresponse().status
                conn.close()
                assert status == 200  # the rendered settings told it who Nora is
                served = True
                break
            except OSError:
                time.sleep(0.1)
        assert served, (
            "entry never served /v1 — config or import failed first: "
            f"rc={proc.poll()}")
        # Each caller has a credential of its own, and it opens no more than that caller needs.
        for path, credential, expected in (
                ("/v1/system/health", CREDENTIAL, 200), ("/v1/system/health", "made-up", 401),
                ("/v1/voice/lists", CREDENTIAL, 200), ("/v1/voice/lists", "made-up", 401),
                ("/v1/voice/lists", CONTROLLER_CREDENTIAL, 404),
                ("/v1/platform/own-accounts", CREDENTIAL, 503), ("/metrics", "", 200)):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
            conn.request("GET", path, headers={"Authorization": f"Bearer {credential}"})
            assert conn.getresponse().status == expected, path
            conn.close()
        proc.send_signal(signal.SIGTERM)  # it ends as it is asked to, still trying to connect
        with ends():
            assert proc.wait() == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
    err = proc.stderr.read() if proc.stderr else ""
    assert "ACCOUNT_KEY" not in err
    assert "ModuleNotFoundError" not in err


async def test_discord_entry_owns_the_voice_graph_from_the_deployed_config(
        clean_pg_url, _redis_container, tmp_path, example_config_path, refusing_discord):
    """The rendered compose environment and a generated config with one audio controller: the
    process has the player of that server, takes its controller's events, refuses those of a
    server that is not configured, and has made its folder for attachments."""
    _write_config(
        example_config_path, tmp_path / "config.toml",
        sidecar_endpoint="http://127.0.0.1:1", music_enabled=True)
    env, argv = _compose_run(
        clean_pg_url, _redis_url(_redis_container), tmp_path,
        service="discord-bridge", entry=DISCORD_ENTRY, needs_config_mount=True)
    env["DISCORD_API_BASE"] = refusing_discord
    base = f"http://127.0.0.1:{env['NORA_BRIDGE_PORT']}"
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=REPO_ROOT, env=env,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        deadline = time.monotonic() + 30
        async with aiohttp.ClientSession() as http:
            while True:
                assert proc.returncode is None, "entry died before serving /v1"
                try:
                    async with http.get(f"{base}/live") as r:
                        if r.status == 200:
                            break
                except aiohttp.ClientError:
                    pass
                assert time.monotonic() < deadline, "entry never served"
                await asyncio.sleep(0.2)

            async with http.get(f"{base}/v1/voice/lists", headers=_as(CREDENTIAL)) as r:
                (listed,) = (await r.json())["payload"]["items"]
            assert (listed["id"], listed["state"], listed["run"]) == (GUILD_ID, "idle", None)

            async def report(**changed) -> tuple[str, str | None]:
                event = {
                    "id": "evt-1", "kind": "playback_event", "subject": GUILD_ID, "number": 1,
                    "event": "speech_finished", "generation": "run-1", **changed}
                async with http.post(f"{base}/v1/voice/operations", json=event,
                                     headers=_as(CONTROLLER_CREDENTIAL)) as r:
                    told = await r.json()
                    return told["outcome"], (told.get("payload") or {}).get("recorded_at")

            # Discord never comes here, so what was playing is not known, and it is asked to tell
            # it again.
            assert await report() == ("unavailable", None)
            assert (await report(id="evt-2", subject="not-configured"))[0] == "rejected"

            key, blob = str(uuid4()), b"\x01\x02\x03" * 16
            async with BridgeCalls(BridgeEndpoint(base, CREDENTIAL)) as calls:
                await calls.put_file(key, blob)
                assert (Path(env["NORA_BRIDGE_ATTACH_DIR"]) / key).read_bytes() == blob
                assert await calls.get_file(key) == blob
    finally:
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=10)
            except TimeoutError:
                proc.kill()


def _as(credential: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {credential}"}
