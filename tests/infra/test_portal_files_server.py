"""The server of the portal's files, run as the release's services with a stand-in for the door."""

from __future__ import annotations

import http.client
import json
import re
import socket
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
from scripts.komodo_deploy import Issuer

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "deploy/portal/Caddyfile"
ISSUER_ROUTES = tuple(
    ROOT / "deploy/portal" / name for name in ("issuer.caddy", "issuer-host.caddy"))
RECIPE = ROOT / "deploy/portal/Dockerfile"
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
    "basemap/1a2b3c/city.bin": "a hashed map",
}
WAIT = 20


class Door(ThreadingHTTPServer):
    """Tells its caller what arrived; `/v1/changes` and `/v1/upload` stop halfway until released."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("0.0.0.0", 0), _Answer)
        self.release = threading.Event()
        self.half = threading.Event()
        self.refuses: set[str] = set()  # paths answered 401, or 503 for the readiness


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
        if self.path in self.server.refuses:
            self.send_response(503 if self.path == "/health/ready" else 401)
            self.end_headers()
            return
        if self.path == "/v1/voice/calls":
            assert self.headers["Upgrade"] == "websocket"
            self.wfile.write(b"HTTP/1.1 101 Switching Protocols\r\n"
                             b"Upgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
            while said := self.rfile.read1():
                self.wfile.write(said)
            return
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
        self.wfile.write(json.dumps({
            "body": (first + rest).decode(), "path": self.path,
            "headers": {k.lower(): v for k, v in self.headers.items()}}).encode())

    def do_PUT(self) -> None:
        self.do_GET()

    def do_DELETE(self) -> None:
        self.do_GET()


def released(section: str = "x-nora-portal") -> dict:
    """What a release adds for the web app, as docker-compose.yml describes it."""
    return yaml.safe_load((ROOT / "docker-compose.yml").read_text())[section]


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

    def get(self, path: str, method: str = "GET", **headers: str) -> Answer:
        connection = self.connect()
        connection.request(method, path, headers={k.replace("_", "-"): v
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
def serving(folder: Path, issuer: int | None = None,
            settings: Issuer | None = None) -> Iterator[Portal]:
    """The file server beside a stand-in for the door and, with the port of one on this host,
    beside an issuer too, as a release adds the way there for those `settings`."""
    files = folder / "dist"
    for name, text in FILES.items():
        (files / name).parent.mkdir(parents=True, exist_ok=True)
        (files / name).write_text(text)
    for made in (folder, files, *files.rglob("*")):
        made.chmod(0o755 if made.is_dir() else 0o644)  # the container's user is nobody here
    door = Door()
    threading.Thread(target=door.serve_forever, daemon=True).start()
    name = f"nora-portal-test-{uuid.uuid4().hex[:10]}"
    stack = released()
    way = {} if issuer is None else released("x-nora-portal-issuer")["services"]
    del stack["services"]["public-door"]
    server, relay = stack["services"]["portal"], stack["services"]["portal-relay"]
    # The Caddy the image is made from, with other files in it.
    del server["build"]
    caddy = image_for_ci(re.findall(r"^FROM (\S+)$", RECIPE.read_text(), re.M)[-1])
    server.update(image=caddy, container_name=name, environment=[
        f"NORA_PUBLIC_DOOR=host.docker.internal:{door.server_port}",
        *(settings.routes() if settings else [])],
        volumes=[f"{CONFIG}:/etc/caddy/Caddyfile:ro", f"{files}:/srv:ro",
                 *(f"{file}:/etc/caddy/{file.name}:ro" for file in ISSUER_ROUTES)])
    # Only here is the server on `portal-front` too: its door runs on this host, not beside it.
    server.update(networks=["portal", "portal-front"],
                  extra_hosts=["host.docker.internal:host-gateway"])
    relay.update(image=image_for_ci(relay["image"]), container_name=f"{name}-relay",
                 ports=["127.0.0.1::8080"])
    if issuer is not None:  # its stand-in runs on this host too, and not on the release's network
        stack["services"]["portal-issuer"] = way["portal-issuer"]
        stack["services"]["portal-issuer"].update(
            image=relay["image"], container_name=f"{name}-issuer",
            networks=["portal", "portal-front"], extra_hosts=["hydra:host-gateway"],
            command=["TCP-LISTEN:4444,fork,reuseaddr", f"TCP:hydra:{issuer}"])
    path = folder / "compose.json"
    path.write_text(json.dumps(stack))
    compose = ["docker", "compose", "-p", name, "-f", str(path)]

    def run(*args: str) -> str:
        done = subprocess.run([*compose, *args], capture_output=True, text=True)  # noqa: S603
        assert done.returncode == 0, done.stderr
        return done.stdout

    try:
        run("up", "-d", "--wait")
        port = int(run("port", "portal-relay", "8080").rsplit(":", 1)[1])
        yield Portal(port, door, name, caddy)
    finally:
        run("down", "-v")
        door.shutdown()
        door.server_close()


def test_the_relay_lets_in_fewer_callers_than_either_container_has_room_for():
    services = released()["services"]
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
        "run", "--rm", "--network", f"{portal.container}_portal",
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
    own = {"microphone=(self)", "camera=(self)"}  # a voice note and a live call
    assert own <= set(allowed)
    assert all(rule.endswith("=()") for rule in allowed if rule not in own)


@pytest.mark.parametrize(("path", "kept"), [
    ("/", "no-store"),
    ("/index.html", "no-store"),
    ("/worker.js", "no-store"),
    ("/manifest.webmanifest", "no-store"),
    ("/assets/index-1a2b3c4d.js", "public, max-age=31536000, immutable"),
    ("/basemap/1a2b3c/city.bin", "public, max-age=31536000, immutable"),
    ("/basemap/area.json", "no-store"),
])
def test_only_a_file_that_never_changes_under_its_name_is_kept_for_long(portal, path, kept):
    answer = portal.get(path)
    assert (answer.status, answer.headers.get_all("Cache-Control")) == (200, [kept])
    assert answer.body == FILES[path.strip("/") or "index.html"]


def test_a_piece_of_the_map_can_be_asked_for_alone(portal):
    answer = portal.get("/basemap/1a2b3c/city.bin", Range="bytes=2-7")
    assert (answer.status, answer.body) == (206, "hashed")
    assert answer.headers["Content-Range"] == "bytes 2-7/12"


@pytest.mark.parametrize("path", ["/assets/index-1a2b3c4d.js", "/basemap/1a2b3c/city.bin"])
@pytest.mark.parametrize(("status", "asked"), [
    (412, {"If_Match": '"another"'}),
    (412, {"If_Unmodified_Since": "Mon, 01 Jan 2001 00:00:00 GMT"}),
    (416, {"Range": "bytes=999999-"}),
    (416, {"Range": "lines=1"}),
    (405, {"method": "POST"}),
])
def test_a_refusal_of_a_kept_file_is_never_kept(portal, path, status, asked):
    """Whoever keeps files between the browser and this server would give it to everybody."""
    answer = portal.get(path, **asked)
    assert (answer.status, answer.headers.get_all("Cache-Control")) == (status, ["no-store"])


@pytest.mark.parametrize(("status", "asked"), [
    (206, {"Range": "bytes=0-3"}), (304, {"If_None_Match": "*"}), (200, {"method": "HEAD"})])
def test_a_piece_of_a_kept_file_and_word_that_it_is_the_same_are_kept_too(portal, status, asked):
    answer = portal.get("/basemap/1a2b3c/city.bin", **asked)
    assert (answer.status, answer.headers.get_all("Cache-Control")) == (
        status, ["public, max-age=31536000, immutable"])


# Without an issuer its addresses are like any other: the last is one, where none is added.
@pytest.mark.parametrize("path", ["/people/somebody?tab=1", "/oauth2/auth?client_id=x"])
def test_an_unknown_address_is_a_page_of_the_app(portal, path):
    answer = portal.get(path)
    assert (answer.status, answer.body) == (200, PAGE)
    assert answer.headers["Content-Type"].startswith("text/html")


@pytest.mark.parametrize("path", ["/assets/gone-00000000.js", "/basemap/1a2b3c/gone.png"])
def test_a_missing_file_of_the_app_is_missing_and_never_kept(portal, path):
    answer = portal.get(path)
    assert (answer.status, answer.headers["Cache-Control"]) == (404, "no-store")
    assert PAGE not in answer.body


@pytest.mark.parametrize("path", ["/v1", "/v1/", "/v1/no/such?cursor=a%2Fb", "//v1/graph/threads",
                                  "/.well-known/oauth-protected-resource",
                                  # The issuer's own, where there is none.
                                  "/.well-known/oauth-authorization-server"])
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


def test_the_line_of_a_call_is_open_both_ways(portal):
    with socket.create_connection(("127.0.0.1", portal.port), timeout=WAIT) as line:
        line.sendall(b"GET /v1/voice/calls HTTP/1.1\r\nHost: portal.example\r\n"
                     b"Upgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
        answer = line.makefile("rb")
        assert b" 101 " in answer.readline()
        while answer.readline().strip():
            pass
        for said in (b"some sound", b"and more of it"):
            line.sendall(said)
            assert answer.read(len(said)) == said


def test_an_upload_reaches_the_door_while_it_is_being_sent(portal):
    portal.door.half.clear()
    connection = portal.connect()
    connection.putrequest("POST", "/v1/upload")
    connection.putheader("Content-Length", "8")
    connection.endheaders()
    connection.send(b"half")
    assert portal.door.half.wait(WAIT), "the first half waited for the second"
    connection.send(b"more")
    assert json.loads(connection.getresponse().read())["body"] == "halfmore"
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
