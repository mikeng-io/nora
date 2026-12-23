"""The server of the portal's files, run as its Compose service with a stand-in for the door."""

from __future__ import annotations

import http.client
import json
import os
import subprocess
import threading
import uuid
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from scripts.ci_images import image_for_ci

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "deploy/portal/compose.yaml"
PAGE = "<!doctype html><title>the portal's page</title>"
FILES = {
    "index.html": PAGE,
    "worker.js": "// the worker",
    "manifest.webmanifest": "{}",
    "assets/index-1a2b3c4d.js": "// a hashed file",
    "basemap/area.json": "{}",
}
WAIT = 20


class Door(ThreadingHTTPServer):
    """Tells its caller what arrived; `/v1/changes` and `/v1/upload` stop halfway until released."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("0.0.0.0", 0), _Answer)
        self.release = threading.Event()
        self.half = threading.Event()


class _Answer(BaseHTTPRequestHandler):
    server: Door

    def log_message(self, *_args: object) -> None:
        pass

    def _start(self, media_type: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Security-Policy", "sandbox")
        self.send_header("Cache-Control", "private, no-store")
        self.end_headers()

    def do_GET(self) -> None:
        if self.path.startswith("/v1/breaks"):
            return  # hangs up without an answer
        if self.path == "/v1/changes":
            self._start("text/event-stream")
            self.wfile.write(b"data: first\n\n")
            self.server.release.wait(WAIT)
            self.wfile.write(b"data: second\n\n")
            return
        self._start("application/json")
        self.wfile.write(json.dumps(
            {"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}},
        ).encode())

    def do_POST(self) -> None:
        first = self.rfile.read(4)
        self.server.half.set()
        rest = self.rfile.read(int(self.headers["Content-Length"]) - 4)
        self._start("application/json")
        self.wfile.write(json.dumps({"body": (first + rest).decode()}).encode())


@dataclass
class Answer:
    status: int
    headers: http.client.HTTPMessage
    body: str


@dataclass
class Portal:
    port: int
    door: Door
    container: str

    def connect(self) -> http.client.HTTPConnection:
        return http.client.HTTPConnection("127.0.0.1", self.port, timeout=WAIT)

    def get(self, path: str, **headers: str) -> Answer:
        connection = self.connect()
        connection.request("GET", path, headers={k.replace("_", "-"): v
                                                 for k, v in headers.items()})
        response = connection.getresponse()
        answer = Answer(response.status, response.headers, response.read().decode())
        connection.close()
        return answer

    def logs(self) -> str:
        done = subprocess.run(["docker", "logs", self.container], capture_output=True,  # noqa: S603
                              text=True, check=True)
        return done.stdout + done.stderr


@pytest.fixture(scope="module")
def portal(tmp_path_factory):
    folder = tmp_path_factory.mktemp("portal")
    files = folder / "dist"
    for name, text in FILES.items():
        (files / name).parent.mkdir(parents=True, exist_ok=True)
        (files / name).write_text(text)
    for made in (folder, files, *files.rglob("*")):
        made.chmod(0o755 if made.is_dir() else 0o644)  # the container's user is nobody here
    door = Door()
    threading.Thread(target=door.serve_forever, daemon=True).start()
    name = f"nora-portal-test-{uuid.uuid4().hex[:10]}"
    service = yaml.safe_load(COMPOSE.read_text())["services"]["portal"]
    override = folder / "override.yaml"
    override.write_text(
        f"services:\n  portal:\n    image: {image_for_ci(service['image'])}\n"
        f"    container_name: {name}\n    ports: !override ['127.0.0.1::8080']\n"
        "    extra_hosts: ['host.docker.internal:host-gateway']\n")
    compose = ["docker", "compose", "-p", name, "-f", str(COMPOSE), "-f", str(override)]
    env = {**os.environ, "PORTAL_FILES": str(files),
           "NORA_PUBLIC_DOOR": f"host.docker.internal:{door.server_port}"}

    def run(*args: str) -> str:
        done = subprocess.run([*compose, *args], env=env, capture_output=True, text=True)  # noqa: S603
        assert done.returncode == 0, done.stderr
        return done.stdout

    try:
        run("up", "-d", "--wait", "portal")
        port = int(run("port", "portal", "8080").rsplit(":", 1)[1])
        yield Portal(port, door, name)
    finally:
        run("down", "-v")
        door.shutdown()
        door.server_close()


def test_the_portal_is_off_and_apart_from_the_rest_of_nora():
    root = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    alone = yaml.safe_load(COMPOSE.read_text())
    service = alone["services"]["portal"]
    assert "portal" not in root["services"] and alone["name"] == "nora-portal"
    assert service["networks"] == ["portal"] and not alone["networks"]["portal"]
    assert all(port.startswith("127.0.0.1:") for port in service["ports"])


@pytest.mark.parametrize("path", ["/", "/threads/no-such-thread", "/worker.js",
                                  "/assets/index-1a2b3c4d.js", "/assets/gone-00000000.js"])
def test_everything_the_portal_sends_carries_the_security_headers(portal, path):
    headers = portal.get(path).headers
    policy = dict(rule.split(" ", 1) for rule in headers["Content-Security-Policy"].split("; "))
    assert {name: policy[name] for name in (
        "default-src", "script-src", "object-src", "base-uri", "frame-ancestors")} == {
        "default-src": "'self'", "script-src": "'self'", "object-src": "'none'",
        "base-uri": "'self'", "frame-ancestors": "'none'"}
    assert policy["worker-src"] == "'self' blob:"  # the map's workers
    assert headers["X-Frame-Options"] == "DENY"
    assert headers["Strict-Transport-Security"] == "max-age=31536000"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Referrer-Policy"] == "same-origin"
    allowed = headers["Permissions-Policy"].split(", ")
    assert "microphone=(self)" in allowed
    assert all(rule.endswith("=()") for rule in allowed if rule != "microphone=(self)")


@pytest.mark.parametrize(("path", "kept"), [
    ("/", "no-store"),
    ("/index.html", "no-store"),
    ("/worker.js", "no-store"),
    ("/manifest.webmanifest", "no-store"),
    ("/assets/index-1a2b3c4d.js", "public, max-age=31536000, immutable"),
    ("/basemap/area.json", "public, max-age=86400"),
])
def test_only_a_file_that_never_changes_under_its_name_is_kept_for_long(portal, path, kept):
    answer = portal.get(path)
    assert (answer.status, answer.headers.get_all("Cache-Control")) == (200, [kept])
    assert answer.body == FILES[path.strip("/") or "index.html"]


def test_an_unknown_address_is_a_page_of_the_app(portal):
    answer = portal.get("/people/somebody?tab=1")
    assert (answer.status, answer.body) == (200, PAGE)
    assert answer.headers["Content-Type"].startswith("text/html")


@pytest.mark.parametrize("path", ["/assets/gone-00000000.js", "/basemap/gone.png"])
def test_a_missing_file_of_the_app_is_missing_and_never_kept(portal, path):
    answer = portal.get(path)
    assert (answer.status, answer.headers["Cache-Control"]) == (404, "no-store")
    assert PAGE not in answer.body


@pytest.mark.parametrize("path", ["/v1", "/v1/", "/v1/no/such?cursor=a%2Fb", "//v1/graph/threads",
                                  "/.well-known/oauth-protected-resource"])
def test_an_address_of_the_api_reaches_the_door_and_never_the_page(portal, path):
    answer = portal.get(path)
    assert json.loads(answer.body)["path"].endswith(path.lstrip("/"))
    assert answer.headers["Content-Security-Policy"] == "sandbox"  # the door's own, and only it
    assert answer.headers.get_all("Cache-Control") == ["private, no-store"]


def test_the_door_is_given_the_caller_as_the_request_named_them(portal):
    sent = {"Cookie": "ory_kratos_session=made-up; theme=dark", "Origin": "https://portal.example",
            "Host": "portal.example", "Sec_Fetch_Site": "same-origin",
            "Cf_Connecting_Ip": "203.0.113.7", "X_Forwarded_For": "203.0.113.7"}
    got = json.loads(portal.get("/v1/system/health", **sent).body)["headers"]
    for name in ("cookie", "origin", "host", "sec-fetch-site", "cf-connecting-ip"):
        assert got[name] == next(v for k, v in sent.items() if k.lower().replace("_", "-") == name)
    assert got["x-forwarded-for"].split(", ")[0] == "203.0.113.7"


def test_a_live_change_arrives_while_the_stream_stays_open(portal):
    portal.door.release.clear()
    connection = portal.connect()
    connection.request("GET", "/v1/changes")
    response = connection.getresponse()
    assert response.readline() == b"data: first\n"
    assert not portal.door.release.is_set()
    portal.door.release.set()
    assert response.read() == b"\ndata: second\n\n"
    connection.close()


def test_an_upload_reaches_the_door_while_it_is_being_sent(portal):
    portal.door.half.clear()
    connection = portal.connect()
    connection.putrequest("POST", "/v1/upload")
    connection.putheader("Content-Length", "8")
    connection.endheaders()
    connection.send(b"half")
    assert portal.door.half.wait(WAIT), "the first half waited for the second"
    connection.send(b"more")
    assert json.loads(connection.getresponse().read()) == {"body": "halfmore"}
    connection.close()


def test_a_fault_is_logged_without_the_address_that_was_asked_for(portal):
    assert portal.get("/people/made-up-person").status == 200
    answer = portal.get("/v1/breaks/made-up-person?for=made-up-name",
                        X_Forwarded_For="203.0.113.7", Cookie="secret=made-up-cookie")
    assert answer.status == 502 and PAGE not in answer.body
    logs = portal.logs()
    assert '"status":502' in logs  # the fault itself is there
    assert not [word for word in ("made-up", "203.0.113.7", "breaks") if word in logs]
