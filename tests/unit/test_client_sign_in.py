"""Client sign-ins: the pure rules (fresh proof, which client is approvable) and what the
command line does when the issuer or the kept file misbehaves. What needs a working issuer
is proved against the real Hydra."""

from __future__ import annotations

import io
import json
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from nora.clients.login import _file_for, _save, run_logout, signed_in_token
from nora.domain.authentication import ConsentRequest, PersonSession
from nora.people.app.client_sign_in import DEVICE_GRANT, approvable, has_fresh_proof

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
COMMAND_LINE = ConsentRequest(
    subject="person_alpha", client_id="cli-1", client_name="nora command line",
    scopes=("offline_access",), audience=("https://nora.example",),
    grant_types=(DEVICE_GRANT, "refresh_token"), public=True, own_lifespans=False)


@pytest.mark.parametrize(("proven", "fresh"), [
    (NOW - timedelta(minutes=1), True),
    (NOW - timedelta(minutes=30), False),
    (NOW + timedelta(minutes=1), False),  # a proof from the future is no proof
])
def test_fresh_proof_is_a_proof_made_within_the_window(proven: datetime, fresh: bool) -> None:
    session = PersonSession(session_id="s", external_id="p", authenticated_at=proven,
                            expires_at=NOW + timedelta(days=1), methods=("code",))
    assert has_fresh_proof(session, now=NOW, window=timedelta(minutes=5)) is fresh


@pytest.mark.parametrize("change", [
    {"redirect_uris": ("http://127.0.0.1:9/cb",)},
    {"public": False},
    {"own_lifespans": True},
    {"grant_types": ("authorization_code", "refresh_token")},
    {"grant_types": (DEVICE_GRANT, "client_credentials")},
])
def test_only_a_public_device_client_of_default_lifetimes_is_approvable(
    change: dict[str, object],
) -> None:
    assert approvable(COMMAND_LINE)
    assert not approvable(replace(COMMAND_LINE, **change))  # type: ignore[arg-type]


def test_logout_that_cannot_reach_nora_forgets_and_says_it_may_be_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NORA_SIGN_IN_DIR", str(tmp_path / "sign-ins"))
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        server = f"http://127.0.0.1:{probe.getsockname()[1]}"  # nothing listens here
    _save(server, {"access_token": "ory_at_x", "registration_client_uri":
                   f"{server}/oauth2/register/c", "registration_access_token": "t",
                   "token_endpoint": f"{server}/oauth2/token"})
    out = io.StringIO()
    assert run_logout(server=server, stderr=out) == 3
    assert not _file_for(server).exists()
    assert "may still be live" in out.getvalue()


@contextmanager
def _answering(answers: dict[str, tuple[int, object]]) -> Iterator[tuple[str, list[str]]]:
    """One server standing for Nora and her issuer, with the requests it was sent."""
    asked: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def _answer(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            asked.append(f"{self.command} {self.path}")
            status, body = answers[asked[-1]]
            self.send_response(status)
            self.end_headers()
            if status != 204:
                self.wfile.write(json.dumps(body).encode())

        do_GET = do_POST = do_DELETE = _answer  # noqa: N815 — the names http.server calls

        def log_message(self, *_: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, args=(0.01,))
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", asked
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def _keep(server: str, **fields: object) -> Path:
    _save(server, {"access_token": "old", "refresh_token": "r1", "client_id": "c",
                   "expires_at": 0, "registration_client_uri": f"{server}/register/c",
                   "registration_access_token": "t", "token_endpoint": f"{server}/token",
                   **fields})
    return _file_for(server)


@pytest.mark.parametrize(("removal", "code"), [(204, 0), (500, 3)])
def test_logout_claims_success_only_when_the_registration_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, removal: int, code: int,
) -> None:
    """Nora refuses a suspended person's token whether or not the issuer ended the sign-in."""
    monkeypatch.setenv("NORA_SIGN_IN_DIR", str(tmp_path / "sign-ins"))
    with _answering({"POST /token": (200, {"access_token": "new", "expires_in": 60}),
                     "DELETE /register/c": (removal, {}),
                     "GET /v1/contract": (401, {})}) as (server, _):
        path, out = _keep(server), io.StringIO()
        assert run_logout(server=server, stderr=out) == code
    assert not path.exists()
    assert ("may still be live" in out.getvalue()) is (code == 3)


def test_logout_calls_nothing_named_by_a_file_others_can_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NORA_SIGN_IN_DIR", str(tmp_path / "sign-ins"))
    with _answering({}) as (server, asked):
        path, out = _keep(server), io.StringIO()
        path.chmod(0o620)
        assert run_logout(server=server, stderr=out) == 3
    assert asked == []
    assert not path.exists()
    assert "may still be live" in out.getvalue()


@pytest.mark.parametrize("kept", [
    {"expires_at": "soon"},
    {"access_token": None, "expires_at": time.time() + 3600},
])
def test_a_damaged_sign_in_is_renewed_and_keeps_its_refresh_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kept: dict[str, object],
) -> None:
    monkeypatch.setenv("NORA_SIGN_IN_DIR", str(tmp_path / "sign-ins"))
    with _answering({"POST /token": (200, {"access_token": "new", "expires_in": 60})}) as (
            server, _):
        path = _keep(server, **kept)
        assert signed_in_token(server) == ("new", None, 0)
    assert '"refresh_token": "r1"' in path.read_text()


def test_no_sign_in_is_answered_without_creating_or_locking_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    sealed = tmp_path / "sealed"
    sealed.mkdir(mode=0o500)  # nothing can be created beneath it
    monkeypatch.setenv("NORA_SIGN_IN_DIR", str(sealed / "sign-ins"))
    try:
        assert signed_in_token("https://nora.example") == (None, None, 0)
        assert list(sealed.iterdir()) == []
    finally:
        sealed.chmod(0o700)
