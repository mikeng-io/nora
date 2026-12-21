"""Client sign-ins: the door's check of an issued token, approval with fresh proof, and a
logout that cannot reach Nora."""

from __future__ import annotations

import io
import socket
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nora.clients.login import _file_for, _save, run_logout, sign_in_dir
from nora.domain.api import Caller, CallerKind
from nora.domain.authentication import ConsentRequest, IssuedToken, PersonSession
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
    complete,
    unavailable,
)
from nora.people import PersonAuthenticationError
from nora.people.app.client_sign_in import decide_consent, identify_client_token
from nora.testing.managed import FakeBindingStore

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
NORA = "https://nora.example"
ALPHA = Caller(kind=CallerKind.PERSON, person_id="person_alpha", session_id="s-alpha")


class _Issuer:
    """Stands in for Hydra: answers what it is given and records what was granted."""

    def __init__(self, *, token: tuple[Outcome, IssuedToken | None] | None = None) -> None:
        self.token = token
        self.granted: list[tuple[str, ...]] = []
        self.asked = ConsentRequest(subject="person_alpha", client_id="cli-1",
                                    client_name="nora command line", scopes=("offline_access",),
                                    audience=(NORA,))

    async def introspect(self, token: str) -> tuple[Outcome, IssuedToken | None]:
        assert self.token is not None
        return self.token

    async def consent_request(self, *, challenge: str) -> tuple[Outcome, ConsentRequest | None]:
        return complete(), self.asked

    async def accept_consent(self, *, challenge: str, asked: ConsentRequest,
                             audience: tuple[str, ...], approved_with: str,
                             ) -> tuple[Outcome, str | None]:
        self.granted.append(audience)
        return complete(), "https://issuer.example/next"


class _Sessions:
    def __init__(self, authenticated_at: datetime) -> None:
        self.session = PersonSession(session_id="s-alpha", external_id="person_alpha",
                                     authenticated_at=authenticated_at,
                                     expires_at=NOW + timedelta(days=1), methods=("code",))

    async def whoami(self, session_token: str) -> tuple[Outcome, PersonSession | None]:
        return complete(), self.session


async def _alpha_bindings() -> FakeBindingStore:
    bindings = FakeBindingStore()
    await bindings.register(
        person=ManagedPerson(person_id="person_alpha", lifecycle=PersonLifecycle.ACTIVE,
                             kratos_identity_id="k"),
        account=ManagedAccount(account_id="acct-alpha", person_id="person_alpha",
                               platform="discord",
                               identifiers=frozenset({Identifier("discord", "user_id", "a")}),
                               state=AccountState.BOUND))
    return bindings


async def test_a_token_for_another_nora_is_nobody_and_an_unanswering_issuer_is_unavailable(
) -> None:
    bindings = await _alpha_bindings()
    ours = _Issuer(token=(complete(), IssuedToken("person_alpha", "cli-1", (NORA,))))
    theirs = _Issuer(token=(complete(), IssuedToken("person_alpha", "cli-1",
                                                    ("https://other.example",))))
    caller = await identify_client_token("ory_at_t", bindings=bindings, issuer=ours,
                                         audience=NORA)
    assert caller is not None and caller.person_id == "person_alpha"
    assert await identify_client_token("ory_at_t", bindings=bindings, issuer=theirs,
                                       audience=NORA) is None
    with pytest.raises(PersonAuthenticationError):
        await identify_client_token("ory_at_t", bindings=bindings,
                                    issuer=_Issuer(token=(unavailable("down"), None)),
                                    audience=NORA)


@pytest.mark.parametrize(("proven", "client_id", "granted"), [
    (NOW - timedelta(minutes=1), "cli-1", True),
    (NOW - timedelta(minutes=30), "cli-1", False),   # an old proof asks for a new one
    (NOW - timedelta(minutes=1), "cli-other", False),  # not the client the person was shown
])
async def test_approving_needs_fresh_proof_and_the_client_shown(
    proven: datetime, client_id: str, granted: bool,
) -> None:
    issuer = _Issuer()
    decided = await decide_consent(
        ALPHA, challenge="c", client_id=client_id, approve=True, session_token="t",  # noqa: S106 — synthetic
        sessions=_Sessions(proven), issuer=issuer, audience=NORA, now=NOW)
    assert (decided.outcome.status is OutcomeStatus.COMPLETE) is granted
    assert issuer.granted == ([(NORA,)] if granted else [])


def test_logout_that_cannot_reach_nora_forgets_and_says_it_may_be_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NORA_SIGN_IN_DIR", str(tmp_path / "sign-ins"))
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        server = f"http://127.0.0.1:{probe.getsockname()[1]}"  # nothing listens here
    _save(server, {"access_token": "ory_at_x", "registration_client_uri":
                   f"{server}/oauth2/register/c", "registration_access_token": "t"})
    assert _file_for(server).parent == sign_in_dir()
    out = io.StringIO()
    assert run_logout(server=server, stderr=out) == 3
    assert not _file_for(server).exists()
    assert "may still be live" in out.getvalue()
