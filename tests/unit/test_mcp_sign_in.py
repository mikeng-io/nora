"""`nora mcp login` and the token it leaves for `nora mcp`: whom it sends what, what it takes for
the person's answer, how the grant is renewed, and that no other credential ever stands in for it.
What needs a working issuer is proved against the real Hydra."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import socket
import ssl
import stat
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit

import pytest

from nora.__main__ import build_parser
from nora.clients import CallError, Engine, get_command, mcp_command, run_mcp
from nora.clients.issuer import may_be_asked
from nora.clients.login import COMMAND_LINE_SIGN_INS
from nora.clients.mcp_login import (
    MCP_SIGN_INS,
    SavedGrant,
    challenge_of,
    run_mcp_login,
)
from tests.integration.tls import server_and_trust
from tests.unit.test_mcp_server import MARKS, _document, _request

OPERATOR = "synthetic-operator-token-001"
LIST = _request("tools/call", {"name": "list_widgets"})


class Issuer:
    """A Nora that is her own issuer: it checks the proof key, takes a code once, and ends a
    sign-in whose rotated refresh token comes back, as the real one does."""

    def __init__(self) -> None:
        self.url = ""
        self.asked: list[str] = []
        self.clients: dict[str, dict[str, Any]] = {}
        self.codes: dict[str, dict[str, str]] = {}
        self.live: set[str] = set()
        self.refresh = ""
        self.issued = 0
        self.lifetime: Any = 3600
        self.document = _document()
        self.answers: dict[str, Any] = {}
        self.metadata: dict[str, Any] = {}
        self.registration: dict[str, Any] = {}
        self.renewal_status = 200
        self.bearers: list[str] = []
        self.refuses_everybody = False
        self.changing = threading.Lock()

    def tokens(self) -> dict[str, Any]:
        self.issued += 1
        self.live, self.refresh = {f"access-{self.issued}"}, f"refresh-{self.issued}"
        return {"access_token": f"access-{self.issued}", "refresh_token": self.refresh,
                "expires_in": self.lifetime}

    def answer(self, method: str, path: str, body: bytes, bearer: str) -> tuple[int, Any]:
        with self.changing:
            self.asked.append(f"{method} {path}")
            if path == "/.well-known/oauth-protected-resource":
                return 200, {"resource": self.url, "authorization_servers": [self.url]}
            if path == "/.well-known/oauth-authorization-server":
                return 200, {
                    "issuer": self.url, "registration_endpoint": f"{self.url}/register",
                    "authorization_endpoint": f"{self.url}/auth", "token_endpoint":
                    f"{self.url}/token", "code_challenge_methods_supported": ["plain", "S256"],
                    **self.metadata}
            if path == "/register":
                self.clients["c"] = json.loads(body)
                return 201, {"client_id": "c", "registration_access_token": "removal-key",
                             "registration_client_uri": f"{self.url}/register/c",
                             **self.registration}
            if path == "/register/c":
                known = self.clients.pop("c", None) is not None and bearer == "removal-key"
                self.live, self.refresh = set(), ""
                return (204 if known else 401), {}
            if path == "/token":
                return self.token(dict(parse_qsl(body.decode())))
            self.bearers.append(bearer)
            if bearer not in self.live or self.refuses_everybody:
                return 401, {"error": "unauthorized"}
            return 200, self.document if path == "/v1/contract" else self.answers.get(
                path, {"outcome": "ok"})

    def token(self, form: dict[str, str]) -> tuple[int, Any]:
        if form["grant_type"] == "authorization_code":
            begun = self.codes.pop(form["code"], {})
            proof = base64.urlsafe_b64encode(hashlib.sha256(
                form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
            if (begun.get("code_challenge"), begun.get("redirect_uri")) != (
                    proof, form["redirect_uri"]):
                return 400, {"error": "invalid_grant"}
            return 200, self.tokens()
        if self.renewal_status != 200:
            return self.renewal_status, {"error": "away"}
        if not self.refresh or form["refresh_token"] != self.refresh:
            self.live, self.refresh = set(), ""
            return 400, {"error": "invalid_grant"}
        return 200, self.tokens()

    def approve(self, url: str) -> dict[str, str]:
        """The person approves in the browser: the code the issuer sends back, with its state."""
        asked = dict(parse_qsl(urlsplit(url).query))
        client = self.clients[asked["client_id"]]
        assert asked["redirect_uri"] in client["redirect_uris"]
        assert set(asked["scope"].split()) <= set(client["scope"].split())
        self.codes["code-1"] = asked
        return {"code": "code-1", "state": asked["state"]}


@pytest.fixture
def issuer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Issuer]:
    monkeypatch.setenv("NORA_SIGN_IN_DIR", str(tmp_path / "sign-ins"))
    monkeypatch.setenv("NORA_MCP_SIGN_IN_DIR", str(tmp_path / "mcp-sign-ins"))
    with _served(Issuer()) as served:
        yield served


@contextmanager
def _served(issuer: Issuer, host: str = "127.0.0.1", tls: ssl.SSLContext | None = None) -> (
        Iterator[Issuer]):
    class Handler(BaseHTTPRequestHandler):
        def _answer(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            status, said = issuer.answer(
                self.command, self.path, body,
                (self.headers.get("Authorization") or "").removeprefix("Bearer "))
            self.send_response(status)
            self.end_headers()
            if status != 204:
                self.wfile.write(json.dumps(said).encode())

        do_GET = do_POST = do_DELETE = _answer  # noqa: N815 — the names http.server calls

        def log_message(self, *_: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    if tls is not None:
        server.socket = tls.wrap_socket(server.socket, server_side=True)
    issuer.url = f"{'https' if tls else 'http'}://{host}:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, args=(0.01,))
    thread.start()
    try:
        yield issuer
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def _come_back(url: str, said: Any, *, path: str = "/callback") -> int:
    """The browser is sent back to where `url` says, with `said`; the status it is answered."""
    [back] = parse_qs(urlsplit(url).query)["redirect_uri"]
    assert urlsplit(back).hostname == "127.0.0.1" and urlsplit(back).path == "/callback"
    try:
        with urllib.request.urlopen(  # noqa: S310 — the test's own loopback address
                back.removesuffix("/callback") + f"{path}?{urlencode(said)}") as reply:
            return int(reply.status)
    except urllib.error.HTTPError as exc:
        return exc.code


def _login(
    issuer: Issuer, browser: Callable[[str], Any] | None = None, *, wait: float = 60, **asked: Any,
) -> tuple[int, str]:
    err = io.StringIO()
    code = run_mcp_login(
        server=issuer.url, stderr=err, wait_seconds=wait,
        open_browser=browser or (lambda url: _come_back(url, issuer.approve(url))), **asked)
    said = err.getvalue()
    assert not any(word in said for word in ("access-", "refresh-", "removal-key", "code-1"))
    return code, said


def _serve(issuer: Issuer, *lines: bytes, environ: dict[str, str] | None = None,
           **named: Any) -> tuple[int, list[dict[str, Any]], str]:
    out, err = io.BytesIO(), io.StringIO()
    code = run_mcp(**({"url": issuer.url} | named), environ=environ or {},
                   stdin=io.BytesIO(b"".join(lines or (LIST,))), stdout=out, stderr=err)
    said = out.getvalue().decode() + err.getvalue()
    assert not any(word in said for word in ("access-", "refresh-", "removal-key", OPERATOR))
    return code, [json.loads(line) for line in out.getvalue().splitlines()], err.getvalue()


def _outcome(answers: list[dict[str, Any]]) -> tuple[bool, str]:
    [answer] = answers
    return answer["result"]["isError"], answer["result"]["structuredContent"]["outcome"]


def _kept(issuer: Issuer) -> dict[str, Any]:
    record: dict[str, Any] = json.loads(MCP_SIGN_INS.file_for(issuer.url).read_text())
    return record


def _change(issuer: Issuer, **fields: Any) -> None:
    MCP_SIGN_INS.save(issuer.url, {**_kept(issuer), **fields})


def test_the_challenge_is_the_one_the_standard_makes_of_its_own_verifier() -> None:
    # RFC 7636, appendix B.
    assert challenge_of("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk") == (
        "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM")


@pytest.mark.parametrize(("kinds", "scope"), [
    ((), "offline_access"), (("files.rename", "files.rename"), "offline_access files.rename")])
def test_a_login_asks_as_a_public_pkce_client_and_keeps_the_grant_for_this_user_alone(
    issuer: Issuer, kinds: tuple[str, ...], scope: str,
) -> None:
    seen: list[dict[str, str]] = []

    def browser(url: str) -> None:
        seen.append(dict(parse_qsl(urlsplit(url).query)))
        client = dict(issuer.clients["c"])
        assert _come_back(url, issuer.approve(url)) == 200
        assert client == {
            "client_name": "nora mcp", "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "token_endpoint_auth_method": "none", "scope": scope,
            "redirect_uris": [seen[0]["redirect_uri"]], "audience": [issuer.url]}

    code, said = _login(issuer, browser, kinds=kinds)
    assert code == 0, said
    [asked] = seen
    assert {name: asked[name] for name in (
        "response_type", "scope", "code_challenge_method", "resource", "audience")} == {
        "response_type": "code", "scope": scope, "code_challenge_method": "S256",
        "resource": issuer.url, "audience": issuer.url}
    assert len(asked["state"]) >= 43 and len(asked["code_challenge"]) == 43
    path = MCP_SIGN_INS.file_for(issuer.url)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    kept = _kept(issuer)
    assert (kept["access_token"], kept["refresh_token"], kept["client_id"]) == (
        "access-1", "refresh-1", "c")
    assert MCP_SIGN_INS.by_name() == {issuer.url.removeprefix("http://"): issuer.url}
    assert COMMAND_LINE_SIGN_INS.by_name() == {}


def test_two_logins_share_neither_state_nor_proof_key(issuer: Issuer) -> None:
    seen: list[dict[str, str]] = []

    def browser(url: str) -> None:
        seen.append(dict(parse_qsl(urlsplit(url).query)))
        _come_back(url, issuer.approve(url))

    for _ in range(2):
        assert _login(issuer, browser)[0] == 0
        assert MCP_SIGN_INS.end(issuer.url, stderr=io.StringIO()) == 0
    assert seen[0]["state"] != seen[1]["state"]
    assert seen[0]["code_challenge"] != seen[1]["code_challenge"]


def test_the_person_is_told_which_kinds_were_not_granted(issuer: Issuer) -> None:
    code, said = _login(issuer, kinds=("files.rename", "files.archive"))
    assert code == 0 and "not granted: files.archive" in said


@pytest.mark.parametrize(("wrong", "path"), [
    ({"code": "code-1", "state": "another"}, "/callback"), ({"code": "code-1"}, "/callback"),
    ("twice", "/callback"), ("right", "/elsewhere"), ({"error": "access_denied"}, "/callback")])
def test_only_an_answer_with_this_logins_own_state_is_taken(
    issuer: Issuer, wrong: Any, path: str,
) -> None:
    def forge(url: str) -> None:
        right = issuer.approve(url)
        said = {"twice": [*right.items(), ("state", "another")], "right": right}.get(
            wrong, wrong) if isinstance(wrong, str) else wrong
        assert _come_back(url, said, path=path) == 400

    code, said = _login(issuer, forge, wait=0)
    assert code == 4 and "no answer came back" in said
    assert "POST /token" not in issuer.asked and issuer.clients == {}
    assert not MCP_SIGN_INS.file_for(issuer.url).exists()

    def forge_then_approve(url: str) -> None:  # the wait went on for the right one
        forge(url)
        assert _come_back(url, issuer.approve(url)) == 200

    assert _login(issuer, forge_then_approve)[0] == 0


@pytest.mark.parametrize(("error", "code", "word"), [
    ("access_denied", 5, "denied: the sign-in was refused in the browser"),
    ("server_error", 3, "server_error"), ("\x1b[2J", 3, "\\x1b[2J")])
def test_an_error_of_the_issuer_ends_the_login_and_its_registration(
    issuer: Issuer, error: str, code: int, word: str,
) -> None:
    def refuse(url: str) -> None:
        state = issuer.approve(url)["state"]
        assert _come_back(url, {"error": error, "code": "code-1", "state": state}) == 200

    ended, said = _login(issuer, refuse)
    assert ended == code and word in said and "\x1b" not in said
    assert "POST /token" not in issuer.asked and issuer.clients == {}
    assert not MCP_SIGN_INS.file_for(issuer.url).exists()


def _opening_more() -> dict[str, Any]:
    document = _document()
    document["paths"]["/v1/management/people"] = {"get": {
        "x-nora-kind": "list", "x-nora-name": "people", "x-nora-callers": ["person"]}}
    return document


def test_a_token_that_is_no_mcp_grant_is_not_kept_and_is_ended(issuer: Issuer) -> None:
    issuer.document = _opening_more()
    code, said = _login(issuer)
    assert code == 5 and "no MCP grant" in said
    assert not MCP_SIGN_INS.file_for(issuer.url).exists()
    assert issuer.clients == {} and issuer.live == set()


@pytest.mark.parametrize("metadata", [
    {"code_challenge_methods_supported": ["plain"]}, {"code_challenge_methods_supported": None},
    {"authorization_endpoint": "http://nora.example/auth"},
    {"token_endpoint": "http://nora.example/token"}, {"registration_endpoint": None},
    {"token_endpoint": "https://nora.example@evil.example/token"},
    {"issuer": "https://another.example"}])
def test_an_issuer_that_cannot_be_trusted_with_a_login_is_sent_nothing(
    issuer: Issuer, metadata: dict[str, Any],
) -> None:
    issuer.metadata = metadata
    assert _login(issuer)[0] == 3
    assert not any(asked.startswith("POST") for asked in issuer.asked)


@pytest.mark.parametrize(("origin", "url", "may"), [
    ("https://nora.example", "https://auth.example/token", True),
    ("https://nora.example", "http://auth.example/token", False),
    ("https://nora.example", "http://127.0.0.1:9/token", False),  # what runs on the person's device
    ("https://nora.example", "https://localhost/token", False),
    ("http://127.0.0.1:1", "http://127.0.0.1:9/token", True),
    ("http://127.0.0.1:1", "http://10.0.0.1/token", False),
    ("https://nora.example", "https://auth.example/to ken", False),
    ("https://nora.example", "https://auth.example/token#x", False),
    ("https://nora.example", "javascript:alert(1)", False),
    ("https://nora.example", "https://[/token", False),
    ("https://nora.example", "https://93.184.216.34/token", True),
    ("https://nora.example", "https://localhost.example/token", True),
    *(("https://nora.example", f"https://{alias}/token", False) for alias in (
        "localhost.", "LOCALHOST", "a.localhost", "127.0.0.2", "127.0.0.1.", "127.1", "2130706433",
        "0127.0.0.1", "000127.0.0.1", "127.0.0.0x1", "0x7f.1", "0.0.0.0",
        "[::]", "[::1]", "[::ffff:127.0.0.1]", "[::ffff:0.0.0.0]", "%6cocalhost",
        "\uff11\uff12\uff17.0.0.1", "\uff4cocalhost")),
    # Without TLS only the plain names of this device are taken.
    *(("http://127.0.0.1:1", f"http://{alias}/token", False) for alias in (
        "localhost.", "127.0.0.2", "127.1", "0.0.0.0"))])
def test_an_issuers_address_is_over_tls_and_leads_nobody_to_their_own_device(
    origin: str, url: str, may: bool,
) -> None:
    assert may_be_asked(origin)(url) is may


@pytest.mark.parametrize("named", [
    "http://127.0.0.1:{port}/register/c", "http://127.1:{port}/register/c",
    "http://plain.example:{port}/register/c"])
def test_a_way_to_end_the_login_that_may_not_be_asked_is_sent_nothing_at_all(
    issuer: Issuer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, named: str,
) -> None:
    serving, _ = server_and_trust(tmp_path, "nora.example")
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "server.pem"))
    look_up = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *more, **named: look_up(
        "127.0.0.1" if str(host).endswith(".example") else host, *more, **named))

    def refuse(url: str) -> None:
        state = remote.approve(url)["state"]
        _come_back(url, {"error": "access_denied", "state": state})

    with _served(Issuer(), "nora.example", serving) as remote:
        # An address of its own is asked, so what is counted below could have come.
        assert _login(remote, refuse)[0] == 5
        assert remote.asked[-1] == "DELETE /register/c" and remote.clients == {}
        remote.asked.clear()
        remote.registration = {
            "registration_client_uri": named.format(port=urlsplit(issuer.url).port)}
        code, said = _login(remote, refuse)
        assert code == 3 and "could not be ended" in said
        assert issuer.asked == [] and remote.asked[-1] == "POST /register"
        assert not MCP_SIGN_INS.file_for(remote.url).exists()


@pytest.mark.parametrize("asked", [
    {"server": "http://nora.example"}, {"server": "https://me:hidden@nora.example"},
    {"kinds": ("files.rename openid",)}, {"kinds": ("offline_access",)}, {"name": " "}])
def test_a_wrong_use_is_told_before_anything_is_asked(
    issuer: Issuer, asked: dict[str, Any],
) -> None:
    err = io.StringIO()
    assert run_mcp_login(**({"server": issuer.url} | asked), stderr=err, open_browser=None) == 2
    assert issuer.asked == [] and "hidden" not in err.getvalue()


def test_a_second_login_is_refused_and_a_name_leads_to_one_server(issuer: Issuer) -> None:
    assert _login(issuer, instance="home")[0] == 0
    assert "logout" in _login(issuer)[1]
    assert "home" in (MCP_SIGN_INS.taken("https://nora.example", "home") or "")
    code, said, _ = _serve(issuer, url=None, instance="home")
    assert code == 0 and _outcome(said) == (False, "ok")
    assert _serve(issuer, url=None, instance="work")[0] == 2


def _command_line_sign_in(issuer: Issuer) -> None:
    issuer.live = {"access-person"}
    COMMAND_LINE_SIGN_INS.save(issuer.url, {
        "server": issuer.url, "instance": "home", "access_token": "access-person",
        "refresh_token": "refresh-person", "client_id": "c", "expires_at": time.time() + 3600,
        "token_endpoint": f"{issuer.url}/token", "registration_access_token": "removal-key",
        "registration_client_uri": f"{issuer.url}/register/c"})


@pytest.mark.parametrize("one_folder", [False, True])
def test_the_command_lines_sign_in_is_never_used_for_an_outside_model(
    issuer: Issuer, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, one_folder: bool,
) -> None:
    _command_line_sign_in(issuer)
    if one_folder:
        monkeypatch.setenv("NORA_MCP_SIGN_IN_DIR", str(tmp_path / "sign-ins"))
    before = COMMAND_LINE_SIGN_INS.file_for(issuer.url).read_bytes()
    operator = {"NORA_OPERATOR_TOKEN": OPERATOR}
    issuer.live.add(OPERATOR)
    assert _serve(issuer, environ=operator)[0] == 4
    assert _serve(issuer, environ=operator, url=None, instance="home")[0] == 2
    assert _serve(issuer, environ=operator, token_env="NORA_OPERATOR_TOKEN")[0] == 2  # noqa: S106
    assert _serve(issuer, environ={**operator, "NORA_MCP_TOKEN": OPERATOR})[0] == 2
    with pytest.raises(CallError, match="nora mcp login"):
        SavedGrant(issuer.url)()
    assert MCP_SIGN_INS.end(issuer.url, stderr=io.StringIO()) == (2 if one_folder else 0)
    assert issuer.asked == []
    assert COMMAND_LINE_SIGN_INS.file_for(issuer.url).read_bytes() == before
    assert COMMAND_LINE_SIGN_INS.token(issuer.url)[0] == "access-person"


def test_a_person_sign_in_put_in_the_grants_place_is_refused_by_what_nora_opens_to_it(
    issuer: Issuer,
) -> None:
    assert _login(issuer)[0] == 0
    issuer.document = _opening_more()
    assert _outcome(_serve(issuer)[1]) == (True, "denied")
    assert "GET /v1/files/widgets" not in issuer.asked


def test_the_operator_credential_is_neither_a_fallback_nor_sent_from_the_file(
    issuer: Issuer,
) -> None:
    environ = {"NORA_OPERATOR_TOKEN": OPERATOR}
    issuer.live = {OPERATOR}
    assert _serve(issuer, environ=environ)[0] == 4
    assert _login(issuer)[0] == 0
    issuer.live = {OPERATOR}
    _change(issuer, access_token=OPERATOR)
    assert _outcome(_serve(issuer, environ=environ)[1]) == (True, "denied")
    assert OPERATOR not in issuer.bearers


def test_the_environments_grant_goes_before_the_kept_one_and_a_named_one_must_be_there(
    issuer: Issuer,
) -> None:
    assert _login(issuer)[0] == 0
    issuer.live |= {"given"}
    issuer.bearers.clear()
    assert _outcome(_serve(issuer, environ={"NORA_MCP_TOKEN": "given"})[1]) == (False, "ok")
    assert set(issuer.bearers) == {"given"}
    assert _serve(issuer, environ={}, token_env="CI_GRANT")[0] == 4  # noqa: S106 — a name


@pytest.mark.parametrize("change", [
    {"seconds_left": 0}, {"seconds_left": 20}, {"access_token": "refused-1"}])
def test_a_grant_that_runs_out_or_is_refused_is_renewed_once_and_its_rotated_token_kept(
    issuer: Issuer, change: dict[str, Any],
) -> None:
    assert _login(issuer)[0] == 0
    left = change.get("seconds_left", 3600)
    _change(issuer, **change, expires_at=time.time() + left)
    assert _outcome(_serve(issuer)[1]) == (False, "ok")
    kept = _kept(issuer)
    assert [kept[name] for name in ("access_token", "refresh_token", "registration_access_token")] \
        == ["access-2", "refresh-2", "removal-key"]
    assert issuer.asked.count("POST /token") == 2  # the login's, and one renewal
    assert stat.S_IMODE(MCP_SIGN_INS.file_for(issuer.url).stat().st_mode) == 0o600


def test_a_call_refused_in_the_midst_is_sent_once_more_with_a_renewed_token(
    issuer: Issuer,
) -> None:
    assert _login(issuer)[0] == 0
    engine = Engine(base_url=issuer.url, token=SavedGrant(issuer.url), caller="mcp")
    assert engine.read("widgets").outcome == "ok"
    issuer.live = set()  # ended before it ran out
    issuer.asked.clear()
    assert engine.read("widgets").outcome == "ok"
    assert issuer.asked == ["GET /v1/files/widgets", "POST /token", "GET /v1/contract",
                            "GET /v1/files/widgets"]
    issuer.live, issuer.refresh = set(), ""
    issuer.asked.clear()
    with pytest.raises(CallError, match="has ended"):
        engine.read("widgets")
    assert issuer.asked == ["GET /v1/files/widgets", "POST /token"]


def test_many_servers_at_once_renew_a_grant_one_time(issuer: Issuer) -> None:
    assert _login(issuer)[0] == 0
    _change(issuer, expires_at=0)
    grants = [SavedGrant(issuer.url) for _ in range(8)]
    begin = threading.Barrier(len(grants))

    def ask(grant: SavedGrant) -> str:
        begin.wait(60)
        return grant()

    with ThreadPoolExecutor(len(grants)) as threads:
        assert set(threads.map(ask, grants)) == {"access-2"}
    assert issuer.asked.count("POST /token") == 2
    assert _kept(issuer)["refresh_token"] == issuer.refresh


@pytest.mark.parametrize(("status", "lifetime", "word"), [
    (400, 3600, "not_signed_in"), (401, 3600, "not_signed_in"), (503, 3600, "unavailable"),
    (200, "soon", "unavailable")])
def test_a_renewal_that_fails_is_an_error_and_the_tool_is_not_called(
    issuer: Issuer, status: int, lifetime: Any, word: str,
) -> None:
    assert _login(issuer)[0] == 0
    _change(issuer, expires_at=0)
    issuer.renewal_status, issuer.lifetime = status, lifetime
    issuer.asked.clear()
    assert _outcome(_serve(issuer)[1]) == (True, word)
    assert issuer.asked == ["POST /token"]


def test_a_renewed_token_that_is_no_mcp_grant_any_more_calls_nothing(issuer: Issuer) -> None:
    assert _login(issuer)[0] == 0
    grant = SavedGrant(issuer.url)
    grant()
    issuer.document = _opening_more()
    with pytest.raises(CallError, match=r"no MCP grant.*nora mcp logout.*nora mcp login"):
        grant("access-1")
    issuer.asked.clear()
    assert _outcome(_serve(issuer)[1]) == (True, "denied")
    assert set(issuer.asked) == {"GET /v1/contract"}


def test_a_renewed_grant_that_nora_refuses_says_how_to_sign_in_again(issuer: Issuer) -> None:
    assert _login(issuer)[0] == 0
    issuer.refuses_everybody = True
    with pytest.raises(CallError, match=r"refused; run 'nora mcp logout.*nora mcp login") as told:
        SavedGrant(issuer.url)()
    assert told.value.outcome == "not_signed_in"
    assert issuer.asked.count("POST /token") == 2  # the login's, and one renewal


@pytest.mark.parametrize("callers", [None, [], "mcp"])
def test_a_contract_that_opens_nothing_to_an_mcp_client_proves_no_grant(
    issuer: Issuer, callers: Any,
) -> None:
    issuer.document = {"openapi": "3.1.0", "paths": {}}
    if callers is not None:
        issuer.document["paths"]["/v1/files/widgets"] = {"get": {
            "x-nora-kind": "list", "x-nora-name": "widgets",
            **({"x-nora-callers": callers} if callers else {})}}
    code, said = _login(issuer)
    assert code == 5 and "MCP grant" in said
    assert not MCP_SIGN_INS.file_for(issuer.url).exists() and issuer.clients == {}


def test_a_grant_that_was_ended_calls_nothing_and_says_how_to_sign_in_again(
    issuer: Issuer,
) -> None:
    assert _login(issuer)[0] == 0
    grant = SavedGrant(issuer.url)
    grant()
    assert MCP_SIGN_INS.end(issuer.url, stderr=io.StringIO()) == 0
    assert issuer.clients == {} and not MCP_SIGN_INS.file_for(issuer.url).exists()
    with pytest.raises(CallError, match="nora mcp login"):
        grant()
    code, _, said = _serve(issuer)
    assert code == 4 and "nora mcp login" in said


def test_the_command_takes_its_steps_and_no_token() -> None:
    parse = build_parser().parse_args
    login = parse(["mcp", "login", "https://nora.example", "--kind", "files.rename", "--kind",
                   "files.archive", "--no-browser"])
    assert (login.mcp_command, login.server, login.kinds, login.browser) == (
        "login", "https://nora.example", ["files.rename", "files.archive"], False)
    assert parse(["mcp", "logout", "https://nora.example"]).mcp_command == "logout"
    assert parse(["mcp", "--instance", "home"]).mcp_command is None
    with pytest.raises(SystemExit):
        parse(["mcp", "--url", "https://nora.example", "--instance", "home"])


@pytest.mark.parametrize("misplaced", [
    ["--instance", "home"], ["--url", "https://nora.example"], ["--token-env", "GRANT"],
    ["--contract", "graph"], ["--unit", "unit-work"], ["--unit", ""]])
@pytest.mark.parametrize("step", ["login", "logout"])
@pytest.mark.usefixtures("issuer")
def test_an_option_before_the_step_is_refused_and_not_dropped(
    capsys: pytest.CaptureFixture[str], misplaced: list[str], step: str,
) -> None:
    # No login begins at this address, so none waits for a browser if the option is dropped.
    args = build_parser().parse_args(["mcp", *misplaced, step, "http://nora.example"])
    assert mcp_command(args) == 2
    assert f"options go after 'nora mcp {step}'" in capsys.readouterr().err


def test_a_server_must_be_named_and_a_login_keeps_its_own_instance(
    issuer: Issuer, capsys: pytest.CaptureFixture[str],
) -> None:
    assert mcp_command(build_parser().parse_args(["mcp"])) == 2
    assert "pass --url or --instance" in capsys.readouterr().err
    assert _login(issuer, instance="home")[0] == 0
    # The name that `login` was given reaches it: this one is taken.
    assert mcp_command(build_parser().parse_args(
        ["mcp", "login", "https://nora.example", "--instance", "home", "--no-browser"])) == 2
    assert "'home' is the sign-in at" in capsys.readouterr().err


# ── one read with the grant, for a hook of an outside coding agent ──────────────────────────────

Get = Callable[..., tuple[int, str, str]]


@pytest.fixture
def get(issuer: Issuer, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> Get:
    """Run `nora get --mcp` at the issuer; its exit code, standard output and standard error."""
    for name in ("NORA_MCP_TOKEN", "NORA_OPERATOR_TOKEN"):
        monkeypatch.delenv(name, raising=False)

    def never() -> str:
        raise AssertionError("the operator credential was looked for")

    def run(*words: str, url: bool = True, mcp: bool = True) -> tuple[int, str, str]:
        where = ["--url", issuer.url] if url else []
        args = build_parser().parse_args(["get", *(["--mcp"] if mcp else []), *where, *words])
        code = get_command(args, private_url=issuer.url, operator_token=never)
        said = capsys.readouterr()
        assert not any(word in said.out + said.err for word in ("access-", "refresh-", OPERATOR))
        return code, said.out, said.err

    return run


@pytest.mark.parametrize(("words", "asked"), [
    (["widgets", "--filter", "room=r"], "GET /v1/files/widgets?room=r"),
    (["widgets", "w-1"], "GET /v1/files/widgets/w-1"),
    (["widgets", "--filter", "words=x"], "POST /v1/files/queries")])
def test_a_hook_reads_once_with_the_kept_grant(
    issuer: Issuer, get: Get, words: list[str], asked: str,
) -> None:
    assert _login(issuer, instance="home")[0] == 0
    _command_line_sign_in(issuer)
    issuer.live.add("access-1")
    for where in ({}, {"url": False}):
        issuer.asked.clear()
        issuer.bearers.clear()
        code, out, err = get(*words, "--json", *(["--instance", "home"] if where else []), **where)
        assert (code, json.loads(out)) == (0, {"outcome": "ok"}), err
        assert issuer.asked[-1] == asked and set(issuer.bearers) == {"access-1"}
        assert "with this device's MCP sign-in" in err


def test_a_hook_names_its_unit_in_one_word(issuer: Issuer, get: Get) -> None:
    parameters = issuer.document["paths"]["/v1/files/widgets"]["get"]["parameters"]
    parameters.append({"name": "unit", "in": "query", "schema": {"type": "string"}})
    assert _login(issuer)[0] == 0
    assert get("widgets", "--unit", "unit-work")[0] == 0
    assert issuer.asked[-1] == "GET /v1/files/widgets?unit=unit-work"
    assert get("widgets", "--unit", "a", "--filter", "unit=b")[0] == 2


def test_a_hooks_read_never_falls_back_to_another_credential(
    issuer: Issuer, get: Get, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _command_line_sign_in(issuer)
    monkeypatch.setenv("NORA_OPERATOR_TOKEN", OPERATOR)
    issuer.live.add(OPERATOR)
    code, out, err = get("widgets")
    assert (code, out) == (4, "") and "nora mcp login" in err
    assert get("widgets", "--instance", "home", url=False)[0] == 2
    assert get("widgets", url=False)[0] == 2  # neither the private door nor the default sign-in
    assert get("widgets", "--token-env", "NORA_OPERATOR_TOKEN")[0] == 2
    monkeypatch.setenv("NORA_MCP_TOKEN", OPERATOR)
    assert get("widgets")[0] == 2
    assert issuer.asked == []


@pytest.mark.parametrize("callers", [["person"], ["operator"]])
def test_a_token_that_is_no_mcp_grant_reads_nothing_for_a_hook(
    issuer: Issuer, get: Get, monkeypatch: pytest.MonkeyPatch, callers: list[str],
) -> None:
    issuer.live, issuer.document = {"access-person"}, _opening_more()
    for route in issuer.document["paths"]["/v1/management/people"].values():
        route["x-nora-callers"] = callers
    monkeypatch.setenv("GRANT", "access-person")
    code, out, err = get("widgets", "--token-env", "GRANT")
    assert (code, out) == (5, "") and "no MCP grant" in err
    assert issuer.asked == ["GET /v1/contract"]


def test_a_person_sign_in_kept_in_the_grants_place_reads_nothing_for_a_hook(
    issuer: Issuer, get: Get,
) -> None:
    assert _login(issuer)[0] == 0
    issuer.document = _opening_more()
    issuer.asked.clear()
    assert get("widgets")[0] == 5 and set(issuer.asked) == {"GET /v1/contract"}


def test_a_hook_is_told_what_to_do_about_a_grant_that_ended(
    issuer: Issuer, get: Get, monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _login(issuer)[0] == 0
    issuer.live, issuer.refresh = set(), ""
    code, _, err = get("widgets")
    assert code == 4 and "nora mcp login" in err and "run 'nora login" not in err
    monkeypatch.setenv("NORA_MCP_TOKEN", "ended")
    code, _, err = get("widgets")
    assert code == 4 and "credential was refused" in err and "operator" not in err


def test_the_name_of_a_grants_variable_is_taken_with_mcp_alone(issuer: Issuer, get: Get) -> None:
    _command_line_sign_in(issuer)
    code, _, err = get("widgets", "--token-env", "hidden-word", mcp=False)
    assert code == 2 and "pass --mcp too" in err and "hidden-word" not in err
    assert issuer.asked == []
    assert get("widgets", mcp=False)[0] == 0  # the same command without it is the person's own


@pytest.mark.parametrize("short", [["--m"], ["--mcp", "--token", "GRANT"]])
def test_a_shortened_option_of_get_is_refused_and_not_guessed(short: list[str]) -> None:
    with pytest.raises(SystemExit) as refused:
        build_parser().parse_args(["get", "widgets", *short])
    assert refused.value.code == 2


def test_a_focused_server_and_a_hooks_read_stay_with_the_mcp_grant(
    issuer: Issuer, get: Get, monkeypatch: pytest.MonkeyPatch,
) -> None:
    listing = {**MARKS, "x-nora-contract": "graph", "x-nora-kind": "list"}
    graph = {
        "/v1/graph/rooms": {"get": {**listing, "x-nora-name": "reader_rooms"}},
        "/v1/graph/threads": {"get": {**listing, "x-nora-name": "threads", "parameters": [
            {"name": name, "in": "query", "schema": {"type": "string"}}
            for name in ("unit", "room")]}}}
    issuer.answers["/v1/graph/rooms"] = {"outcome": "ok", "payload": {"items": [
        {"id": "r-1", "unit": "unit-home"}, {"id": "r-2", "unit": "unit-work"}]}}

    # Without a grant nothing is sent, and a person's own token is known by what it opens.
    _command_line_sign_in(issuer)
    monkeypatch.setenv("NORA_OPERATOR_TOKEN", OPERATOR)
    assert (get("widgets")[0], _serve(issuer)[0], issuer.asked) == (4, 4, [])
    monkeypatch.setenv("GRANT", "access-person")
    issuer.document = _opening_more()
    assert get("widgets", "--token-env", "GRANT")[0] == 5
    assert issuer.asked == ["GET /v1/contract"]

    COMMAND_LINE_SIGN_INS.file_for(issuer.url).unlink()
    issuer.document = _document()
    issuer.document["paths"] |= graph
    assert _login(issuer)[0] == 0

    def ask(contract: str, method: str, **params: Any) -> Any:
        _, [said], _ = _serve(issuer, _request(method, params), contracts=[contract],
                              unit="unit-work")
        return said["result"]

    [threads] = ask("graph", "tools/list")["tools"]  # no rooms, since it takes a unit
    assert threads["name"] == "list_threads" and set(
        threads["inputSchema"]["properties"]) == {"room"}
    assert not ask("graph", "tools/call", name="list_threads")["isError"]
    assert get("threads", "--unit", "unit-work")[0] == 0
    assert [one for one in issuer.asked if "threads" in one] == [
        "GET /v1/graph/threads?unit=unit-work"] * 2

    # A widget is found by its room alone, so the rooms are told: those of the bound unit.
    assert {tool["name"] for tool in ask("files", "tools/list")["tools"]} == {
        "list_widgets", "get_widgets", "query_widgets", "do_files_rename", "list_reader_rooms"}
    told = ask("files", "tools/call", name="list_reader_rooms")["structuredContent"]
    assert told["payload"]["items"] == [{"id": "r-2", "unit": "unit-work"}]
