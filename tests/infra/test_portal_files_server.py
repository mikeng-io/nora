"""The server of the portal's files, run as its Compose service with a stand-in for the door."""

from __future__ import annotations

import http.client
import json
import os
import subprocess
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from scripts.ci_images import image_for_ci

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "deploy/portal/compose.yaml"
ISSUER_COMPOSE = ROOT / "deploy/portal/issuer.compose.yaml"
CONFIG = ROOT / "deploy/portal/Caddyfile"
POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; media-src 'self' data: blob:; font-src 'self' data:; "
    "worker-src 'self'; frame-src 'none'; object-src 'none'; base-uri 'self'; "
    "form-action 'self'; frame-ancestors 'none'")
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
    image: str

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

    def docker(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["docker", *args], capture_output=True, text=True)  # noqa: S603

    def inside(self, command: str) -> subprocess.CompletedProcess[str]:
        """Runs a shell line in the file server's own container, as its own user."""
        return self.docker("exec", self.container, "sh", "-c", command)


@pytest.fixture(scope="module")
def portal(tmp_path_factory):
    with serving(tmp_path_factory.mktemp("portal")) as server:
        yield server


@contextmanager
def serving(folder: Path, issuer: int | None = None) -> Iterator[Portal]:
    """The file server beside a stand-in for the door and, with the port of one on this host,
    beside an issuer too, as the file for it adds the way there."""
    files = folder / "dist"
    for name, text in FILES.items():
        (files / name).parent.mkdir(parents=True, exist_ok=True)
        (files / name).write_text(text)
    for made in (folder, files, *files.rglob("*")):
        made.chmod(0o755 if made.is_dir() else 0o644)  # the container's user is nobody here
    door = Door()
    threading.Thread(target=door.serve_forever, daemon=True).start()
    name = f"nora-portal-test-{uuid.uuid4().hex[:10]}"
    images = {service: image_for_ci(given["image"]) for service, given
              in yaml.safe_load(COMPOSE.read_text())["services"].items()}
    added = () if issuer is None else ("-f", str(ISSUER_COMPOSE))
    override = folder / "override.yaml"
    override.write_text(
        # Only here is the server on `outside` too: its door runs on this host, not beside it.
        f"services:\n  portal:\n    image: {images['portal']}\n    container_name: {name}\n"
        "    networks: [outside]\n    extra_hosts: ['host.docker.internal:host-gateway']\n"
        f"  portal-relay:\n    image: {images['portal-relay']}\n"
        f"    container_name: {name}-relay\n    ports: !override ['127.0.0.1::8080']\n"
        + ("" if issuer is None else
           # The issuer's network is the release's; here its stand-in runs on this host too.
           f"  portal-issuer:\n    image: {images['portal-relay']}\n"
           f"    container_name: {name}-issuer\n    networks: !override [inside, outside]\n"
           "    extra_hosts: ['hydra:host-gateway']\n    command: !override\n"
           f"      - TCP-LISTEN:4444,fork,reuseaddr\n      - TCP:hydra:{issuer}\n"
           "networks:\n  issuer: !reset null\n"))
    compose = ["docker", "compose", "-p", name, "-f", str(COMPOSE), *added, "-f", str(override)]
    env = {**os.environ, "PORTAL_FILES": str(files),
           "NORA_PUBLIC_DOOR": f"host.docker.internal:{door.server_port}"}

    def run(*args: str) -> str:
        done = subprocess.run([*compose, *args], env=env, capture_output=True, text=True)  # noqa: S603
        assert done.returncode == 0, done.stderr
        return done.stdout

    try:
        run("up", "-d", "--wait")
        port = int(run("port", "portal-relay", "8080").rsplit(":", 1)[1])
        yield Portal(port, door, name, images["portal"])
    finally:
        run("down", "-v")
        door.shutdown()
        door.server_close()


def test_the_portal_is_off_and_apart_from_the_rest_of_nora():
    root = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    alone = yaml.safe_load(COMPOSE.read_text())
    server, relay = alone["services"]["portal"], alone["services"]["portal-relay"]
    assert "portal" not in root["services"] and alone["name"] == "nora-portal"
    assert server["networks"] == ["inside"] and "ports" not in server
    assert all(port.startswith("127.0.0.1:") for port in relay["ports"])
    assert alone["networks"]["inside"] == {"internal": True, "driver_opts": {
        "com.docker.network.bridge.gateway_mode_ipv4": "isolated"}}
    assert (COMPOSE.parent / server["volumes"][0].split(":")[0]).samefile(CONFIG)


def test_the_relay_lets_in_fewer_callers_than_either_container_has_room_for():
    services = yaml.safe_load(COMPOSE.read_text())["services"]
    listen, onward = services["portal-relay"]["command"]
    given = dict(option.partition("=")[::2] for option in listen.split(",")[1:])
    callers = int(given["max-children"])
    assert {"rcvbuf=65536", "sndbuf=65536"} <= set(listen.split(",")) & set(onward.split(","))
    for name, room in (("portal", 1.0), ("portal-relay", 0.7)):  # MB for each caller
        assert callers + 50 < services[name]["pids_limit"], name
        assert callers * room < int(services[name]["mem_limit"].removesuffix("m")), name


def test_the_file_servers_network_leads_to_the_host_by_no_address(portal):
    door = f"http://host.docker.internal:{portal.door.server_port}/v1/system/health"
    reach = f"wget -T 3 -qO- {door}"
    assert portal.inside(reach).returncode == 0  # the test's own second network does lead there
    alone = portal.docker(
        "run", "--rm", "--network", f"{portal.container}_inside",
        "--add-host", "host.docker.internal:host-gateway", portal.image, "sh", "-c",
        f"wget -T 3 -qO- http://portal:8080/ && ! {reach}")
    assert (alone.returncode, alone.stdout) == (0, PAGE), alone.stderr


def test_the_server_can_change_nothing_and_cannot_be_told_to(portal):
    assert portal.inside("id -u").stdout.strip() == "65532"
    for folder in ("/srv", "/etc/caddy", "/"):
        assert "Read-only file system" in portal.inside(f"touch {folder}/new").stderr
    assert "refused" in portal.inside("wget -T 3 -qO- http://127.0.0.1:2019/config/").stderr


@pytest.mark.parametrize("path", ["/", "/threads/no-such-thread", "/worker.js",
                                  "/assets/index-1a2b3c4d.js", "/assets/gone-00000000.js",
                                  "/v1/breaks"])
def test_everything_the_portal_sends_carries_the_security_headers(portal, path):
    headers = portal.get(path).headers
    assert headers["Content-Security-Policy"] == POLICY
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


# Without an issuer its addresses are like any other: the last is one, where none is added.
@pytest.mark.parametrize("path", ["/people/somebody?tab=1", "/oauth2/auth?client_id=x"])
def test_an_unknown_address_is_a_page_of_the_app(portal, path):
    answer = portal.get(path)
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


def test_the_door_is_given_what_the_browser_says_and_no_address_a_caller_made_up(portal):
    sent = {"Cookie": "ory_kratos_session=made-up; theme=dark", "Origin": "https://portal.example",
            "Host": "portal.example", "Sec_Fetch_Site": "same-origin"}
    forged = dict.fromkeys(("X_Forwarded_For", "X_Forwarded_Host", "X_Forwarded_Proto",
                            "X_Forwarded_Port", "Forwarded", "X_Real_Ip", "True_Client_Ip",
                            "Cf_Connecting_Ip"), "203.0.113.7")
    got = json.loads(portal.get("/v1/system/health", **sent, **forged).body)["headers"]
    assert {name.replace("-", "_"): got[name.lower()] for name in
            ("Cookie", "Origin", "Host", "Sec-Fetch-Site")} == sent
    assert "203.0.113.7" not in json.dumps(got)
    assert (got["x-forwarded-host"], got["x-forwarded-proto"]) == ("portal.example", "http")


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
    assert portal.get("/assets/made-up-file.js").status == 404
    answer = portal.get("/v1/breaks/made-up-person?for=made-up-name",
                        X_Forwarded_For="203.0.113.7", Cookie="secret=made-up-cookie")
    assert answer.status == 502 and PAGE not in answer.body
    told = portal.docker("logs", portal.container)
    logs = told.stdout + told.stderr
    assert '"status":502' in logs and '"status":404' not in logs  # the fault itself is there
    assert not [word for word in ("made-up", "203.0.113.7", "breaks") if word in logs]
