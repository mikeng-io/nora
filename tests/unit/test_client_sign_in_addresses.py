"""Where the sign-ins of `nora login` and `nora mcp login` go: over TLS, or to this very device when
the server is on it, and to no other address that a server or a kept file names; and what of a
server's words reaches the terminal."""

from __future__ import annotations

import io
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from socketserver import BaseRequestHandler, ThreadingTCPServer

import pytest

from nora.clients.login import COMMAND_LINE_SIGN_INS, run_login, run_logout
from nora.clients.mcp_login import MCP_SIGN_INS
from nora.clients.sign_ins import SignIns
from nora.clients.transport import exchange
from tests.integration.tls import server_and_trust
from tests.unit.test_client_sign_in import _issuer, answering

REFUSED = ("http://127.0.0.1", "https://127.0.0.1", "https://127.1", "https://0127.0.0.1",
           "https://localhost.", "https://[::ffff:127.0.0.1]", "http://plain.example")
METADATA = "GET /.well-known/oauth-authorization-server"


@pytest.fixture(autouse=True)
def _every_host_is_here(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every name leads to this device, so that a request sent anywhere is seen."""
    monkeypatch.setenv("NORA_SIGN_IN_DIR", str(tmp_path / "sign-ins"))
    monkeypatch.setenv("NORA_MCP_SIGN_IN_DIR", str(tmp_path / "mcp-sign-ins"))
    look_up = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", lambda _host, *more, **named: look_up(
        "127.0.0.1", *more, **named))


@contextmanager
def _elsewhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answers: dict[str, tuple[int, object]],
) -> Iterator[tuple[str, list[str]]]:
    """A Nora at another host, over TLS that this device trusts."""
    serving, _ = server_and_trust(tmp_path, "nora.example")
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "server.pem"))
    with answering(answers, "nora.example", serving) as served:
        yield served


@contextmanager
def _listening() -> Iterator[tuple[int, list[bytes]]]:
    """A port of this device and what was sent to it, a connection that only opens included."""
    called: list[bytes] = []

    class Handler(BaseRequestHandler):
        def handle(self) -> None:
            called.append(self.request.recv(4096))

    with ThreadingTCPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            yield server.server_address[1], called
        finally:
            server.shutdown()
            thread.join()


def _login(server: str) -> tuple[int, str]:
    err = io.StringIO()
    return run_login(server=server, stderr=err, sleep=lambda _: None), err.getvalue()


@pytest.mark.parametrize("host", ["nora.example", "10.0.0.1", "127.1", "localhost."])
def test_a_login_without_tls_to_another_host_is_refused_before_anything_is_asked(
    host: str,
) -> None:
    answers: dict[str, tuple[int, object]] = {}
    with answering(answers, host) as (server, asked):
        answers |= _issuer(server)
        code, said = _login(server)
        assert asked == []
        assert code == 2 and "http on this device" in said


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::1]"])
def test_a_login_and_logout_without_tls_work_on_this_very_device(host: str) -> None:
    answers: dict[str, tuple[int, object]] = {}
    with answering(answers, host) as (server, asked):
        answers |= _issuer(server)
        assert _login(server)[0] == 0
        assert run_logout(server=server, stderr=io.StringIO()) == 0
        assert asked[-1] == "DELETE /register/c"


def test_a_login_elsewhere_that_is_refused_is_ended_at_its_own_issuer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers: dict[str, tuple[int, object]] = {}
    with _elsewhere(tmp_path, monkeypatch, answers) as (server, asked):
        answers |= _issuer(server) | {"POST /token": (400, {"error": "access_denied"})}
        assert _login(server)[0] == 4
        assert asked[-1] == "DELETE /register/c"


@pytest.mark.parametrize("address", REFUSED)
@pytest.mark.parametrize("field", [
    "issuer", "registration_endpoint", "device_authorization_endpoint", "token_endpoint",
    "registration_client_uri"])
def test_an_address_a_server_elsewhere_may_not_name_is_sent_nothing_by_a_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str, address: str,
) -> None:
    answers: dict[str, tuple[int, object]] = {}
    with _listening() as (port, called), _elsewhere(tmp_path, monkeypatch, answers) as (
            server, asked):
        named = f"{address}:{port}"
        # The person refuses, so that a login that got so far would also ask for its end.
        answers |= _issuer(server) | {"POST /token": (400, {"error": "access_denied"})}
        step = {"issuer": "GET /.well-known/oauth-protected-resource",
                "registration_client_uri": "POST /register"}.get(field, METADATA)
        status, body = answers[step]
        assert isinstance(body, dict)
        answers[step] = status, body | (
            {"authorization_servers": [named]} if field == "issuer" else {field: f"{named}/x"})
        code, _ = _login(server)
        assert called == []
        assert code == 3 and asked[-1] == step
        assert not COMMAND_LINE_SIGN_INS.file_for(server).exists()
        exchange("DELETE", f"{named}/x", token="t")  # noqa: S106 — it can be reached
        assert len(called) == 1


@pytest.mark.parametrize("missing", ["registration_client_uri", "registration_access_token"])
def test_a_login_that_could_not_be_ended_again_is_not_begun(missing: str) -> None:
    answers: dict[str, tuple[int, object]] = {}
    with answering(answers) as (server, asked):
        answers |= _issuer(server)
        status, body = answers["POST /register"]
        assert isinstance(body, dict)
        answers["POST /register"] = status, {**body, missing: None}
        code, said = _login(server)
        assert code == 3 and "no way to end" in said and asked[-1] == "POST /register"


@pytest.mark.parametrize("sign_ins", [COMMAND_LINE_SIGN_INS, MCP_SIGN_INS])
@pytest.mark.parametrize(("server", "address"), [
    *(("https://nora.example", address) for address in REFUSED),
    ("http://nora.example", "http://nora.example")])
def test_a_logout_sends_its_key_to_no_address_the_server_may_not_name(
    sign_ins: SignIns, server: str, address: str,
) -> None:
    with _listening() as (port, called):
        named, err = f"{address}:{port}/register/c", io.StringIO()
        sign_ins.save(server, {"registration_client_uri": named, "registration_access_token": "t"})
        code = sign_ins.end(server, stderr=err)
        assert called == []
        assert code == 3 and "may still be live" in err.getvalue()
        assert not sign_ins.file_for(server).exists()
        exchange("DELETE", named, token="t")  # noqa: S106 — it can be reached
        assert len(called) == 1


@pytest.mark.parametrize("sign_ins", [COMMAND_LINE_SIGN_INS, MCP_SIGN_INS])
def test_a_kept_sign_in_is_not_used_without_tls_at_another_host(sign_ins: SignIns) -> None:
    for server, usable in (("http://127.0.0.1:9", True), ("http://nora.example", False)):
        sign_ins.save(server, {"access_token": "live", "expires_at": time.time() + 3600})
        token, why, code = sign_ins.token(server)
        assert (token, code) == (("live", 0) if usable else (None, 4))
        assert usable or f"logout {server}" in (why or "")


@pytest.mark.parametrize("sign_ins", [COMMAND_LINE_SIGN_INS, MCP_SIGN_INS])
@pytest.mark.parametrize(("server", "address"), [
    *(("https://nora.example", address) for address in REFUSED),
    ("http://nora.example", "http://nora.example")])
def test_a_renewal_sends_its_token_to_no_address_the_server_may_not_name(
    sign_ins: SignIns, server: str, address: str,
) -> None:
    with _listening() as (port, called):
        named = f"{address}:{port}/token"
        sign_ins.save(server, {"access_token": "old", "refresh_token": "r", "client_id": "c",
                               "expires_at": 0, "token_endpoint": named})
        token, why, code = sign_ins.token(server)
        assert called == []
        assert (token, code) == (None, 4) and f"logout {server}" in (why or "")
        exchange("POST", named, form={})  # the same address can be reached
        assert len(called) == 1


@pytest.mark.parametrize("page", [
    "javascript:alert(1)", "file:///etc/passwd", "http://phish.example/device",
    "https://127.0.0.1/device", "https://nora.example/\x1b]52;c;cm0=\x07", None])
def test_a_page_to_approve_on_that_may_not_be_named_is_not_shown_and_ends_the_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, page: str | None,
) -> None:
    answers: dict[str, tuple[int, object]] = {}
    with _elsewhere(tmp_path, monkeypatch, answers) as (server, asked):
        answers |= _issuer(server) | {"POST /device": (200, {
            "device_code": "d", "user_code": "ABCD", "verification_uri": page})}
        code, said = _login(server)
        assert code == 3 and "Open" not in said and str(page) not in said
        assert asked[-2:] == ["POST /device", "DELETE /register/c"]


@pytest.mark.parametrize("hostile", ["\x1b[2J", "\x1b]52;c;cm0=\x07", "\x9b2J"])
def test_what_an_issuer_says_cannot_steer_the_terminal(hostile: str) -> None:
    answers: dict[str, tuple[int, object]] = {}
    with answering(answers) as (server, _):
        answers |= _issuer(server) | {
            "POST /device": (200, {"device_code": "d", "user_code": f"code{hostile}",
                                   "verification_uri": f"{server}/verify"}),
            "POST /token": (400, {"error": f"error{hostile}"})}
        code, said = _login(server)
        assert code == 4 and f"Open {server}/verify" in said
        for word in ("code", "error"):
            assert f"{word}{hostile.encode('unicode_escape').decode()}" in said
        assert said.replace("\n", "").isprintable()
