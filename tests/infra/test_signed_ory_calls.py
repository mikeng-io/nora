"""Ory's clients behind a gateway that lets in only signed calls: what is signed is what is sent,
who signs, and what a call that cannot be signed or is not let in answers."""

from __future__ import annotations

import asyncio
import re
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from botocore.exceptions import EndpointConnectionError
from botocore.utils import ContainerMetadataFetcher

from nora.domain.managed import OutcomeStatus, Verdict
from nora.infra.aws import AwsSignInError, role_signer
from nora.infra.ory import (
    HydraClient,
    KetoClient,
    KratosClient,
    KratosProofClient,
    KratosProviderClient,
    KratosPublicClient,
    RelationTuple,
)
from tests.infra.signed_gateway import (
    Call,
    Signed,
    canonical_request,
    refusal,
    signature,
    signed_calls,
)
from tests.unit.s3_wire import SECRET, TOKEN, made_up_role
from tests.unit.test_bedrock_connection import logged

__all__ = ["logged"]

SESSION = "made-up-session+/="
ODD = "a/b c+d:e&f=g%2F~é"
ROW = RelationTuple("Room", ODD, "view", subject_id="é")


async def _nothing(_door: str, _rest: str, _call: Call) -> web.Response:
    return web.json_response({"error": {"code": 500}}, status=500)


@pytest.fixture
async def signed(monkeypatch, tmp_path) -> AsyncIterator[Signed]:
    async with (aiohttp.ClientSession() as http,
                signed_calls(monkeypatch, tmp_path, http, _nothing) as made):
        yield made


# ---- the stand-in's own arithmetic, against AWS's -----------------------------------------

_HOST = {"Host": "example.amazonaws.com", "X-Amz-Date": "20150830T123600Z"}
_FORM = {"Content-Type": "application/x-www-form-urlencoded", "Content-Length": "13",
         "X-Amz-Content-Sha256": "9095672bbd1f56dfc5b65f3e153adc8731a4a654192329106275f4c7b24d0b6e"}


@pytest.mark.parametrize(("call", "expected"), [
    (Call("GET", "/", _HOST), "5fa00fa31553b73ebf1942676e86291e8372ff2a2260956d9b8aae1d763fbf31"),
    (Call("GET", "/?Param-3=Value3&Param=Value2&%E1%88%B4=Value1", _HOST),
     "371d3713e185cc334048618a97f809c9ffe339c62934c032af5a0e595648fcac"),
    (Call("GET", "/example space/", _HOST),
     "652487583200325589f1fba4c7e578f72c47cb61beeca81406b39ddec1366741"),
    (Call("POST", "/", _HOST | _FORM, b"Param1=value1"),
     "d3875051da38690788ef43de4db0d8f280229d82040bfac253562e56c3f20e0b"),
], ids=["get-vanilla", "get-vanilla-query-order-encoded", "get-space-normalized",
        "post-x-www-form-urlencoded"])
def test_the_stand_in_agrees_with_awss_published_signatures(call, expected):
    # github.com/awslabs/aws-c-auth, tests/aws-signing-test-suite/v4, with the key AWS prints there.
    assert signature(
        call, sorted(name.lower() for name in call.headers), when="20150830T123600Z",
        scope="20150830/us-east-1/service",
        secret="wJalrXUtnFEMI" + "/K7MDENG+bPxRfiCY" + "EXAMPLEKEY") == expected


def test_the_stand_in_escapes_a_sent_path_once_more_as_the_gateway_says_it_does():
    # Quoted from an API Gateway's own refusal in github.com/envoyproxy/envoy/issues/16918.
    assert canonical_request(
        Call("GET", "/v1/documents%20settings", {}), ()).split("\n")[1] == (
            "/v1/documents%2520settings")


# ---- what is signed is what is sent --------------------------------------------------------

CALLS: dict[str, Callable[[Any, str], Awaitable[Any]]] = {
    "an identity made": lambda s, at: KratosClient(s, at).create_identity(
        external_id=ODD, traits={"display_name": "é"}),
    "an identity read": lambda s, at: KratosClient(s, at).get_by_external_id(ODD),
    "an identity changed": lambda s, at: KratosClient(s, at).activate(kratos_identity_id=ODD),
    "sessions listed": lambda s, at: KratosClient(s, at).list_sessions(
        kratos_identity_id="id", active=True),
    "sessions ended": lambda s, at: KratosClient(s, at).drop_sessions(kratos_identity_id="id"),
    "a session read": lambda s, at: KratosPublicClient(s, at).whoami(SESSION),
    "a code redeemed": lambda s, at: KratosPublicClient(s, at).complete_recovery_code(
        flow_id="f+/=&:~", code="123456"),
    "a sign-out": lambda s, at: KratosPublicClient(s, at).logout(SESSION),
    "a sign-in elsewhere begun": lambda s, at: KratosProviderClient(s, at, at).begin("discord"),
    "a sign-in elsewhere ended": lambda s, at: KratosProviderClient(s, at, at).answer(
        flow_id="f", code=ODD, state=ODD),
    "everybody's accounts": lambda s, at: KratosProviderClient(s, at, at).all_accounts(),
    "an account's holder": lambda s, at: KratosProviderClient(s, at, at).remove_stranger(
        "discord", ODD),
    "a person's proofs": lambda s, at: KratosProofClient(s, at, at).proofs(ODD),
    "a second factor removed": lambda s, at: KratosProofClient(s, at, at).remove_totp("id"),
    "a passkey asked for": lambda s, at: KratosProofClient(s, at, at).begin_sign_in(),
    "a passkey added": lambda s, at: KratosProofClient(s, at, at).add_passkey(SESSION, ODD, ODD),
    "rights checked": lambda s, at: KetoClient(s, at, at).batch_check([ROW]),
    "rights changed": lambda s, at: KetoClient(s, at, at).patch_tuples(inserts=[ROW]),
    "rights read": lambda s, at: KetoClient(s, at, at).all_tuples(),
    "a token read": lambda s, at: HydraClient(s, at).introspect(SESSION),
    "a person's client sign-ins": lambda s, at: HydraClient(s, at).client_sign_ins(subject=ODD),
    "a client sign-in ended": lambda s, at: HydraClient(s, at).end_client_sign_in(sign_in_id=ODD),
    "a client's request read": lambda s, at: HydraClient(s, at).consent_request(challenge=SESSION),
    "a client refused": lambda s, at: HydraClient(s, at).refuse_consent(challenge=SESSION),
}


@pytest.mark.parametrize("made", CALLS.values(), ids=CALLS)
async def test_the_gateway_lets_in_what_each_client_sends(signed, made):
    await made(signed.calls, f"{signed.base}/door")
    assert signed.gateway.refused == []
    [call] = signed.gateway.let_in
    assert call.target.startswith("/door/")
    assert "/ROLE1/" not in call.target and "Credential=ROLE1/" in call.headers["Authorization"]


async def test_a_query_is_sent_as_it_is_signed(signed):
    await CALLS["an account's holder"](signed.calls, f"{signed.base}/door")
    [call] = signed.gateway.let_in
    assert call.target == (
        "/door/admin/identities?credentials_identifier="
        "discord%3Aa%2Fb%20c%2Bd%3Ae%26f%3Dg%252F~%C3%A9&include_credential=oidc")


async def test_a_call_changed_on_its_way_is_not_let_in(signed):
    await CALLS["a code redeemed"](signed.calls, f"{signed.base}/door")
    await CALLS["a session read"](signed.calls, f"{signed.base}/door")
    redeemed, read = signed.gateway.let_in
    assert (refusal(redeemed), refusal(read)) == ("", "")
    for changed in (
        replace(redeemed, method="PUT"),
        replace(redeemed, target=redeemed.target.replace("recovery", "settings")),
        replace(redeemed, target=redeemed.target + "x"),
        replace(redeemed, target=redeemed.target + "&more=1"),
        replace(redeemed, body=redeemed.body.replace(b"123456", b"123457")),
        replace(read, headers={**read.headers, "X-Session-Token": "somebody-elses"}),
        replace(read, headers={**read.headers, "Host": "elsewhere.invalid"}),
    ):
        assert refusal(changed) == "the signature does not match", changed


async def _raw(seen: list[bytes], reader: Any, writer: Any) -> None:
    head = await reader.readuntil(b"\r\n\r\n")
    sized = re.search(rb"Content-Length: (\d+)", head)
    body = await reader.readexactly(int(sized[1])) if sized else b""
    # The library's own version and the encodings it can read are not Nora's words.
    seen.append(re.sub(rb"(Accept-Encoding|User-Agent): [^\r]*\r\n", b"", head) + body)
    writer.write(b"HTTP/1.1 500 no\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
    await writer.drain()
    writer.close()


async def test_without_the_setting_each_byte_is_as_it_was():
    seen: list[bytes] = []
    async with (await asyncio.start_server(lambda r, w: _raw(seen, r, w), "127.0.0.1", 0) as server,
                aiohttp.ClientSession() as http):
        at = f"127.0.0.1:{server.sockets[0].getsockname()[1]}"
        await KratosClient(http, f"http://{at}", api_key="k").get_by_external_id("a.b/c d+é")
        await KratosPublicClient(http, f"http://{at}").complete_recovery_code(
            flow_id="f+/=&:~x", code="1")
        await KratosProviderClient(http, f"http://{at}", f"http://{at}").remove_stranger(
            "discord", "1 +/2")
        await HydraClient(http, f"http://{at}").introspect("t+/=")
    start = f"HTTP/1.1\r\nHost: {at}\r\nAccept: application/json\r\n"
    assert [one.decode() for one in seen] == [
        f"GET /admin/identities/by/external/a%2Eb%2Fc%20d%2B%C3%A9 {start}"
        "Authorization: Bearer k\r\n\r\n",
        f"POST /self-service/recovery?flow=f%2B/%3D%26:~x {start}"
        "Content-Type: application/json\r\nContent-Length: 31\r\n\r\n"
        '{"method": "code", "code": "1"}',
        "GET /admin/identities?credentials_identifier=discord:1+%2B/2&include_credential=oidc "
        f"{start}\r\n",
        f"POST /admin/oauth2/introspect {start}Content-Length: 16\r\n"
        "Content-Type: application/x-www-form-urlencoded\r\n\r\ntoken=t%2B%2F%3D",
    ]


# ---- the role's keys -----------------------------------------------------------------------


@pytest.fixture
async def ending(monkeypatch, tmp_path) -> AsyncIterator[Signed]:
    """The first keys end within the ten minutes in which AWS's library renews before it signs."""
    monkeypatch.setattr(ContainerMetadataFetcher, "SLEEP_TIME", 0)
    async with (aiohttp.ClientSession() as http, signed_calls(
            monkeypatch, tmp_path, http, _nothing, first_keys_last=60.0) as made):
        yield made


async def test_a_way_to_sign_in_that_gives_no_keys_is_refused_at_the_start(monkeypatch, tmp_path):
    made_up_role(monkeypatch, tmp_path)
    monkeypatch.delenv("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI")
    monkeypatch.setenv("AWS_ROLE_ARN", "arn:aws:iam::000000000000:role/made-up")
    monkeypatch.setenv("AWS_WEB_IDENTITY_TOKEN_FILE", str(tmp_path / "no-such-token"))
    with pytest.raises(AwsSignInError, match="could not sign in") as refused:
        await role_signer("ap-southeast-1", "execute-api")
    assert "no-such-token" not in str(refused.value)


async def test_new_keys_are_waited_for_while_everything_else_goes_on(ending):
    loop, asked, answer = asyncio.get_running_loop(), asyncio.Event(), threading.Event()
    role = ending.aws._role

    def _slow(request: Any) -> Any:
        loop.call_soon_threadsafe(asked.set)
        assert answer.wait(10), "nothing else went on while new keys were asked for"
        return role(request)

    ending.aws._role = _slow
    reading = asyncio.ensure_future(CALLS["a session read"](ending.calls, f"{ending.base}/door"))
    try:
        await asyncio.wait_for(asked.wait(), 10)
    finally:
        answer.set()
    await reading
    [call] = ending.gateway.let_in
    assert "Credential=ROLE3/" in call.headers["Authorization"]


async def test_a_role_that_does_not_answer_in_time_is_unavailable_and_nothing_is_sent(ending):
    answer = threading.Event()
    ending.aws._role = lambda _request: answer.wait(10)
    try:
        outcome, session = await KratosPublicClient(
            ending.calls, f"{ending.base}/door", timeout_seconds=0.2).whoami(SESSION)
    finally:
        answer.set()
    assert (outcome.status, session) == (OutcomeStatus.UNAVAILABLE, None)
    assert (ending.gateway.let_in, ending.gateway.refused) == ([], [])


async def test_a_role_taken_away_is_unavailable_until_it_is_back(ending):
    role = ending.aws._role
    keto = KetoClient(ending.calls, f"{ending.base}/door", f"{ending.base}/door")

    def _away(request: Any) -> Any:
        raise EndpointConnectionError(endpoint_url=request.url)

    ending.aws._role = _away
    [checked] = await keto.batch_check([ROW])
    assert (checked.verdict, checked.detail) == (
        Verdict.UNAVAILABLE, "transport:OryTransportError")
    assert ending.gateway.let_in == []

    ending.aws._role = role
    await keto.batch_check([ROW])
    assert len(ending.gateway.let_in) == 1


# ---- what comes back -----------------------------------------------------------------------


async def test_a_refusal_of_the_gateway_is_not_kratoss_word_on_a_person(signed):
    kratos = KratosPublicClient(signed.calls, f"{signed.base}/door")
    admin = KratosClient(signed.calls, f"{signed.base}/door")

    async def _answers(status: int, body: dict[str, Any]) -> tuple[OutcomeStatus, OutcomeStatus]:
        async def _behind(_door: str, _rest: str, _call: Call) -> web.Response:
            return web.json_response(body, status=status)

        signed.gateway.behind = _behind
        outcome, _ = await kratos.whoami(SESSION)
        return outcome.status, (await admin.get_by_external_id("somebody"))[0].status

    assert await _answers(403, {"error": {"code": 403}}) == (
        OutcomeStatus.DENIED, OutcomeStatus.UNAVAILABLE)
    assert await _answers(404, {"error": {"code": 404}}) == (
        OutcomeStatus.UNAVAILABLE, OutcomeStatus.DENIED)
    for status, words in ((403, "Forbidden"), (404, "Not Found")):
        assert await _answers(status, {"message": words}) == (
            OutcomeStatus.UNAVAILABLE, OutcomeStatus.UNAVAILABLE)


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
async def test_a_redirect_takes_no_signed_call_elsewhere(signed, status):
    async def _elsewhere(_door: str, rest: str, _call: Call) -> web.Response:
        return web.Response(status=status, headers={"Location": f"{signed.base}/elsewhere{rest}"})

    signed.gateway.behind = _elsewhere
    outcome, _ = await KratosPublicClient(signed.calls, f"{signed.base}/door").whoami(SESSION)
    assert (outcome.status, outcome.detail) == (OutcomeStatus.UNAVAILABLE, f"redirect:{status}")
    assert signed.gateway.doors() == {"door"} and len(signed.gateway.let_in) == 1


async def test_no_log_or_answer_shows_a_credential(ending, logged):
    out, role = logged("DEBUG"), ending.aws._role

    def _broken(_request: Any) -> Any:
        raise RuntimeError("the role's keys cannot be read")

    ending.aws._role = _broken
    said = [repr(ending.calls)]
    said.append(repr(await CALLS["a session read"](ending.calls, f"{ending.base}/door")))
    ending.aws._role = role
    said += [repr(await made(ending.calls, f"{ending.base}/door")) for made in CALLS.values()]
    shown = out.getvalue() + "".join(said)
    assert "Refreshing temporary credentials failed" in shown and "OryTransportError" in shown
    signatures = [call.headers["Authorization"].rpartition("=")[2]
                  for call in ending.gateway.let_in]
    assert len(signatures) >= len(CALLS)
    for secret in (SECRET, TOKEN, SESSION, *signatures):
        assert secret not in shown
