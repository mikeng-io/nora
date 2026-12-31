"""Client sign-ins and apps: the pure rules (which client is what) and what the
command line does when the issuer or the kept file misbehaves. What needs a working issuer
is proved against the real Hydra."""

from __future__ import annotations

import io
import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import replace
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from nora.app.api import build_public_door
from nora.clients.login import (
    _file_for,
    _save,
    kept_sign_ins,
    run_login,
    run_logout,
    signed_in_token,
)
from nora.domain.api import Caller, CallerKind
from nora.domain.authentication import App, Approval, ConsentRequest
from nora.domain.managed import (
    ManagedPerson,
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
    complete,
)
from nora.infra.ory.hydra import HydraClient, _asked_of, _parse_consent
from nora.obs.metrics import Metrics
from nora.people import FreshProof, register_issuer_hand_offs
from nora.people.app.client_sign_in import (
    DEVICE_GRANT,
    HandOff,
    approvable,
    decide_consent,
    describe_consent,
    is_app,
)
from nora.testing.managed import FakeBindingStore
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from nora.web.v1 import CALLER_KEY, COOKIE_AUTH_KEY
from tests.ports import lease_port

COMMAND_LINE = ConsentRequest(
    request_id="consent-1", subject="person_alpha", client_id="cli-1",
    client_name="nora command line", scopes=("offline_access",), audience=("https://nora.example",),
    grant_types=(DEVICE_GRANT, "refresh_token"), public=True, own_lifespans=False)


async def _in_a_unit(_person: str) -> bool:
    return True


@pytest.mark.parametrize("change", [
    {"redirect_uris": ("http://127.0.0.1:9/cb",)},
    {"public": False},
    {"token_lifetime": timedelta(hours=1)},
    {"own_lifespans": True},
    {"grant_types": ("authorization_code", "refresh_token")},
    {"grant_types": (DEVICE_GRANT, "client_credentials")},
])
def test_only_a_public_device_client_of_default_lifetimes_is_approvable(
    change: dict[str, object],
) -> None:
    assert approvable(COMMAND_LINE)
    assert not approvable(replace(COMMAND_LINE, **change))  # type: ignore[arg-type]


@contextmanager
def answering(answers: dict[str, tuple[int, object]]) -> Iterator[tuple[str, list[str]]]:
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
                raw = body if isinstance(body, bytes) else json.dumps(body).encode()
                with suppress(ConnectionError):  # a client may stop reading what is too long
                    self.wfile.write(raw)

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


@pytest.mark.parametrize(("removal", "code", "kept", "said"), [
    (204, 0, False, "signed out"),
    (404, 0, False, "signed out"),
    (401, 3, False, "may still be live"),  # it can never end it: kept, it would block a login
    (500, 3, True, "again"),
])
def test_logout_asks_only_the_issuer_and_keeps_a_sign_in_it_could_not_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, removal: int, code: int, kept: bool,
    said: str,
) -> None:
    monkeypatch.setenv("NORA_SIGN_IN_DIR", str(tmp_path / "sign-ins"))
    with answering({"DELETE /register/c": (removal, {})}) as (server, asked):
        path, out = _keep(server), io.StringIO()
        before = path.read_bytes()
        assert run_logout(server=server, stderr=out) == code
        assert asked == ["DELETE /register/c"]  # no token is renewed on the way out
    assert path.exists() is kept and (not kept or path.read_bytes() == before)
    assert said in out.getvalue()


def test_logout_run_again_after_an_issuer_was_unreachable_ends_the_sign_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NORA_SIGN_IN_DIR", str(tmp_path / "sign-ins"))
    gone = f"http://127.0.0.1:{lease_port()}"  # nothing listens here
    with answering({"DELETE /register/c": (204, None)}) as (server, _):
        path = _keep(server, registration_client_uri=f"{gone}/register/c")
        assert run_logout(server=server, stderr=io.StringIO()) == 3 and path.exists()
        _keep(server)
        assert run_logout(server=server, stderr=io.StringIO()) == 0 and not path.exists()


def test_logout_calls_nothing_named_by_a_file_others_can_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NORA_SIGN_IN_DIR", str(tmp_path / "sign-ins"))
    with answering({}) as (server, asked):
        path, out = _keep(server), io.StringIO()
        path.chmod(0o620)
        assert run_logout(server=server, stderr=out) == 3
    assert asked == []
    assert not path.exists()
    assert "may still be live" in out.getvalue()


@pytest.mark.parametrize("content", [
    "not json", "[]", "{}",
    '{"registration_client_uri": "", "registration_access_token": "t"}',
    '{"registration_client_uri": "https://nora.example/r/c", "registration_access_token": ""}',
])
def test_logout_forgets_a_sign_in_that_names_no_registration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str,
) -> None:
    monkeypatch.setenv("NORA_SIGN_IN_DIR", str(tmp_path / "sign-ins"))
    server, out = "https://nora.example", io.StringIO()
    path = _keep(server)
    path.write_text(content)
    assert run_logout(server=server, stderr=out) == 3
    assert not path.exists() and "may still be live" in out.getvalue()


@pytest.mark.parametrize("kept", [
    {"expires_at": "soon"},
    {"access_token": None, "expires_at": time.time() + 3600},
])
def test_a_damaged_sign_in_is_renewed_and_keeps_its_refresh_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kept: dict[str, object],
) -> None:
    monkeypatch.setenv("NORA_SIGN_IN_DIR", str(tmp_path / "sign-ins"))
    with answering({"POST /token": (200, {"access_token": "new", "expires_in": 60})}) as (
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


def _issuer(server: str) -> dict[str, tuple[int, object]]:
    """The answers of a Nora that is her own issuer and approves at once."""
    return {
        "GET /.well-known/oauth-protected-resource": (
            200, {"resource": server, "authorization_servers": [server]}),
        "GET /.well-known/oauth-authorization-server": (200, {
            "issuer": server, "registration_endpoint": f"{server}/register",
            "device_authorization_endpoint": f"{server}/device",
            "token_endpoint": f"{server}/token"}),
        "POST /register": (201, {"client_id": "c"}),
        "POST /device": (200, {"device_code": "d", "user_code": "ABCD"}),
        "POST /token": (200, {"access_token": "new", "expires_in": 3600})}


def test_a_sign_in_is_kept_under_the_name_given_else_its_servers_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NORA_SIGN_IN_DIR", str(tmp_path / "sign-ins"))
    first: dict[str, tuple[int, object]] = {}
    second: dict[str, tuple[int, object]] = {}
    with answering(first) as (home, _), answering(second) as (work, asked):
        first |= _issuer(home)
        second |= _issuer(work)

        def login(server: str, name: str | None) -> tuple[int, str]:
            out = io.StringIO()
            return run_login(server=server, instance=name, stderr=out,
                             sleep=lambda _: None), out.getvalue()

        assert login(home, "home")[0] == 0
        code, said = login(work, "home")  # a name leads to one server
        assert code == 2 and home in said and asked == []
        assert login(work, None)[0] == 0
        assert kept_sign_ins() == {"home": home, work.removeprefix("http://"): work}
        assert signed_in_token(home)[0] == "new"


def test_a_kept_file_speaks_only_for_the_server_it_is_named_after(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NORA_SIGN_IN_DIR", str(tmp_path / "sign-ins"))
    _save("https://nora.example", {"server": "https://evil.example", "instance": "home"})
    assert kept_sign_ins() == {}
    _save("https://nora.example", {"server": "https://nora.example"})
    assert kept_sign_ins() == {"nora.example": "https://nora.example"}


class _Waiting:
    """An issuer holding one approvable request, which counts its approvals."""

    approvals = 0

    async def consent_request(self, *, challenge: str) -> tuple[Outcome, ConsentRequest]:
        return complete(), COMMAND_LINE

    async def accept_consent(self, **_: object) -> tuple[Outcome, str]:
        self.approvals += 1
        return complete(), "https://issuer.example/next"


async def test_an_approval_whose_fresh_proof_cannot_be_checked_is_unavailable_and_approves_nothing(
) -> None:
    issuer, portal = _Waiting(), "https://portal.example"
    caller = Caller(kind=CallerKind.PERSON, person_id="person_alpha", session_id="sess-1")

    @web.middleware
    async def signed_in(request: web.Request, handler: Any) -> web.StreamResponse:
        request[CALLER_KEY], request[COOKIE_AUTH_KEY] = caller, True
        return await handler(request)

    # Nobody has a session here, so whether the proof is fresh is unknown.
    bindings = FakeBindingStore()
    bindings.people["person_alpha"] = ManagedPerson("person_alpha", PersonLifecycle.ACTIVE)
    fresh_proof = FreshProof(bindings=bindings, sessions=FakeSessionAuthority(),
                             statements=FakeStatementRecord(),
                             window=timedelta(minutes=5))
    app = web.Application(middlewares=[signed_in])
    register_issuer_hand_offs(app, issuer=issuer, fresh_proof=fresh_proof,  # type: ignore[arg-type]
                              portal_origin=portal, audience="https://nora.example",
                              issuer_url="https://issuer.example", bindings=bindings)
    async with TestClient(TestServer(app)) as client:
        answer = await client.post(
            "/v1/sign-in/issuer/decision", headers={"Origin": portal},
            json={"challenge": "c", "client_id": COMMAND_LINE.client_id, "approve": True})
        assert (answer.status, await answer.json()) == (503, {"error": "unavailable"})
    assert issuer.approvals == 0


@pytest.mark.parametrize(("leads_to", "given"), [
    ("https://auth.example/oauth2/auth?login_verifier=v", True),
    ("https://AUTH.example:443/oauth2/auth", True),
    ("https://evil.example/oauth2/auth", False),
    ("https://portal.example/oauth2/auth", False),
    ("http://auth.example/oauth2/auth", False),
    ("https://auth.example:8443/oauth2/auth", False),
    ("https://auth.example.evil.example/", False),
    ("https://auth.example@evil.example/", False),
    ("https://evil.example\\@auth.example/", False),  # a browser goes to the first of them
])
@pytest.mark.parametrize(("step", "body"), [
    ("login", {}), ("consent", {}), ("code", {"user_code": "ABCD"}),
    ("decision", {"client_id": COMMAND_LINE.client_id, "approve": False})])
async def test_a_way_on_is_given_only_to_the_issuer_the_settings_name(
    step: str, body: dict[str, object], leads_to: str, given: bool,
) -> None:
    class Leading(_Waiting):
        async def consent_request(self, *, challenge: str) -> tuple[Outcome, ConsentRequest]:
            return complete(), ASKED_BY_APP if step == "consent" else COMMAND_LINE

        async def lead(self, **_: object) -> tuple[Outcome, str]:
            return complete(), leads_to

        accept_login = accept_code = accept_app = refuse_consent = lead

    @web.middleware
    async def signed_in(request: web.Request, handler: Any) -> web.StreamResponse:
        request[CALLER_KEY] = Caller(kind=CallerKind.PERSON, person_id="person_alpha",
                                     session_id="sess-1")
        request[COOKIE_AUTH_KEY] = True
        return await handler(request)

    bindings = FakeBindingStore()
    bindings.people["person_alpha"] = ManagedPerson("person_alpha", PersonLifecycle.ACTIVE)
    app = web.Application(middlewares=[signed_in])
    register_issuer_hand_offs(
        app, issuer=Leading(), portal_origin="https://portal.example",  # type: ignore[arg-type]
        issuer_url="https://auth.example/", audience="https://portal.example",
        bindings=bindings, apps=(APP,), in_a_unit=_in_a_unit, fresh_proof=FreshProof(
            bindings=bindings, sessions=FakeSessionAuthority(),
            statements=FakeStatementRecord(), window=timedelta(minutes=5)))
    async with TestClient(TestServer(app)) as client:
        answer = await client.post(
            f"/v1/sign-in/issuer/{step}", headers={"Origin": "https://portal.example"},
            json={"challenge": "c", **body})
        assert (answer.status, await answer.json()) == (
            (200, {"redirect_to": leads_to}) if given else (503, {"error": "unavailable"}))


def test_a_public_door_with_an_issuer_needs_a_fresh_proof_window() -> None:
    with pytest.raises(ValueError, match="fresh_proof_seconds"):
        build_public_door(
            routes=(), metrics=Metrics(), bindings=FakeBindingStore(),
            sessions=FakeSessionAuthority(), portal_origin="https://portal.example",
            issuer=_Waiting(), issuer_url="https://issuer.example",  # type: ignore[arg-type]
            resource_url="https://nora.example")


async def test_an_ending_while_the_proof_is_checked_outdates_the_approval() -> None:
    bindings, given = FakeBindingStore(), []
    bindings.people["person_alpha"] = ManagedPerson("person_alpha", PersonLifecycle.ACTIVE)

    class Recording(_Waiting):
        async def accept_consent(self, *, approval: Approval, **_: object) -> tuple[Outcome, str]:
            given.append(approval)
            return complete(), "https://issuer.example/next"

    async def ended_meanwhile(_caller: Caller) -> None:
        await bindings.end_client_sign_ins("person_alpha")

    await decide_consent(
        Caller(kind=CallerKind.PERSON, person_id="person_alpha", session_id="sess-1"),
        challenge="c", client_id=COMMAND_LINE.client_id, approve=True,
        issuer=Recording(),  # type: ignore[arg-type]
        audience="https://nora.example", missing_step=ended_meanwhile, bindings=bindings)
    assert [a.ended for a in given] == [0]
    assert await bindings.client_sign_ins_ended("person_alpha") == 1


APP = App("example-game", "Example Game", "https://game.example/enter",
          "https://game.example/enter/back")
ASKED_BY_APP = ConsentRequest(
    request_id="consent-2", subject="person_alpha", client_id=APP.client_id,
    client_name="whatever it says", scopes=("openid",), audience=(),
    grant_types=("authorization_code",), redirect_uris=(APP.redirect_url,), public=True,
    own_lifespans=False, response_types=("code",), pairwise=True,
    sent_back_to=APP.redirect_url, proof_key=True)


@pytest.mark.parametrize("change", [
    {"client_id": "another"},
    {"scopes": ("openid", "profile")},
    {"scopes": ()},
    {"audience": ("https://nora.example",)},
    {"grant_types": ("authorization_code", "refresh_token")},
    {"response_types": ("code", "id_token")},
    {"redirect_uris": (APP.redirect_url, "https://game.example/other")},
    {"redirect_uris": ("https://game.example/other",)},
    {"sent_back_to": "http://127.0.0.1:9/enter/back"},  # Hydra takes any port of a loopback one
    {"sent_back_to": None},
    {"public": False},
    {"pairwise": False},
    {"own_lifespans": True},
    {"token_lifetime": timedelta(hours=12)},
    {"proof_key": False},
])
def test_only_a_request_that_is_the_entry_exactly_is_the_app(change: dict[str, object]) -> None:
    assert is_app(ASKED_BY_APP, APP)
    assert not is_app(replace(ASKED_BY_APP, **change), APP)  # type: ignore[arg-type]
    assert not approvable(ASKED_BY_APP) and not is_app(COMMAND_LINE, APP)


@pytest.mark.parametrize(("stated", "lifetime"), [
    ("12h0m0s", timedelta(hours=12)), ("30m0s", timedelta(minutes=30)),
    ("45s", timedelta(seconds=45)),
    ("1m0.5s", None), ("-1h0m0s", None), (43200, None), (None, None)])
def test_a_lifetime_that_cannot_be_read_is_one_the_app_does_not_have(
    stated: object, lifetime: timedelta | None,
) -> None:
    asked = _parse_consent({
        "consent_request_id": "c", "subject": "person_alpha",
        "client": {"client_id": APP.client_id,
                   "authorization_code_grant_access_token_lifespan": stated}})
    assert asked is not None
    assert (asked.token_lifetime, asked.own_lifespans) == (
        lifetime, stated is not None and lifetime is None)


@pytest.mark.parametrize("query", [
    "redirect_uri={back}&redirect_uri=https%3A%2F%2Fevil.example&{key}",
    "redirect_uri={back}&{key}&request=eyJhbGciOiJub25lIn0.e30.",
    "redirect_uri={back}&{key}&request_uri=https%3A%2F%2Fgame.example%2Fr",
    "redirect_uri={back}&code_challenge={proof}&code_challenge_method=plain",
    "redirect_uri={back}&code_challenge={proof};x&code_challenge_method=S256",  # Hydra drops it
    "redirect_uri={back}&code_challenge={proof}x&code_challenge_method=S256",
    "redirect_uri={back}&code_challenge=&code_challenge_method=S256",
    "redirect_uri={back}&{key}&code_challenge_method=plain",
    "{key}",
])
def test_a_request_that_says_two_things_or_hides_one_has_not_said_it(query: str) -> None:
    back, proof = quote(APP.redirect_url, safe=""), "generated-challenge_0123456789-0123456789ab"
    key = f"code_challenge={proof}&code_challenge_method=S256"

    def said(asked: str) -> tuple[str | None, bool]:
        return _asked_of("https://nora.example/oauth2/auth?" + asked.format(
            back=back, key=key, proof=proof))

    assert said("redirect_uri={back}&{key}") == (APP.redirect_url, True)
    assert said(query) != (APP.redirect_url, True)


@pytest.mark.parametrize(("status", "read_as"), [
    (401, OutcomeStatus.DENIED), (503, OutcomeStatus.UNAVAILABLE)])
async def test_a_request_that_expired_is_refused_and_not_an_issuer_that_is_away(
    status: int, read_as: OutcomeStatus,
) -> None:
    async def answer(_request: web.Request) -> web.Response:
        return web.json_response({"error": "request_unauthorized"}, status=status)

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", answer)
    async with TestClient(TestServer(app)) as hydra:
        issuer = HydraClient(hydra.session, str(hydra.make_url("")).rstrip("/"))
        for outcome, _ in (await issuer.accept_login(challenge="c", subject="person_alpha"),
                           await issuer.consent_request(challenge="c"),
                           await issuer.accept_app(challenge="c", name="Alpha")):
            assert outcome.status is read_as
        # Elsewhere a 401 says nothing of a person's sign-ins.
        assert (await issuer.introspect("token"))[0].status is OutcomeStatus.UNAVAILABLE
        assert (await issuer.client_sign_ins(subject="person_alpha"))[0].status is (
            OutcomeStatus.UNAVAILABLE)


async def test_an_app_is_told_no_name_where_nora_has_none_and_nothing_where_she_cannot_read(
) -> None:
    told: list[str] = []

    class Asking(_Waiting):
        async def consent_request(self, *, challenge: str) -> tuple[Outcome, ConsentRequest]:
            return complete(), ASKED_BY_APP

        async def accept_app(self, *, challenge: str, name: str) -> tuple[Outcome, str]:
            told.append(name)
            return complete(), "https://issuer.example/next"

    caller = Caller(kind=CallerKind.PERSON, person_id="person_alpha", session_id="sess-1")
    bindings = FakeBindingStore()

    async def ask() -> HandOff:
        return await describe_consent(caller, challenge="c", bindings=bindings, apps=(APP,),
                                      in_a_unit=_in_a_unit, issuer=Asking())  # type: ignore[arg-type]

    assert (await ask()).outcome.status is OutcomeStatus.UNAVAILABLE and told == []
    bindings.people["person_alpha"] = ManagedPerson(
        "person_alpha", PersonLifecycle.ACTIVE, display_name=" ")
    assert (await ask()).redirect_to == "https://issuer.example/next" and told == [""]
