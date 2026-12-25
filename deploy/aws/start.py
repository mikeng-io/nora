"""Starts Nora in a function on AWS Lambda: writes her files to /tmp, then runs her command."""

import importlib
import json
import os
import random
import runpy
import socket
import ssl
import subprocess
import sys
import threading
import time
import tomllib
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen

import boto3
import tomlkit

HERE = Path("/tmp/nora")  # noqa: S108 -- the only place a function can write
FILES = ("config.toml", "identity.toml", "policy.toml", "secret.toml")
DOOR = "nora.app.public_door_process"
#: Where the door listens, and what is asked before a call goes there. The server of the pages is
#: before both, on the port AWS's calls come to.
DOOR_PORT, WAKE_PORT = 8081, 8082
#: More than any correction of the wall clock, less than any snapshot waits.
HELD_SECONDS = 1.0

_running = time.monotonic
_ahead = _seen = time.time() - _running()
_reading = threading.RLock()


def monotonic() -> float:
    """The running clock, moved on by the time this process was held in a snapshot, when it stands
    still: an old right or a dead connection would look new. Copies of one snapshot would also draw
    the same random numbers, of which the ids of traces are made."""
    global _ahead, _seen
    with _reading:
        before, _seen = _seen, time.time() - _running()
        if (held := _seen - before) > HELD_SECONDS:
            random.seed()
            ssl.RAND_add(os.urandom(32), 32)
            _ahead += held
        return _running() + _ahead


def _put(into: dict, values: dict) -> None:
    """Set each value, table by table, and leave every other key of `into` as it is."""
    for key, value in values.items():
        if isinstance(value, dict):
            _put(into.setdefault(key, {}), value)
        else:
            into[key] = value


def portal_origin() -> str:
    """Where people open the web app. The stack cannot tell it to the function that serves it."""
    address = os.environ.get("PORTAL") or boto3.client("lambda").get_function_url_config(
        FunctionName=os.environ["AWS_LAMBDA_FUNCTION_NAME"], Qualifier="now")["FunctionUrl"]
    return address.rstrip("/")


def settings() -> dict:
    """What only the stack knows, and what a function needs: it is frozen between calls, and one
    folder of its disk can be written to."""
    sign_in = os.environ["SIGN_IN"]
    return {
        "store": {"database_url_env": "DATABASE_URL", "migrate_at_start": False,
                  "keep_connections": False, "data_dir": str(HERE / "data")},
        "media": {"rustfs": {"enabled": True, "region": os.environ["AWS_REGION"],
                             "bucket": os.environ["BUCKET"]}},
        "identity": {"backend": "managed", "managed": {
            "region": os.environ["AWS_REGION"],
            "kratos_admin_url": f"{sign_in}/kratos-admin",
            "kratos_public_url": f"{sign_in}/kratos-public",
            "keto_read_url": f"{sign_in}/keto-read",
            "keto_write_url": f"{sign_in}/keto-write"}},
        "api": {"public": {
            "enabled": True, "host": "127.0.0.1", "port": DOOR_PORT,
            "portal_origin": portal_origin(),
            # A stream would hold a run, which is paid for by the second, for each open page.
            "live_changes": False}},
        "work_queue": {"queue": os.environ["QUEUE"],
                       "schedule_role": os.environ["SCHEDULE_ROLE"]},
        # X-Ray writes them into the stack's own log group. No words are in them.
        "obs": {"tracing": {
            "enabled": True, "exporter": "otlp_http", "aws_log_group": os.environ["SPANS"],
            "endpoint": f"https://xray.{os.environ['AWS_REGION']}.amazonaws.com/v1/traces"}},
        # Its jobs live in the process that started them, and a function's ends with its call.
        "subagent": {"enabled": False},
        # Her work alone may rent one, and does where the installer has set `enabled`.
        "computer": ({"code_interpreter": {"arn": os.environ["COMPUTER"]}}
                     if "COMPUTER" in os.environ else {"enabled": False}),
    }


def write_files() -> None:
    """The installer's four files, with what only the stack knows put into config.toml."""
    secrets = boto3.client("secretsmanager")

    def secret(name: str, **which: str) -> str:
        return secrets.get_secret_value(SecretId=os.environ[name], **which)["SecretString"]

    files = json.loads(secret("FILES_SECRET", VersionId=os.environ["FILES_VERSION"]))
    if missing := [name for name in FILES if name not in files]:
        raise ValueError(f"the secret with Nora's files has no {', '.join(missing)}")
    config = tomllib.loads(files["config.toml"])
    _put(config, settings())
    files["config.toml"] = tomlkit.dumps(config)
    # The hour she thinks it is. AWS lets nobody set it on a function, whose own is UTC.
    os.environ["TZ"] = config.get("cognition", {}).get("timezone", "Asia/Hong_Kong")
    time.tzset()
    os.umask(0o077)
    HERE.mkdir(exist_ok=True)
    if not (HERE / "nora").exists():  # a folder in config.toml is looked for beside it
        (HERE / "nora").symlink_to("/app/nora")
    for name in FILES:
        (HERE / name).write_text(files[name])
    # Neon's own address asks for less than Nora takes: a checked certificate and nothing else.
    address = secret("DATABASE_SECRET").partition("?")[0].partition("://")[2]
    os.environ["DATABASE_URL"] = f"postgresql+asyncpg://{address}?sslmode=verify-full"


def migrate() -> str:
    """Bring the database to this image's schema; the reason when that fails, else nothing."""
    try:
        write_files()
    except Exception as exc:  # whatever it is, the stack has to hear it
        return _said(exc)
    ran = subprocess.run(
        [sys.executable, "-m", "nora", "--config", str(HERE / "config.toml"), "migrate"],
        capture_output=True, text=True)
    print(ran.stdout, ran.stderr, flush=True)
    # Its last words, which start with the reason and can end with the whole schema.
    said = ran.stderr.rpartition("\nerror: ")[2] or "it was killed"
    # An update that is undone calls the old image, whose door takes a newer schema too.
    newer = "Can't locate revision identified by" in said
    return "" if ran.returncode == 0 or newer else said[:1000]


def _said(exc: Exception) -> str:
    return f"Nora's files could not be written: {type(exc).__name__}: {exc}"


class DeployStep(BaseHTTPRequestHandler):
    """CloudFormation's call, which waits for an answer at an address of its own."""

    def do_GET(self) -> None:
        self._end()

    def do_POST(self) -> None:
        event = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        reason = "" if event["RequestType"] == "Delete" else migrate()
        answer = {
            "Status": "FAILED" if reason else "SUCCESS", "Reason": reason,
            "PhysicalResourceId": "schema",
            **{key: event[key] for key in ("StackId", "RequestId", "LogicalResourceId")}}
        # The address is signed for a request without a content type.
        urlopen(Request(event["ResponseURL"], json.dumps(answer).encode(),
                        {"Content-Type": ""}, method="PUT"), timeout=30).close()
        self._end()

    def _end(self) -> None:
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()


class Wake(BaseHTTPRequestHandler):
    """Asked before each call of Nora's API: the first one has her started, and all wait for her."""

    called = threading.Event()

    def do_GET(self) -> None:
        self.called.set()
        while True:
            try:
                socket.create_connection(("127.0.0.1", DOOR_PORT)).close()
                break
            except OSError:  # she is still starting; if she cannot, this process ends
                time.sleep(0.05)
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *_: object) -> None:
        """Nothing: a line for each call of the API would say who asked for what."""


def serve_pages() -> None:
    """The web app's own server with its own settings, as at home, and its way to wake the door.
    It is not given this function's environment, but runs as the same user, who could read it.
    Without it the function ends, and AWS starts another."""
    waker = ThreadingHTTPServer(("127.0.0.1", WAKE_PORT), Wake)
    threading.Thread(target=waker.serve_forever, daemon=True).start()
    server = subprocess.Popen(
        ["/opt/nora/caddy", "run", "--config", "/etc/caddy/Caddyfile"],
        env={"HOME": "/tmp", "NORA_PUBLIC_DOOR": f"127.0.0.1:{DOOR_PORT}",  # noqa: S108
             "NORA_WAKE": f"127.0.0.1:{WAKE_PORT}",
             "NORA_ISSUER_ROUTES": "/opt/nora/door.caddy"})
    threading.Thread(target=lambda: (server.wait(), os._exit(1)), daemon=True).start()


def load_door() -> None:
    """All that the door is made of, but not the door: that is nearly all of its start, and of what
    it does alone the snapshot may hold nothing. Her files and the web app's address are read later."""
    time.monotonic = monotonic  # before any of hers takes the name
    runpy.run_module(DOOR, run_name="loaded", alter_sys=True)
    for area in importlib.import_module("nora.app.public_door").AREAS:
        importlib.import_module(f"nora.{area}").wire  # noqa: B018 -- it is loaded when named


def run(module: str, *arguments: str) -> None:
    """Nora's command in this process, because a second Python would load again what this holds."""
    time.monotonic = monotonic  # before any of hers takes the name
    sys.argv = [module, "--config", str(HERE / "config.toml"), *arguments]
    runpy.run_module(module, run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["migrate"]:
        HTTPServer(("127.0.0.1", 8080), DeployStep).serve_forever()
    if sys.argv[1] == DOOR:
        # AWS takes the snapshot when the pages are served, so her code is in it. Most copies only
        # ever send files. She is started within the first call of her API, because AWS freezes
        # this process between calls, and tells the web app's address only once there is one.
        load_door()
        serve_pages()
        Wake.called.wait()
    try:
        write_files()
    except Exception as exc:  # a line in the log, never a traceback with a value in it
        sys.exit(_said(exc))
    run(*sys.argv[1:])
