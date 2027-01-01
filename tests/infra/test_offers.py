"""An offer from the choice Nora puts to people to the intention their picks close: the real tool,
admission, observation store, matcher, member read and door on real Postgres. Each access rule of
a pick is broken once. Generated placeholders."""

from __future__ import annotations

import asyncio
import functools
import json
from collections.abc import AsyncIterator, Callable
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.relay import Relay
from nora.app.api import build_public_door
from nora.app.public_door import may_speak
from nora.conversation import SqlPicks, pick_operations_route
from nora.conversation.domain.picks import NewPick
from nora.domain.managed import CheckResult, Verdict
from nora.domain.models import PersonRef
from nora.infra.sql.cognitive_graph_schema import FORGET_REQUEST, INTENTION
from nora.infra.sql.cognitive_graph_schema import REGISTRY as GRAPH_ROW_REGISTRY
from nora.infra.sql.observations import SqlObservationStore
from nora.infra.sql.schema import PLATFORM_OBSERVATION
from nora.memory import (
    ActAuthority,
    OfferReads,
    SqlOfferHolders,
    act_pass,
    offers_route,
    threads_route,
)
from nora.memory.adapters.condition_matcher import SqlConditionMatcher
from nora.memory.adapters.tools.offers import _make_offer_create
from nora.memory.app.offers import Unsettled, _served
from nora.memory.domain.query_engine import REVISIONS_UNREAD, GraphReadResult, GraphStop
from nora.obs.metrics import Metrics
from nora.testing.managed import FakeBindingStore
from nora.testing.session_authority import FakeSessionAuthority
from tests.fakes import ANYBODY
from tests.infra.test_graph_threads import A, B, _Bindings, _Graph, _label, _scopes, _screen
from tests.infra.test_graph_threads import scenario as scenario
from tests.infra.test_graph_threads import world as world
from tests.infra.test_pass_leftovers import RegistrationScope, RuntimeRevisions, SqlItemRegistration
from tests.infra.test_retrieval_scope import OTHER_ROOM, ROOM, UNIT
from tests.web.outside_door import outside
from tests.web.test_intake_operations_v1 import _person

OPERATIONS = "/v1/intake/operations"
#: Somebody of another unit.
C = "generated-stranger-c"
TOKENS = {who: f"synthetic-offer-token-{n}" for n, who in enumerate((A, B, C))}
QUESTION, OPTIONS = "Where does the generated dinner go?", ["Harbour", "Garden"]


class Offers:
    def __init__(self, world: Any) -> None:
        self.world, scenario = world, world.scenario
        self.engine, self.now = scenario.engine, datetime.now(UTC)
        self.registration = SqlItemRegistration(
            RegistrationScope(scenario.policy, scenario.persons),
            RuntimeRevisions({}, scenario.policy, scenario.persons))
        self.picks = SqlPicks(self.engine, self.registration)
        self.access = IdentityAccess.for_files(scenario.persons, scenario.policy)
        self.mute = False
        #: The door while picks are taken, and while `[cards]` is off.
        self.client: Any = None
        self.off: Any = None
        self.routes: Any = ()

    def clock(self) -> datetime:
        return self.now

    async def check(self, **asked: Any) -> CheckResult:
        if self.mute:
            return CheckResult(Verdict.DENIED, "generated")
        return await self.access.check(**asked)

    async def former_persons(self, person: str) -> tuple[str, ...]:
        return await self.access.former_persons(person)

    @contextmanager
    def turn(self, room: str, *shown: str) -> Any:
        authority = ActAuthority(UNIT, room=room, pass_context=self.world.context(room))
        with act_pass(authority, shown=frozenset(shown)):
            yield

    async def put(self, people: list[str], *, room: str = ROOM, on: bool = True,
                  options: list[str] | None = OPTIONS, until: datetime | None = None,
                  matter: str | None = None, replaces: str | None = None,
                  ends: bool = True, question: str = QUESTION,
                  read: Callable[[], None] = lambda: None, said: str = "") -> dict:
        """Nora puts the choice to `people` about an open intention, by her own tool, once she
        was asked with `said` and has `read` something."""
        matter = matter or await self.world.intention(room, content="Plan the generated dinner")
        relay = Relay(sending=ANYBODY, policy=self.world.scenario.policy, access=self.access,
                      transport=lambda _platform: None,  # type: ignore[arg-type,return-value]
                      drafts=object() if on else None)
        tool = _make_offer_create(SimpleNamespace(
            metrics=Metrics(), intention_admission=self.world.services.admission,
            observations=SqlObservationStore(self.engine, registration=self.registration),
            relay=relay, conversation_id=room, message=SimpleNamespace(body=said),
            conversation_type="group", room=SimpleNamespace(platform="signal"),
            relay_requester=PersonRef(A, "A"), unit_for=lambda _platform, _room: UNIT,
            now_fn=self.clock))
        with self.turn(room, matter, *((replaces,) if replaces else ())):
            read()
            result: dict = await tool(
                intention=matter, question=question, options=options, people=people,
                replaces=replaces,
                until=(until or self.now + timedelta(days=1)).isoformat() if ends else None)
        return result

    async def ask(self, method: str, path: str, who: str = A, body: Any = None, *,
                  off: bool = False) -> tuple[int, Any]:
        resp = await (self.off if off else self.client).request(
            method, path, headers={"Authorization": f"Bearer {TOKENS[who]}",
                                   "Content-Type": "application/json"},
            data=None if body is None else json.dumps(body))
        return resp.status, await resp.json()

    async def listed(self, who: str = A) -> list[dict]:
        _, body = await self.ask("GET", f"/v1/graph/offers?unit={UNIT}", who)
        assert body["outcome"] == "ok", body
        items: list[dict] = body["payload"]["items"]
        return items

    async def threads(self, who: str = A) -> list[dict]:
        _, body = await self.ask("GET", f"/v1/graph/threads?unit={UNIT}", who)
        items: list[dict] = body["payload"]["items"]
        return items

    async def one(self, offer: str, who: str = A) -> Any:
        return (await self.ask("GET", f"/v1/graph/offers/{offer}", who))[1]

    async def pick(self, offer: str, option: str = "1", who: str = A, op: str | None = None) -> Any:
        return (await self.ask("POST", OPERATIONS, who, {
            "id": op or str(uuid4()), "kind": "pick", "subject": offer, "option": option}))[1]

    async def close(self) -> None:
        """One look of the condition matcher."""
        await SqlConditionMatcher(self.engine, self.world.scenario.graph).run_once()

    async def intention(self, key: str) -> Any:
        async with self.engine.connect() as conn:
            return (await conn.execute(
                sa.select(INTENTION).where(INTENTION.c.id == key))).mappings().one()

    async def items(self) -> list[Any]:
        o = PLATFORM_OBSERVATION.c
        async with self.engine.connect() as conn:
            return list((await conn.execute(sa.select(PLATFORM_OBSERVATION).where(
                o.source_kind == "offer", o.operation == "revise").order_by(o.id))).mappings())


@pytest.fixture
async def offers(world: Any, aiohttp_client: Any) -> AsyncIterator[Offers]:
    persons = world.scenario.persons
    world.scenario.persons = replace(
        persons, by_person={**persons.by_person, C: PersonRef(C, "C")})
    offers = Offers(world)
    graph = _Graph(world.scenario)
    bindings, sessions = FakeBindingStore(), FakeSessionAuthority()
    for who, token in TOKENS.items():
        await _person(bindings, sessions, who, token)
    graph.scopes[C] = replace(
        _scopes(), units=frozenset({"generated-other-unit"}), direct_units=frozenset())

    def door(*, taken: bool) -> Any:
        reads = OfferReads(
            graph=graph.engine, bindings=_Bindings(), viewer_access=graph.ask, screen=_screen(),
            holders=SqlOfferHolders(offers.engine), room_label=_label, clock=offers.clock,
            taken=taken, may_speak=functools.partial(may_speak, offers), read_timeout=60)
        routes = (offers_route(reads), threads_route(
            graph=graph.engine, bindings=_Bindings(), viewer_access=graph.ask,
            screen=_screen(), clock=offers.clock, offers=reads, read_timeout=60))
        if taken:
            offers.routes = routes
        return build_public_door(
            routes=routes,
            operations=(pick_operations_route(
                picks=offers.picks, access=offers, taken=taken, clock=offers.clock,
                see=lambda viewer, offer: reads.get_offer(viewer, offer_id=offer)),),
            metrics=Metrics(), bindings=bindings, sessions=sessions)

    offers.client = await aiohttp_client(door(taken=True))
    offers.off = await aiohttp_client(door(taken=False))
    yield offers


async def test_everyone_asked_picks_and_the_intention_ends_with_the_offer_as_its_witness(offers):
    made = await offers.put([A, B])
    assert made["status"] == "ok", made
    (offer,) = await offers.listed()
    assert offer["intention"] == made["intention"]
    assert (offer["question"], offer["state"], offer["mine"]) == (QUESTION, "open", None)
    assert [option["label"] for option in offer["options"]] == OPTIONS
    assert [person["id"] for person in offer["people"]] == [A, B]
    assert offer["room"]["name"] == "Friday crew"

    first = await offers.pick(offer["id"], "1")
    assert first["outcome"] == "complete" and first["payload"]["option"] == "1"
    await offers.close()
    assert (await offers.intention(made["intention"]))["state"] == "open"

    await offers.pick(offer["id"], "2", B)
    await offers.close()
    ended = await offers.intention(made["intention"])
    assert (ended["state"], ended["ending"]) == ("ended", "achieved")
    shown = (await offers.one(offer["id"]))["payload"]
    assert shown["state"] == "closed" and shown["mine"] == "1"
    assert [[p["id"] for p in option["people"]] for option in shown["options"]] == [[A], [B]]
    assert await offers.listed() == []


async def test_a_pick_is_the_persons_own_item_and_changing_it_keeps_the_first(offers):
    await offers.put([A, B])
    (offer,) = await offers.listed()
    op = str(uuid4())
    first = await offers.pick(offer["id"], "1", op=op)
    await offers.pick(offer["id"], "2")
    assert (await offers.one(offer["id"]))["payload"]["mine"] == "2"
    assert [(row["identities"], row["payload"]["label"], row["origin_room"])
            for row in await offers.items()] == [
        ([A], "Harbour", f"signal:{ROOM}"), ([A], "Garden", f"signal:{ROOM}")]

    assert (await offers.pick(offer["id"], "1", op=op))["payload"] == first["payload"]
    assert (await offers.pick(offer["id"], "2", op=op))["payload"]["reason"] == (
        "operation_conflict")
    assert len(await offers.items()) == 2
    _, back = await offers.ask("GET", f"{OPERATIONS}/{op}")
    assert (back["payload"]["subject"], back["payload"]["option"]) == (offer["id"], "1")
    assert (await offers.ask("GET", f"{OPERATIONS}/{op}", B))[1]["outcome"] == "nothing_found"


async def test_the_open_offer_stands_on_its_thread_until_it_closes(offers):
    await offers.put([A])
    (offer,) = await offers.listed()
    (thread,) = await offers.threads()
    assert thread["offer"] == offer and offer["can_pick"] is True
    assert offer["intention"] in [step["id"] for step in thread["next"]]
    detail = (await offers.ask("GET", f"/v1/graph/threads/{thread['id']}"))[1]["payload"]
    assert detail["offer"] == offer
    (theirs,) = await offers.threads(B)
    assert theirs["offer"]["id"] == offer["id"] and theirs["offer"]["can_pick"] is False

    await offers.pick(offer["id"], "1")
    await offers.close()
    assert (await offers.threads())[0]["offer"] is None


async def test_an_offer_without_an_end_stays_open_until_everyone_has_picked(offers):
    await offers.put([A], ends=False)
    offers.now += timedelta(days=60)
    (offer,) = await offers.listed()
    assert (offer["state"], offer["until"]) == ("open", None)
    assert (await offers.pick(offer["id"], "1"))["outcome"] == "complete"
    await offers.close()
    assert (await offers.one(offer["id"]))["payload"]["state"] == "closed"


async def test_an_invitation_asks_who_comes(offers):
    await offers.put([A, B], options=None)
    (offer,) = await offers.listed()
    assert offer["kind"] == "invitation"
    assert [option["id"] for option in offer["options"]] == ["going", "maybe", "no"]
    assert (await offers.pick(offer["id"], "maybe"))["outcome"] == "complete"
    assert (await offers.one(offer["id"]))["payload"]["mine"] == "maybe"


async def test_a_changed_offer_takes_the_place_of_the_one_before(offers):
    matter = await offers.world.intention(ROOM, content="Plan the generated dinner")
    before = await offers.put([A], matter=matter)
    (old,) = await offers.listed()
    after = await offers.put([A], matter=matter, options=["Garden", "Kitchen"],
                             replaces=before["intention"])
    assert after["status"] == "ok", after
    (new,) = await offers.listed()
    assert new["id"] != old["id"] and new["kind"] == "choice"
    shown = (await offers.one(old["id"]))["payload"]
    assert (shown["state"], shown["replacement"], shown["can_pick"]) == (
        "replaced", new["id"], False)
    assert (await offers.pick(old["id"], "1"))["payload"]["reason"] == "offer_closed"
    assert (await offers.pick(new["id"], "1"))["outcome"] == "complete"


async def test_somebody_the_offer_was_not_put_to_cannot_pick(offers):
    await offers.put([A])
    (offer,) = await offers.listed(B)
    assert offer["can_pick"] is False
    assert (await offers.pick(offer["id"], who=B))["payload"]["reason"] == "not_asked"
    assert await offers.items() == []


async def test_an_offer_in_a_room_the_caller_may_not_view_is_as_one_that_is_not_there(offers):
    await offers.put([B], room=OTHER_ROOM)
    (offer,) = await offers.listed(B)
    assert await offers.listed(A) == []
    assert (await offers.one(offer["id"]))["outcome"] == "nothing_found"
    theirs, none = await offers.pick(offer["id"]), await offers.pick("generated-no-offer")
    assert theirs["payload"]["reason"] == none["payload"]["reason"] == "no_such_offer"
    assert theirs["outcome"] == none["outcome"] == "rejected"
    assert await offers.items() == []


async def test_who_may_no_longer_speak_there_cannot_pick(offers):
    await offers.put([A])
    (offer,) = await offers.listed()
    offers.mute = True
    assert (await offers.one(offer["id"]))["payload"]["can_pick"] is False
    assert (await offers.pick(offer["id"]))["outcome"] == "denied"
    assert await offers.items() == []


async def test_a_pick_after_closing_changes_nothing(offers):
    await offers.put([A, B])
    (offer,) = await offers.listed()
    await offers.pick(offer["id"], "1")
    offers.now += timedelta(days=1)
    late = await offers.pick(offer["id"], "2")
    assert late["payload"]["reason"] == "offer_closed"
    shown = (await offers.one(offer["id"]))["payload"]
    assert (shown["state"], shown["mine"]) == ("closed", "1")


async def test_a_pick_after_everyone_answered_changes_nothing(offers):
    await offers.put([A])
    (offer,) = await offers.listed()
    await offers.pick(offer["id"], "1")
    await offers.close()
    assert (await offers.pick(offer["id"], "2"))["payload"]["reason"] == "offer_closed"
    assert (await offers.one(offer["id"]))["payload"]["mine"] == "1"


async def test_a_forgotten_matter_takes_no_pick_even_from_who_had_it_open(offers):
    made = await offers.put([A])
    (shown,) = await offers.listed()
    async with offers.engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_ROW_REGISTRY).values(
            id="forget-offer", unit=UNIT, kind="item", table_name="forget_request"))
        await conn.execute(sa.insert(FORGET_REQUEST).values(
            graph_id="forget-offer", unit=UNIT, author=A, delete_now=False,
            targets=[made["intention"]], asserted_at=offers.now))
    late = NewPick(UNIT, shown["id"], A, (A,), "1")
    assert await offers.picks.record(late, operation_id=uuid4(), now=offers.now) == "offer_closed"
    assert (await offers.pick(shown["id"]))["payload"]["reason"] == "no_such_offer"
    assert await offers.items() == [] and await offers.listed() == []


async def test_picks_made_at_once_all_count(offers):
    made = await offers.put([A, B])
    (offer,) = await offers.listed()
    answers = await asyncio.gather(
        offers.pick(offer["id"], "1"), offers.pick(offer["id"], "2", B),
        offers.pick(offer["id"], "1"), offers.pick(offer["id"], "2", B))
    assert [answer["outcome"] for answer in answers] == ["complete"] * 4
    shown = (await offers.one(offer["id"]))["payload"]
    assert [[p["id"] for p in option["people"]] for option in shown["options"]] == [[A], [B]]
    await offers.close()
    assert (await offers.intention(made["intention"]))["state"] == "ended"


async def test_an_option_the_offer_does_not_have_is_refused(offers):
    await offers.put([A])
    (offer,) = await offers.listed()
    assert (await offers.pick(offer["id"], "3"))["payload"]["reason"] == "no_such_option"


async def test_access_that_cannot_be_asked_is_unavailable(offers, monkeypatch):
    await offers.put([A])
    (offer,) = await offers.listed()

    async def _down(**_asked: Any) -> Any:
        raise ConnectionError("access unreachable")

    monkeypatch.setattr(offers, "check", _down)
    answer = await offers.pick(offer["id"])
    assert (answer["outcome"], answer["payload"]) == ("unavailable", None)
    for path in (f"/v1/graph/offers/{offer['id']}", f"/v1/graph/threads?unit={UNIT}"):
        body = (await offers.ask("GET", path))[1]
        assert (body["outcome"], body["payload"]) == ("unavailable", None)


@pytest.mark.parametrize("asked", [
    {"people": ["generated-stranger"]}, {"people": [A], "room": OTHER_ROOM},
    {"people": [A], "options": ["Harbour"]}, {"people": [A], "options": ["Harbour", "harbour "]},
    {"people": [A], "until": datetime(2020, 1, 1, tzinfo=UTC)}, {"people": []},
    {"people": [A], "matter": "intention:generated-none"},
], ids=["not a person", "not in the room", "one option", "the same option twice", "in the past",
        "nobody", "no such intention"])
async def test_the_tool_makes_no_offer_it_could_not_settle(offers, asked):
    result = await offers.put(**asked)
    assert result["status"] == "refused" and "No offer was made." in result["note"]
    assert await offers.listed(B) == []


async def test_the_tool_does_nothing_while_cards_are_off(offers):
    assert (await offers.put([A], on=False))["status"] == "unavailable"
    assert await offers.listed() == []


async def test_an_mcp_client_reads_the_offers_of_shared_rooms_and_picks_nothing(
    offers: Offers, aiohttp_client: Any,
) -> None:
    await offers.put([A, B])
    [shown] = await offers.listed()
    offer = shown["id"]
    client = await outside(aiohttp_client, A, routes=offers.routes, kinds=("intake.pick",))
    [told] = await client.items(f"/v1/graph/offers?unit={UNIT}")
    assert told == {key: value for key, value in shown.items() if key != "can_pick"}
    [thread] = await client.items(f"/v1/graph/threads?unit={UNIT}")
    assert thread["offer"]["id"] == offer and "can_pick" not in thread["offer"]
    assert (await client.submit("intake", "pick", subject=offer, option="1"))[0] == 404

    # The matter comes to rest on where somebody was: the offer goes with it.
    async with offers.engine.begin() as conn:
        await conn.execute(sa.update(INTENTION).where(
            INTENTION.c.id == shown["intention"]).values(exposure="location"))
    assert await client.items(f"/v1/graph/offers?unit={UNIT}") == []
    assert (await client.get(f"/v1/graph/offers/{offer}"))[1]["outcome"] == "nothing_found"


async def test_links_that_were_not_all_read_settle_nothing_however_many_there_are():
    class Read:
        async def edge_batch(self, *_asked):
            return GraphReadResult(
                "partial", (), GraphStop("edges", "edges"), REVISIONS_UNREAD), {}

        async def current(self, _ids):
            return GraphReadResult("ok")

    with pytest.raises(Unsettled):
        await _served(Read(), ("step",))
