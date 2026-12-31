"""Web tests for client sign-ins on the public door: what their token may do, the
`client-sign-ins` collection and ending one. The issuer is Hydra's admin client over a server
that keeps consents as Hydra answers them; the integration tests ask the real one."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import aiohttp
import pytest
from aiohttp import web

from nora.app.api import build_public_door, public_operations, public_routes
from nora.domain.authentication import PersonSession
from nora.domain.changes import ChangeFeed, management_notice
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    PersonLifecycle,
)
from nora.infra.ory import HydraClient
from nora.infra.ory.hydra import APPROVAL_MARK
from nora.obs.metrics import Metrics
from nora.people import OwnChangeAudience
from nora.people.app import client_sign_in
from nora.people.domain.audit_kinds import CLIENT_USED
from nora.testing.managed import FakeBindingStore
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from nora.web.v1 import ChangeHub, ChangesRoute, ChangeTimings
from tests.fakes import ManualClock
from tests.web.test_mcp_door_v1 import WORDS, Small

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
PORTAL = "https://portal.example"
NORA = "https://nora.example"
SIGN_INS = "/v1/management/client-sign-ins"
SESSIONS = "/v1/management/sessions"
OPERATIONS = "/v1/management/operations"
STREAMS = ChangeTimings(keepalive=1000.0, decide=1.0, check=30.0, check_timeout=5.0, life=1000.0,
                        per_person=2, total=3, slow_bound=3)
ALICE, BOB = "synthetic-session-alice", "synthetic-session-bob"


class HydraAnswers:
    """Hydra's admin answers over the consents it holds; each has one token, `ory_at_<id>`."""

    def __init__(self) -> None:
        self.consents: list[dict[str, Any]] = []
        self.audience = NORA
        self.page_size = 100
        self.down = False
        self.answers_everybody = False
        self.keeps_ended = False
        self.down_after_end = False
        self.ends: list[dict[str, str]] = []
        self.lists = 0

    def approve(self, sign_in: str, subject: str, *, kinds: Any = "all",
                name: str = "nora command line", at: str = "2026-12-20T10:00:00.123456789Z",
                ended: int = 0, client_class: str = "command_line", mark: Any = None) -> str:
        approval = ({"sign_in": sign_in, "name": name, "ended": ended, "kinds": kinds,
                     "client_class": client_class}
                    if mark is None else mark)
        self.consents.append({
            "consent_request_id": sign_in, "handled_at": at,
            "session": {"access_token": {APPROVAL_MARK: approval}},
            "consent_request": {"subject": subject, "client": {
                "client_id": f"client-{sign_in}", "client_name": "renamed since"}}})
        return f"ory_at_{sign_in}"

    async def answer(self, request: web.Request) -> web.Response:
        if self.down:
            return web.json_response({"error": "down"}, status=503)
        if request.path == "/admin/oauth2/introspect":
            token = (await request.post())["token"]
            held = next((c for c in self.consents
                         if f"ory_at_{c['consent_request_id']}" == token), None)
            if held is None:
                return web.json_response({"active": False})
            return web.json_response({
                "active": True, "token_use": "access_token", "iat": 1000, "exp": 4600,
                "sub": held["consent_request"]["subject"], "aud": [self.audience],
                "client_id": held["consent_request"]["client"]["client_id"],
                "ext": held["session"]["access_token"]})
        if request.method == "DELETE":
            self.ends.append(dict(request.query))
            self.down = self.down_after_end
            if not self.keeps_ended:
                self.consents = [
                    c for c in self.consents
                    if c["consent_request_id"] != request.query.get("consent_request_id")]
            return web.Response(status=204)
        self.lists += 1
        held_by = [c for c in self.consents
                   if self.answers_everybody
                   or c["consent_request"]["subject"] == request.query["subject"]]
        start = int(request.query.get("page_token", "0"))
        end = start + self.page_size
        following = (f'<{request.path}?page_token={end}>; rel="next"'
                     if end < len(held_by) else f'<{request.path}>; rel="first"')
        return web.json_response(held_by[start:end], headers={"Link": following})


class _World:
    def __init__(self, client: Any, hydra: HydraAnswers, bindings: FakeBindingStore,
                 sessions: FakeSessionAuthority, hub: ChangeHub, clock: ManualClock) -> None:
        self.client, self.hydra = client, hydra
        self.bindings, self.sessions = bindings, sessions
        self.hub, self.clock = hub, clock

    async def get(self, path: str, token: str) -> tuple[int, dict[str, Any]]:
        async with self.client.get(path, headers={"Authorization": f"Bearer {token}"}) as resp:
            return resp.status, await resp.json()

    async def submit(self, token: str, kind: str, **fields: str) -> tuple[int, dict[str, Any]]:
        async with self.client.post(
                OPERATIONS, headers={"Authorization": f"Bearer {token}"},
                json={"id": str(uuid4()), "kind": kind, **fields}) as resp:
            return resp.status, await resp.json()

    async def end(self, token: str, subject: str) -> tuple[int, dict[str, Any]]:
        return await self.submit(token, "end_session", subject=subject)


async def _nothing() -> None:
    return None


@pytest.fixture
def also_served() -> tuple[Any, ...]:
    """Operations the door serves beside those of `management`."""
    return ()


@pytest.fixture
async def world(aiohttp_client: Any, aiohttp_server: Any, also_served: tuple[Any, ...]) -> Any:
    hydra, bindings, sessions = HydraAnswers(), FakeBindingStore(), FakeSessionAuthority()
    for person, token in (("alice", ALICE), ("bob", BOB)):
        await bindings.register(
            person=ManagedPerson(person, PersonLifecycle.ACTIVE, display_name=person),
            account=ManagedAccount(
                account_id=f"acct-{person}", person_id=person, platform="signal",
                identifiers=frozenset({Identifier("signal", "uuid", f"sig-{person}")}),
                state=AccountState.BOUND))
        sessions.mint(token, PersonSession(
            f"sess-{person}", person, NOW, NOW + timedelta(hours=24), ("code",)))
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", hydra.answer)
    server = await aiohttp_server(app)
    clock, statements = ManualClock(), FakeStatementRecord()
    hub = ChangeHub({ChangeFeed.OWN: OwnChangeAudience()}, STREAMS, clock)
    hub.listening(True)
    async with aiohttp.ClientSession() as http:
        issuer = HydraClient(http, str(server.make_url("")).rstrip("/"))
        door = build_public_door(
            routes=public_routes(bindings=bindings, sessions=sessions, issuer=issuer),
            operations=(*public_operations(
                bindings=bindings, sessions=sessions, statements=statements,
                fresh_proof_seconds=300, issuer=issuer), *also_served),
            metrics=Metrics(), bindings=bindings, sessions=sessions, portal_origin=PORTAL,
            issuer=issuer, issuer_url=NORA, resource_url=NORA, fresh_proof_seconds=300,
            statements=statements,
            changes=ChangesRoute(hub=hub, start=_nothing, stop=_nothing))
        yield _World(await aiohttp_client(door), hydra, bindings, sessions, hub, clock)


async def test_a_person_lists_only_their_own_client_sign_ins_oldest_first(world: _World) -> None:
    world.hydra.approve("later", "alice", at="2026-12-20T11:00:00Z", kinds=["b.b", "a.a"],
                        name="Nora <official>")
    world.hydra.approve("first", "alice")
    world.hydra.approve("bobs", "bob")
    status, body = await world.get(SIGN_INS, ALICE)
    assert (status, body["outcome"]) == (200, "ok")
    page = body["payload"]
    assert (page["order"], page["complete"], page["next_cursor"]) == ("approved_at,id", True, None)
    assert page["items"] == [
        {"id": "first", "claimed_name": "nora command line", "kinds": None, "current": False,
         "approved_at": "2026-12-20T10:00:00.123456Z", "last_used_at": None},
        {"id": "later", "claimed_name": "Nora <official>", "kinds": ["a.a", "b.b"],
         "current": False, "approved_at": "2026-12-20T11:00:00Z", "last_used_at": None}]
    assert (await world.get(f"{SIGN_INS}/later", ALICE))[1]["payload"] == page["items"][1]


async def test_the_contract_closes_a_sign_ins_kinds_to_those_the_door_serves(
    world: _World,
) -> None:
    _, contract = await world.get("/v1/contract", ALICE)
    item = contract["components"]["schemas"]["ClientSignInItem"]["properties"]["kinds"]
    served = contract["paths"][OPERATIONS]["post"]["x-nora-operation-kinds"]
    assert {"end_session", "turn_off_recognition"} <= set(served)
    assert item["anyOf"][0]["items"] == {
        "type": "string", "enum": sorted(f"management.{kind}" for kind in served)}


async def test_somebody_elses_client_sign_in_answers_as_one_that_does_not_exist(
    world: _World,
) -> None:
    world.hydra.approve("bobs", "bob")
    reads, ends = [], []
    for target in ("bobs", "invented"):
        status, body = await world.get(f"{SIGN_INS}/{target}", ALICE)
        reads.append((status, body["outcome"], body["payload"], body["from"]))
        status, body = await world.end(ALICE, target)
        ends.append((status, body["outcome"], body["payload"]["reason"]))
    assert reads[0] == reads[1] and reads[0][:3] == (200, "nothing_found", None)
    assert ends[0] == ends[1] == (200, "rejected", "no_such_session")
    assert world.hydra.ends == []


async def test_an_answer_holding_somebody_elses_consent_is_unavailable(world: _World) -> None:
    world.hydra.approve("bobs", "bob")
    world.hydra.answers_everybody = True
    assert (await world.get(SIGN_INS, ALICE))[1]["outcome"] == "unavailable"


async def test_a_list_longer_than_one_page_of_the_issuers_is_whole(world: _World) -> None:
    world.hydra.page_size = 2
    names = [f"s{n}" for n in range(5)]
    for name in names:
        world.hydra.approve(name, "alice")
    _, body = await world.get(SIGN_INS, ALICE)
    assert [item["id"] for item in body["payload"]["items"]] == names


async def test_a_consent_nora_did_not_record_is_no_client_sign_in_and_one_misread_is_unavailable(
    world: _World,
) -> None:
    token = world.hydra.approve("foreign", "alice", mark=True)
    _, body = await world.get(SIGN_INS, ALICE)
    assert body["outcome"] == "ok" and body["payload"]["items"] == []
    assert (await world.get(SIGN_INS, token))[0] == 401
    world.hydra.approve("another", "alice", mark={
        "sign_in": "not-this-one", "name": "", "ended": 0, "kinds": "all",
        "client_class": "command_line"})
    assert (await world.get(SIGN_INS, ALICE))[0] == 503


async def test_a_client_sign_in_reads_as_the_person_and_ends_itself(world: _World) -> None:
    token = world.hydra.approve("mine", "alice")
    world.hydra.approve("bobs", "bob")
    _, listed = await world.get(SIGN_INS, token)
    assert [(i["id"], i["current"]) for i in listed["payload"]["items"]] == [("mine", True)]
    _, sessions = await world.get(SESSIONS, token)
    assert [i["id"] for i in sessions["payload"]["items"]] == ["sess-alice"]
    assert (await world.end(token, "mine"))[1]["outcome"] == "complete"
    assert (await world.get(SESSIONS, token))[0] == 401


async def test_ending_one_leaves_the_others_and_refuses_its_token_next(world: _World) -> None:
    ended, kept = world.hydra.approve("one", "alice"), world.hydra.approve("two", "alice")
    status, body = await world.end(ALICE, "one")
    assert (status, body["outcome"], body["payload"]["subject"]) == (200, "complete", "one")
    assert world.hydra.ends == [{"consent_request_id": "one"}]
    assert (await world.get(SESSIONS, ended))[0] == 401
    assert (await world.get(SESSIONS, kept))[0] == 200
    assert (await world.get(f"{SIGN_INS}/one", ALICE))[1]["outcome"] == "nothing_found"


@pytest.mark.parametrize("fault", ["keeps_ended", "down_after_end"])
async def test_an_end_that_does_not_read_back_is_uncertain(world: _World, fault: str) -> None:
    world.hydra.approve("one", "alice")
    setattr(world.hydra, fault, True)
    status, body = await world.end(ALICE, "one")
    assert (status, body["outcome"]) == (503, "uncertain")
    assert len(world.hydra.ends) == 1


async def test_without_the_issuer_only_client_sign_ins_are_unavailable(world: _World) -> None:
    token = world.hydra.approve("one", "alice")
    world.hydra.down = True
    assert (await world.get(SESSIONS, token))[0] == 503
    assert (await world.get(SIGN_INS, ALICE))[1]["outcome"] == "unavailable"
    assert (await world.end(ALICE, "one"))[1]["outcome"] == "unavailable"
    assert world.hydra.ends == [] and world.bindings.operations == {}
    assert (await world.get(SESSIONS, ALICE))[0] == 200
    assert (await world.end(ALICE, "sess-alice"))[1]["outcome"] == "complete"


async def test_a_token_of_another_nora_or_of_someone_suspended_is_not_signed_in(
    world: _World,
) -> None:
    token = world.hydra.approve("one", "alice")
    world.hydra.audience = "https://another-nora.example"
    assert (await world.get(SESSIONS, token))[0] == 401
    world.hydra.audience = NORA
    assert (await world.get(SESSIONS, token))[0] == 200
    await world.bindings.set_lifecycle(person_id="alice", lifecycle=PersonLifecycle.SUSPENDED)
    assert (await world.get(SESSIONS, token))[0] == 401


async def test_a_client_submits_only_the_kinds_its_approval_names(world: _World) -> None:
    world.hydra.approve("target", "alice")
    limited = world.hydra.approve("limited", "alice", kinds=["intake.message"])
    assert await world.end(limited, "target") == (403, {"error": "forbidden"})
    assert (await world.end(limited, "limited"))[0] == 403
    assert world.hydra.ends == [] and world.bindings.operations == {}
    assert (await world.get(SIGN_INS, limited))[0] == 200  # reading is not a kind
    named = world.hydra.approve("named", "alice", kinds=["management.end_session"])
    assert (await world.end(named, "target"))[1]["outcome"] == "complete"


@pytest.mark.parametrize("mark", [
    {"kinds": None}, {"kinds": [1]}, {"sign_in": ""}, {"sign_in": None}, {"name": None},
    {"ended": None}, {"ended": "0"}, {"ended": False},
    {"client_class": None}, {"client_class": "browser"}, {"client_class": ["mcp"]},
    {"client_class": "mcp"},  # which never has every kind of the person's
])
async def test_an_approval_that_does_not_say_all_of_what_was_approved_lets_nobody_in(
    world: _World, mark: dict[str, Any],
) -> None:
    whole = {"sign_in": "one", "name": "n", "ended": 0, "kinds": "all",
             "client_class": "command_line"}
    assert (await world.get(SESSIONS, world.hydra.approve("one", "alice", mark=whole)))[0] == 200
    world.hydra.consents.clear()
    token = world.hydra.approve("one", "alice", mark={**whole, **mark})
    assert (await world.get(SESSIONS, token))[0] == 401
    world.hydra.consents.clear()
    old = {name: said for name, said in whole.items() if name != "client_class"}
    assert (await world.get(SESSIONS, world.hydra.approve("one", "alice", mark=old)))[0] == 401


async def test_an_mcp_clients_token_reaches_nothing_that_is_not_opened_to_it(
    world: _World,
) -> None:
    _, contract = await world.get("/v1/contract", ALICE)
    token = world.hydra.approve("model", "alice", kinds=["management.end_session"],
                                client_class="mcp")
    paths = [path for path, methods in contract["paths"].items()
             if "get" in methods and path != "/v1/contract"]
    assert {SIGN_INS, SESSIONS, "/v1/changes"} <= set(paths)
    # Even what it may read of itself names none of that, though its grant says a kind of it.
    status, own = await world.get("/v1/contract", token)
    assert (status, list(own["paths"])) == (200, ["/v1/contract"])
    for path in paths:
        assert await world.get(path.replace("{", "").replace("}", ""), token) == (
            404, {"error": "not_found"}), path
    assert await world.end(token, "model") == (404, {"error": "not_found"})
    assert world.hydra.ends == []
    # The person sees it among theirs and ends it, and then it is nobody.
    assert [i["id"] for i in (await world.get(SIGN_INS, ALICE))[1]["payload"]["items"]] == ["model"]
    assert (await world.end(ALICE, "model"))[1]["outcome"] == "complete"
    assert (await world.get(SESSIONS, token))[0] == 401


@pytest.mark.parametrize("also_served", [(Small().operations(),)])
async def test_what_an_mcp_client_does_is_in_the_audit_log_with_the_sign_in_it_came_through(
    world: _World, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Through the running door, which also takes the coordinates out of what it answers."""
    token = world.hydra.approve("model", "alice", kinds=["graph.do"], client_class="mcp")
    kept: list[Any] = []
    monkeypatch.setattr(client_sign_in, "happened", lambda kind, **how: kept.append((kind, how)))
    notes = []
    for who in (token, ALICE):  # Her own session is no client.
        async with world.client.post(
                "/v1/graph/operations", headers={"Authorization": f"Bearer {who}"},
                json={"id": str(uuid4()), "kind": "do"}) as resp:
            notes.append((await resp.json())["payload"]["note"])
    assert notes == ["at [location withheld] now", WORDS]
    assert kept == [(CLIENT_USED, {
        "actor": "person", "person": "alice", "target": "graph.do", "through": "model",
        "status": "success", "reason": None})]


async def _suspended_and_back(world: _World) -> None:
    for lifecycle in (PersonLifecycle.SUSPENDED, PersonLifecycle.ACTIVE):
        await world.bindings.set_lifecycle(person_id="alice", lifecycle=lifecycle)


async def _account_unlinked(world: _World) -> None:
    account = Identifier("signal", "uuid", "sig-alice")
    assert (await world.bindings.revoke_binding(account=account)).status.value == "complete"


@pytest.mark.parametrize("ending", [_suspended_and_back, _account_unlinked])
async def test_what_nora_ended_is_refused_and_not_listed_though_the_issuer_still_holds_it(
    world: _World, ending: Any,
) -> None:
    old, bobs = world.hydra.approve("old", "alice"), world.hydra.approve("bobs", "bob")
    assert (await world.get(SESSIONS, old))[0] == 200
    await ending(world)
    assert (await world.get(SESSIONS, old))[0] == 401
    assert (await world.get(SESSIONS, bobs))[0] == 200
    new = world.hydra.approve("new", "alice", ended=1)
    assert (await world.get(SESSIONS, new))[0] == 200
    _, body = await world.get(SIGN_INS, ALICE)
    assert [item["id"] for item in body["payload"]["items"]] == ["new"]
    assert (await world.end(ALICE, "old"))[1]["outcome"] == "rejected"
    assert world.hydra.ends == []


async def test_a_token_of_an_identity_merged_into_another_is_not_signed_in(world: _World) -> None:
    token = world.hydra.approve("one", "alice")
    await world.bindings.consolidate(survivor="bob", former="alice")
    assert (await world.get(SESSIONS, token))[0] == 401


async def test_a_client_ended_while_it_asks_is_told_nothing(world: _World) -> None:
    token = world.hydra.approve("one", "alice")
    original = world.sessions.list_sessions

    async def ended_first(*, external_id: str) -> Any:
        await world.bindings.end_client_sign_ins("alice")
        return await original(external_id=external_id)

    world.sessions.list_sessions = ended_first  # type: ignore[method-assign]
    assert (await world.get(SESSIONS, token))[1]["outcome"] == "unavailable"


async def test_a_client_asks_the_issuer_once_for_its_persons_sign_ins(world: _World) -> None:
    assert (await world.get(SIGN_INS, world.hydra.approve("one", "alice")))[0] == 200
    assert world.hydra.lists == 1


async def test_only_an_ending_that_read_back_is_told_to_the_persons_pages(world: _World) -> None:
    world.hydra.approve("one", "alice")
    world.hydra.keeps_ended = True
    await world.end(ALICE, "one")
    assert world.bindings.announced == []
    world.hydra.keeps_ended = False
    assert (await world.end(ALICE, "one"))[1]["outcome"] == "complete"
    assert world.bindings.announced == ["alice"]


async def test_a_stream_opened_with_a_clients_token_closes_once_nora_ended_it(
    world: _World,
) -> None:
    async def opened(token: str) -> Any:
        resp = await world.client.get(
            "/v1/changes", headers={"Authorization": f"Bearer {token}"})
        assert resp.status == 200
        return resp

    async def told(stream: Any) -> bytes:
        world.hub.received(management_notice("client-sign-ins", person="alice"))
        await world.clock.advance_to(world.clock.time() + STREAMS.decide)
        return bytes(await asyncio.wait_for(stream.content.readuntil(b"\n\n"), 5))

    clients, own = await opened(world.hydra.approve("one", "alice")), await opened(ALICE)
    await world.clock.advance_to(STREAMS.check)
    assert b"client-sign-ins" in await told(clients)  # a check it passes leaves it open
    await own.content.readuntil(b"\n\n")
    await world.bindings.end_client_sign_ins("alice")  # the issuer still holds it
    await world.clock.advance_to(world.clock.time() + STREAMS.check)
    assert await asyncio.wait_for(clients.content.read(), 5) == b""
    assert b"client-sign-ins" in await told(own)
    own.close()


async def test_a_kind_needing_fresh_proof_is_refused_to_a_client_that_may_submit_it(
    world: _World,
) -> None:
    token = world.hydra.approve("one", "alice", kinds=["management.turn_on_recognition"])
    status, body = await world.submit(token, "turn_on_recognition")
    assert (status, body["error"]) == (403, "fresh_proof_required")


async def test_a_list_whose_asker_was_ended_meanwhile_is_withheld(world: _World) -> None:
    world.hydra.approve("one", "alice")
    original = world.sessions.list_sessions

    async def ended_first(*, external_id: str) -> Any:
        world.sessions.end("sess-alice")
        return await original(external_id=external_id)

    world.sessions.list_sessions = ended_first  # type: ignore[method-assign]
    assert (await world.get(SIGN_INS, ALICE))[1]["outcome"] == "unavailable"


async def test_a_door_without_an_issuer_has_no_client_sign_ins_to_tell_of(
    aiohttp_client: Any, world: _World,
) -> None:
    door = build_public_door(
        routes=public_routes(bindings=world.bindings, sessions=world.sessions),
        metrics=Metrics(), bindings=world.bindings, sessions=world.sessions,
        portal_origin=PORTAL)
    token = world.hydra.approve("one", "alice")
    off = _World(await aiohttp_client(door), world.hydra, world.bindings, world.sessions,
                 world.hub, world.clock)
    assert (await off.get(SIGN_INS, ALICE))[1]["outcome"] == "unavailable"
    assert (await off.get(SESSIONS, token))[0] == 401
    assert (await off.get("/.well-known/oauth-protected-resource", ALICE))[0] == 404
