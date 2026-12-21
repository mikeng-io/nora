"""Client sign-ins: the pure rules (fresh proof, which client is approvable) and a logout
that cannot reach Nora. What needs the issuer is proved against the real Hydra."""

from __future__ import annotations

import io
import socket
from dataclasses import replace
from datetime import UTC, datetime, timedelta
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
