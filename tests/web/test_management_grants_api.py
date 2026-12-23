"""Web tests for the `management` operations «grant» and «retract»: whoever looks after a place
changes access there, and nobody reaches above what they hold, shuts a unit off from everyone, or
overwrites what they did not see."""

from __future__ import annotations

import asyncio
import functools
import logging
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any
from uuid import UUID, uuid4

import pytest

from nora.app.api import build_public_door, public_operations, public_routes
from nora.app.documents_service import room_label
from nora.documents import DocumentChangeAudience
from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    Statement,
    authored,
    derived_from,
)
from nora.domain.api import Caller, CallerKind, OperationAnswer
from nora.domain.authentication import SessionProof
from nora.domain.changes import decode_change, encode_change
from nora.domain.managed import (
    AccessQuestion,
    OperationJournalState,
    OperationRecord,
    Outcome,
    PersonLifecycle,
    Verdict,
    unavailable,
)
from nora.people import GrantOperations, ManagingChangeAudience, named_viewable_rooms
from nora.people.app.grant_operations import StatementAsked
from nora.people.app.managed import ManagedServices
from nora.people.app.management_reach import scope_of
from nora.people.app.session_operations import ManagementOperation
from nora.policy import load_policy
from nora.testing.managed import FakeBindingStore
from nora.testing.managed_registry import FakeIdentityRegistry, FakeLinkRequests
from nora.testing.statement_record import FakeStatementRecord
from tests.web.test_management_reach_api import (
    ADMINS,
    CHANNEL,
    FAMILY,
    GUILD,
    HALL,
    HOME,
    NORTH,
    ROSTER,
    SIDE,
    SOUTH,
    SPACE,
    UNKNOWN,
    WORK,
    World,
    _allow,
    _CountingGrants,
    _getter,
    _h,
    _seeded,
    ids_of,
    policy_text,
)

OPERATIONS = "/v1/management/operations"
NOTHING = "nothing"


class _Gate(FakeBindingStore):
    """Tells who asks for the gate every change to access takes, and can lose the journal."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: asyncio.Queue[None] = asyncio.Queue()
        self.journal_down = False

    def mutation(self) -> AbstractAsyncContextManager[None]:
        self.asked.put_nowait(None)
        return super().mutation()

    async def operation(self, operation_id: str) -> Any:
        if self.journal_down:
            raise RuntimeError(f"journal down for {operation_id}")
        return await super().operation(operation_id)


class _Grants(_CountingGrants):
    """The grant store whose writes alone can fail, or wait to be let through."""

    def __init__(self) -> None:
        super().__init__()
        self.writes_down = False
        self.let_through = asyncio.Event()
        self.let_through.set()

    async def rebuild(self, registry: Any, statements: Any) -> Outcome:
        await self.let_through.wait()
        return (unavailable("store-down") if self.writes_down
                else await super().rebuild(registry, statements))


class _Record(FakeStatementRecord):
    """Nora's record, whose next changes can be lost once they are journaled."""

    lose = 0

    async def change(self, **changed: Any) -> Outcome:
        if self.lose:
            self.lose -= 1
            raise RuntimeError("statement timeout")
        return await super().change(**changed)


@dataclass
class Desk:
    """One door over a seeded world, and the requests a manager makes at it."""

    world: World
    client: Any
    grants: GrantOperations
    rid: dict[ResourceAddress, str] = field(default_factory=dict)

    async def revision(self, person: str, subject: str, place: ResourceAddress) -> str:
        """What `person` reads as the revision of `subject` on `place`, as the web app does."""
        body = await _getter(self.client)(
            f"/v1/management/statements?resource={self.rid[place]}&limit=50", person)
        for item in (body["payload"] or {"items": []})["items"]:
            if (item["subject"] if subject == "anyone" else (
                    item["subject"] != "anyone" and item["subject"]["id"])) == subject:
                return str(item["revision"])
        return NOTHING

    async def post(self, person: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        response = await self.client.post(OPERATIONS, json=body, headers=_h(person))
        return response.status, await response.json()

    async def ask(
        self, person: str, kind: str, effect: str, subject: str, actions: str,
        place: ResourceAddress | str, *, revision: str | None = None, op: str | None = None,
        **more: Any,
    ) -> dict[str, Any]:
        if revision is None:
            revision = (NOTHING if isinstance(place, str)
                        else await self.revision(person, subject, place))
        _, body = await self.post(person, {
            "id": op or str(uuid4()), "kind": kind, "effect": effect, "subject": subject,
            "actions": actions.split(), "revision": revision,
            "resource": place if isinstance(place, str) else self.rid[place], **more})
        return body

    async def may(self, person: str | None, action: Action, place: ResourceAddress) -> Verdict:
        scope = scope_of(place)
        assert scope is not None
        result, = await self.world.authority.check_many((AccessQuestion(scope, person, action),))
        return result.verdict

    def loses(self, changes: int) -> None:
        assert isinstance(self.world.statements, _Record)
        self.world.statements.lose = changes

    async def submit(
        self, person: str, asked: StatementAsked,
    ) -> OperationAnswer[ManagementOperation]:
        """What the operation itself answers, past the door."""
        return await self.grants.submit(
            Caller(CallerKind.PERSON, person_id=person, session_id=f"sess-{person}"), asked)

    def stands(self, person: str, action: Action, place: ResourceAddress,
               effect: Effect = Effect.ALLOW) -> bool:
        return Statement(Identity(person), action, place, effect, authored()) \
            in self.world.statements.statements


def _said(body: dict[str, Any]) -> tuple[str, str | None]:
    payload = body["payload"]
    assert payload is None or payload["outcome"] == body["outcome"]
    return body["outcome"], None if payload is None else payload["reason"]


def _proved(world: World, person: str, *, second_factor: bool = True) -> None:
    token = f"token-{person}"
    world.sessions.by_token[token] = replace(
        world.sessions.by_token[token],
        proofs=(SessionProof(datetime.now(UTC), second_factor=second_factor),))
    if second_factor:
        world.sessions.second_factors.add(person)


@pytest.fixture
async def desk(aiohttp_client: Any, tmp_path: Path) -> Desk:
    world = await _seeded(tmp_path, bindings=_Gate(), grants=_Grants(), statements=_Record())
    await world.person("second", "Second")
    for person in (*ADMINS, "members", "second"):
        _proved(world, person)
    services = ManagedServices(
        world.bindings, world.statements, world.grants, world.topology,
        FakeIdentityRegistry(), FakeLinkRequests())
    world.authority = services.authority
    grants = GrantOperations(services=services, sessions=world.sessions)
    door = build_public_door(
        routes=public_routes(
            bindings=world.bindings, sessions=world.sessions, topology=world.topology,
            authority=world.authority, statement_reads=world.reads, statements=world.statements,
            roster_services=world.services, room_label=functools.partial(
                room_label, world.policy)),
        operations=public_operations(
            bindings=world.bindings, sessions=world.sessions, fresh_proof_seconds=300,
            grants=grants),
        metrics=world.metrics, bindings=world.bindings, sessions=world.sessions)
    client = await aiohttp_client(door)
    return Desk(world, client, grants, await ids_of(_getter(client)))


# --- what it does -------------------------------------------------------------


async def test_a_grant_and_its_retraction_take_effect_read_back_and_say_what_still_stands(
    desk: Desk,
) -> None:
    op = str(uuid4())
    given = await desk.ask("unitadmin", "grant", "allow", "bob", "view speak", NORTH, op=op)
    assert _said(given) == ("complete", None)
    assert await desk.may("bob", Action.SPEAK, NORTH) is Verdict.ALLOWED
    payload = given["payload"]
    assert payload == {
        "id": op, "kind": "grant", "subject": "bob", "outcome": "complete", "reason": None,
        "recorded_at": payload["recorded_at"], "still": None,
        "revision": await desk.revision("unitadmin", "bob", NORTH)}
    assert payload["recorded_at"] is not None
    response = await desk.client.get(f"{OPERATIONS}/{op}", headers=_h("unitadmin"))
    assert (await response.json())["payload"] == {**payload, "revision": None}
    others = await desk.client.get(f"{OPERATIONS}/{op}", headers=_h("wsadmin"))
    assert (await others.json())["outcome"] == "nothing_found"

    # The answer's revision is enough for the next change; anyone may speak in the hall.
    taken = await desk.ask("unitadmin", "retract", "allow", "bob", "view speak", NORTH,
                           revision=payload["revision"])
    assert _said(taken) == ("complete", None) and taken["payload"]["still"] == []
    assert taken["payload"]["revision"] == NOTHING
    assert await desk.may("bob", Action.VIEW, NORTH) is Verdict.DENIED


async def test_who_asked_is_recorded_with_what_they_changed(desk: Desk) -> None:
    await desk.ask("unitadmin", "grant", "allow", "bob", "view", SOUTH)
    await desk.ask("unitadmin", "grant", "allow", "ghost", "view", SOUTH)
    applied, refused = list(desk.world.bindings.operations.values())[-2:]
    assert (applied.kind, applied.actor, applied.outcome) == (
        "grant_access", "unitadmin", "complete")
    assert (refused.kind, refused.actor, refused.outcome) == (
        "grant_access", "unitadmin", "rejected")


async def test_taking_back_what_a_member_list_holds_says_it_still_stands_and_not_why(
    desk: Desk,
) -> None:
    body = await desk.ask("roomadmin", "retract", "allow", "bob", "view speak", HALL)
    assert _said(body) == ("complete", None)
    # View by the member list, speak by what anyone may do: both named alike.
    assert body["payload"]["still"] == ["speak", "view"]
    assert not desk.stands("bob", Action.VIEW, HALL)
    held = Statement(Identity("bob"), Action.VIEW, HALL, Effect.ALLOW, derived_from(ROSTER))
    assert held in desk.world.statements.statements
    shut = await desk.ask("roomadmin", "grant", "deny", "bob", "view speak", HALL)
    assert _said(shut) == ("complete", None) and shut["payload"]["still"] is None
    assert await desk.may("bob", Action.VIEW, HALL) is Verdict.DENIED


async def test_still_is_told_once_and_only_of_an_allow_that_was_taken_back(desk: Desk) -> None:
    # Speak never stood for bob himself, though anyone may: nothing was taken back.
    body = await desk.ask("roomadmin", "retract", "allow", "bob", "speak", HALL)
    assert _said(body) == ("complete", None) and body["payload"]["still"] is None
    # What a member list holds is named for somebody suspended too: it is theirs again after.
    await desk.world.bindings.set_lifecycle(
        person_id="bob", lifecycle=PersonLifecycle.SUSPENDED)
    op = str(uuid4())
    body = await desk.ask("roomadmin", "retract", "allow", "bob", "view speak", HALL, op=op)
    assert _said(body) == ("complete", None) and body["payload"]["still"] == ["speak", "view"]
    read = await desk.client.get(f"{OPERATIONS}/{op}", headers=_h("roomadmin"))
    assert (await read.json())["payload"] == {**body["payload"], "still": None, "revision": None}


async def test_closing_what_was_never_open_to_anyone_blocks_nobody(desk: Desk) -> None:
    grants = desk.world.grants
    assert isinstance(grants, _Grants)
    grants.writes_down = True  # so a block, once written, would stay
    for person, kind, effect, subject, action in (
            ("unitadmin", "retract", "allow", "anyone", "view"),
            ("unitadmin", "retract", "allow", "bob", "speak")):
        await desk.ask(person, kind, effect, subject, action, NORTH)
    assert await desk.world.statements.blocked_subjects() == frozenset()
    assert await desk.may("bob", Action.VIEW, NORTH) is Verdict.ALLOWED


async def test_a_place_is_opened_to_anyone_and_closed_again_and_never_denied_them(
    desk: Desk,
) -> None:
    assert await desk.may(None, Action.VIEW, NORTH) is Verdict.DENIED
    assert _said(await desk.ask("unitadmin", "grant", "allow", "anyone", "view", NORTH)) == (
        "complete", None)
    assert await desk.may(None, Action.VIEW, NORTH) is Verdict.ALLOWED
    closed = await desk.ask("unitadmin", "retract", "allow", "anyone", "view", NORTH)
    assert _said(closed) == ("complete", None) and closed["payload"]["still"] == []
    assert closed["payload"]["subject"] == "anyone"
    assert await desk.may(None, Action.VIEW, NORTH) is Verdict.DENIED
    for effect, actions, person in (
            ("deny", "view", "unitadmin"), ("allow", "direct", "unitadmin"),
            ("allow", "manage_members", "unitdelegate")):
        assert _said(await desk.ask(person, "grant", effect, "anyone", actions, FAMILY)) == (
            "rejected", "invalid_statement")


async def test_direct_is_written_only_on_the_primary_unit(desk: Desk) -> None:
    assert _said(await desk.ask("unitadmin", "grant", "allow", "bob", "direct", FAMILY)) == (
        "complete", None)
    assert _said(await desk.ask("unitadmin", "grant", "allow", "bob", "direct", NORTH)) == (
        "rejected", "invalid_statement")


async def test_a_person_who_lost_a_room_is_told_their_access_changed_and_nobody_else(
    desk: Desk,
) -> None:
    audience = DocumentChangeAudience(functools.partial(
        named_viewable_rooms, topology=desk.world.topology, authority=desk.world.authority))
    before = {who: await audience.reach(who) for who in ("bob", "viewer")}
    assert _said(await desk.ask("unitadmin", "retract", "allow", "bob", "view", NORTH)) == (
        "complete", None)
    after = {who: await audience.reach(who) for who in before}
    assert {who: after[who].lost_since(before[who]) for who in before} == {
        "bob": True, "viewer": False}


async def test_a_change_is_told_only_to_whoever_may_read_such_a_statement_there(
    desk: Desk,
) -> None:
    audience = ManagingChangeAudience(
        topology=desk.world.topology, authority=desk.world.authority)
    views = {who: await audience.reach(who) for who in (*ADMINS, "members", "viewer")}
    desk.world.sessions.second_factors.add("carol")

    async def told(person: str, subject: str, action: str, place: ResourceAddress) -> set[str]:
        desk.world.statements.told.clear()
        assert _said(await desk.ask(person, "grant", "allow", subject, action, place)) == (
            "complete", None)
        # Once when it is written and once when it is in force.
        first, second = desk.world.statements.told
        assert first == second and subject not in encode_change(first)
        assert decode_change(encode_change(first)) == first
        return {who for who, view in views.items() if view is not None and view.sees(first)}

    readers = {"wsadmin", "unitadmin", "unitdelegate"}
    assert await told("unitadmin", "bob", "speak", NORTH) == readers
    assert await told("roomadmin", "bob", "speak", HALL) == {*readers, "spaceadmin", "roomadmin"}
    assert await told("unitadmin", "bob", "direct", FAMILY) == {"wsadmin", "unitadmin"}
    assert await told("unitdelegate", "carol", "manage_members", FAMILY) == {
        "wsadmin", "unitdelegate"}


async def test_a_manager_who_loses_or_gains_a_place_is_told_at_the_next_check(desk: Desk) -> None:
    audience = ManagingChangeAudience(
        topology=desk.world.topology, authority=desk.world.authority)
    before = {who: await audience.reach(who) for who in ("unitadmin", "roomadmin", "viewer")}
    assert _said(await desk.ask(
        "unitdelegate", "retract", "allow", "unitadmin", "manage_grants", FAMILY)) == (
            "complete", None)
    after = {who: await audience.reach(who) for who in before}
    assert {who: (after[who].lost_since(before[who]), after[who].gained_since(before[who]))
            for who in before} == {
        "unitadmin": (True, False), "roomadmin": (False, False), "viewer": (False, False)}
    assert before["unitadmin"].gained_since(after["unitadmin"])
    desk.world.grants.down = True
    assert await audience.reach("viewer") is None


# --- who may ------------------------------------------------------------------


async def test_out_of_reach_not_theirs_to_change_and_not_there_are_one_answer(
    desk: Desk,
) -> None:
    _proved(desk.world, "viewer")
    before = set(desk.world.statements.statements)
    answers = [
        await desk.ask(person, kind, effect, "bob", actions, place, revision=NOTHING)
        for person, kind, effect, actions, place in (
            ("roomadmin", "grant", "allow", "view", SPACE),  # above their own
            ("roomadmin", "grant", "allow", "view", FAMILY),
            ("roomadmin", "grant", "allow", "view", UNKNOWN),
            ("roomadmin", "grant", "allow", "manage_members", HALL),  # no `delegate` there
            ("spaceadmin", "grant", "allow", "view", NORTH),  # beside their own
            ("unitdelegate", "grant", "allow", "view", NORTH),  # no `manage_grants` there
            ("members", "retract", "allow", "view", NORTH),
            ("viewer", "grant", "allow", "view", NORTH),
        )
    ]
    for body in answers:
        shown = {k: v for k, v in body["payload"].items()
                 if k not in ("id", "kind", "recorded_at")}
        assert shown == {"subject": "bob", "outcome": "denied", "reason": "not_allowed",
                         "still": None, "revision": None}
    assert desk.world.statements.statements == before


async def test_somebody_out_of_reach_is_nobody_and_a_member_or_a_holder_is_known(
    desk: Desk,
) -> None:
    world = desk.world
    await world.person("merged", "Merged")
    await world.add(_allow("merged", Action.VIEW, HALL))
    hall = scope_of(HALL)
    assert hall is not None
    await world.bindings.set_membership(person_id="bob", scope=hall, member=True, source="sync")
    await world.bindings.consolidate(survivor="bob", former="merged")
    # Carol stands on the unit, above the room; nobody is called ghost; merged became bob.
    for subject in ("carol", "ghost", "merged"):
        body = await desk.ask("roomadmin", "grant", "allow", subject, "view", HALL)
        assert _said(body) == ("rejected", "no_such_subject"), subject
        assert body["payload"]["revision"] is None
    await world.bindings.set_membership(
        person_id="carol", scope=hall, member=True, source="sync")
    for subject in ("carol", "bob"):
        assert _said(await desk.ask("roomadmin", "grant", "allow", subject, "speak", HALL)) == (
            "complete", None), subject


async def test_nobody_gives_denies_or_frees_themselves_a_management_action(desk: Desk) -> None:
    await desk.world.add(Statement(
        Identity("unitdelegate"), Action.MANAGE_GRANTS, FAMILY, Effect.DENY, authored()))
    before = set(desk.world.statements.statements)
    for kind, effect, action in (
            ("grant", "allow", "manage_members"), ("grant", "deny", "manage_members"),
            ("retract", "deny", "manage_grants")):
        assert _said(await desk.ask(
            "unitdelegate", kind, effect, "unitdelegate", action, FAMILY)) == (
                "denied", "own_management"), (kind, effect)
    assert desk.world.statements.statements == before
    # Somebody else who may delegate there does all three.
    assert _said(await desk.ask(
        "wsadmin", "retract", "deny", "unitdelegate", "manage_grants", FAMILY)) == (
            "complete", None)


async def test_a_management_action_goes_only_to_somebody_who_can_prove_themselves(
    desk: Desk,
) -> None:
    given = await desk.ask("unitdelegate", "grant", "allow", "carol", "manage_members", FAMILY)
    assert _said(given) == ("rejected", "subject_without_second_factor")
    desk.world.sessions.second_factors.add("carol")
    assert _said(await desk.ask(
        "unitdelegate", "grant", "allow", "carol", "manage_members", FAMILY)) == (
            "complete", None)
    desk.world.sessions.second_factors.discard("carol")
    assert _said(await desk.ask(
        "unitdelegate", "retract", "allow", "carol", "manage_members", FAMILY)) == (
            "complete", None)


async def test_lifting_a_deny_of_a_management_action_asks_the_same_of_its_subject(
    desk: Desk,
) -> None:
    await desk.world.add(
        _allow("carol", Action.MANAGE_MEMBERS, HOME),
        Statement(Identity("carol"), Action.MANAGE_MEMBERS, FAMILY, Effect.DENY, authored()))
    lift = functools.partial(
        desk.ask, "unitdelegate", "retract", "deny", "carol", "manage_members", FAMILY)
    assert _said(await lift()) == ("rejected", "subject_without_second_factor")
    assert await desk.may("carol", Action.MANAGE_MEMBERS, FAMILY) is Verdict.DENIED
    desk.world.sessions.second_factors.add("carol")
    assert _said(await lift()) == ("complete", None)
    assert await desk.may("carol", Action.MANAGE_MEMBERS, FAMILY) is Verdict.ALLOWED


async def test_nothing_is_done_for_a_session_that_has_ended(desk: Desk) -> None:
    asked = StatementAsked(
        uuid4(), "grant", Effect.ALLOW, Identity("bob"), frozenset({Action.VIEW}),
        desk.rid[SOUTH], NOTHING)
    journaled = len(desk.world.bindings.operations)
    desk.world.sessions.end("sess-unitadmin")  # after the door let the request in
    assert (await desk.submit("unitadmin", asked)).outcome.value == "unavailable"
    assert len(desk.world.bindings.operations) == journaled
    _proved(desk.world, "unitadmin")
    token = "token-unitadmin"  # noqa: S105 — synthetic test fixture
    desk.world.sessions.by_token[token] = replace(
        desk.world.sessions.by_token[token], active=True)
    assert (await desk.submit("unitadmin", asked)).outcome.value == "complete"


async def test_nothing_is_changed_on_a_place_that_is_gone_and_what_was_done_there_reads_the_same(
    desk: Desk,
) -> None:
    given = functools.partial(
        desk.ask, "spaceadmin", "grant", "allow", "bob", "view", SIDE, op=str(uuid4()),
        revision=NOTHING)
    first = await given()
    assert _said(first) == ("complete", None)
    desk.world.directory.channels[GUILD] = {CHANNEL: "hall"}  # reached still, as retired
    assert _said(await desk.ask("spaceadmin", "retract", "allow", "bob", "view", SIDE,
                                revision=first["payload"]["revision"])) == (
        "denied", "not_allowed")
    assert desk.stands("bob", Action.VIEW, SIDE)
    # Gone from the registry altogether, and the caller's second factor with it.
    path = desk.world.tmp / "without-the-space.toml"
    path.write_text(policy_text(other_unit=False, second_space=False).replace(
        f'guild = "{GUILD}"', 'guild = "900000000000000009"'))
    desk.world.topology._policy = load_policy(path)
    gone = scope_of(SIDE)
    assert gone is not None and await desk.world.topology.address_of(gone) is None
    for _ in range(2):
        assert (await given())["payload"] == {**first["payload"], "revision": None}
        desk.world.sessions.second_factors.discard("spaceadmin")


async def test_a_change_needs_fresh_proof(desk: Desk) -> None:
    body = {"id": str(uuid4()), "kind": "grant", "effect": "allow", "subject": "bob",
            "actions": ["speak"], "resource": desk.rid[NORTH], "revision": NOTHING}
    token = "token-unitadmin"  # noqa: S105 — synthetic test fixture
    session = desk.world.sessions.by_token[token]
    desk.world.sessions.by_token[token] = replace(session, proofs=(
        SessionProof(datetime(2026, 12, 1, tzinfo=UTC), second_factor=True),))
    for kind in ("grant", "retract"):
        assert await desk.post("unitadmin", {**body, "kind": kind}) == (
            403, {"error": "fresh_proof_required", "step": "second_factor"})
    contract = await (await desk.client.get("/v1/contract", headers=_h("bob"))).json()
    submit = contract["paths"][OPERATIONS]["post"]
    assert {"grant", "retract"} <= set(submit["x-nora-fresh-proof"])
    assert submit["x-nora-callers"] == ["person"]


@pytest.mark.parametrize("just_signed_in", [False, True])
async def test_somebody_without_a_second_factor_is_told_so_before_a_proof_is_asked_for(
    desk: Desk, just_signed_in: bool,
) -> None:
    sessions, token = desk.world.sessions, "token-unitadmin"
    sessions.second_factors.discard("unitadmin")
    sessions.by_token[token] = replace(sessions.by_token[token], proofs=(SessionProof(
        datetime.now(UTC) if just_signed_in else datetime(2026, 12, 1, tzinfo=UTC),
        second_factor=False),))
    op, journaled = str(uuid4()), len(desk.world.bindings.operations)
    refused = await desk.ask("unitadmin", "grant", "allow", "bob", "speak", NORTH, op=op)
    assert _said(refused) == ("denied", "no_second_factor")
    assert refused["payload"]["id"] == op and refused["payload"]["recorded_at"] is None
    # And when it is taken off just after the door had asked.
    late = await desk.submit("unitadmin", StatementAsked(
        UUID(op), "grant", Effect.ALLOW, Identity("bob"), frozenset({Action.SPEAK}),
        desk.rid[NORTH], NOTHING))
    assert late.payload is not None and late.payload.reason == "no_second_factor"
    assert len(desk.world.bindings.operations) == journaled
    _proved(desk.world, "unitadmin")  # the same id, once there is a proof to give
    assert _said(await desk.ask("unitadmin", "grant", "allow", "bob", "speak", NORTH, op=op)) == (
        "complete", None)


async def test_access_and_management_actions_are_never_written_together(desk: Desk) -> None:
    status, _ = await desk.post("wsadmin", {
        "id": str(uuid4()), "kind": "grant", "effect": "allow", "subject": "bob",
        "actions": ["speak", "delegate"], "resource": desk.rid[HOME], "revision": NOTHING})
    assert status == 400


# --- nobody is locked out -----------------------------------------------------


async def test_the_last_who_may_delegate_in_a_unit_cannot_be_taken_away(desk: Desk) -> None:
    async def leave(**more: Any) -> tuple[str, str | None]:
        return _said(await desk.ask("wsadmin", "retract", "allow", "wsadmin", "delegate", HOME,
                                    confirmed=True, **more))

    # The unit `family` has its own delegate; `work` has the workspace's alone.
    assert await leave() == ("rejected", "last_administrator")
    await desk.world.add(_allow("second", Action.DELEGATE, HOME))
    await desk.world.bindings.set_lifecycle(
        person_id="second", lifecycle=PersonLifecycle.SUSPENDED)
    assert await leave() == ("rejected", "last_administrator")
    await desk.world.bindings.set_lifecycle(person_id="second", lifecycle=PersonLifecycle.ACTIVE)
    denied_there = Statement(
        Identity("second"), Action.DELEGATE, WORK, Effect.DENY, authored())
    await desk.world.add(denied_there)
    assert await leave() == ("rejected", "last_administrator")
    # Shutting them out leaves it as empty as taking it back.
    assert _said(await desk.ask("second", "grant", "deny", "wsadmin", "delegate", HOME)) == (
        "rejected", "last_administrator")
    assert _said(await desk.ask("wsadmin", "retract", "deny", "second", "delegate", WORK)) == (
        "complete", None)
    assert await leave() == ("complete", None)
    assert await desk.may("wsadmin", Action.DELEGATE, WORK) is Verdict.DENIED


async def test_an_unfinished_removal_is_done_before_anybody_counts_who_is_left(
    desk: Desk,
) -> None:
    await desk.world.add(_allow("second", Action.DELEGATE, HOME))
    desk.loses(1)
    assert _said(await desk.ask("second", "retract", "allow", "wsadmin", "delegate", HOME)) == (
        "incomplete", None)
    assert desk.stands("wsadmin", Action.DELEGATE, HOME)
    leave = functools.partial(desk.ask, "second", "retract", "allow", "second", "delegate", HOME,
                              confirmed=True)
    desk.loses(9)  # who will be left cannot be told while the first is not recorded
    assert _said(await leave()) == ("unavailable", None)
    desk.loses(0)
    assert _said(await leave()) == ("rejected", "last_administrator")
    assert not desk.stands("wsadmin", Action.DELEGATE, HOME)
    assert await desk.may("second", Action.DELEGATE, WORK) is Verdict.ALLOWED


async def test_giving_up_ones_own_last_management_action_is_said_twice(desk: Desk) -> None:
    async def leave(person: str, action: str, place: ResourceAddress, **more: Any) -> Any:
        return _said(await desk.ask(person, "retract", "allow", person, action, place, **more))

    assert await leave("unitdelegate", "delegate", FAMILY) == (
        "rejected", "own_last_management_action")
    assert desk.stands("unitdelegate", Action.DELEGATE, FAMILY)
    assert await leave("unitdelegate", "delegate", FAMILY, confirmed=True) == ("complete", None)
    assert await desk.may("unitdelegate", Action.DELEGATE, FAMILY) is Verdict.DENIED
    # One of several is no last one.
    assert await leave("wsadmin", "manage_members", HOME) == ("complete", None)


async def test_who_gave_up_what_let_them_read_a_statement_gets_no_revision_of_it(
    desk: Desk,
) -> None:
    body = await desk.ask("unitdelegate", "retract", "allow", "unitdelegate", "delegate", FAMILY,
                          confirmed=True)
    assert _said(body) == ("complete", None) and body["payload"]["revision"] is None


# --- several at once, and again -----------------------------------------------


async def test_two_administrators_at_once_do_not_overwrite_each_other_unseen(desk: Desk) -> None:
    seen = await desk.revision("unitadmin", "bob", NORTH)
    assert seen == await desk.revision("wsadmin", "bob", NORTH)
    answers = await asyncio.gather(
        desk.ask("unitadmin", "grant", "deny", "bob", "speak", NORTH, revision=seen),
        desk.ask("wsadmin", "grant", "allow", "bob", "speak", NORTH, revision=seen))
    assert sorted(_said(a) for a in answers) == [
        ("complete", None), ("rejected", "stale_revision")]
    now = await desk.revision("unitadmin", "bob", NORTH)
    assert now != seen and {a["payload"]["revision"] for a in answers} == {now}
    assert (desk.stands("bob", Action.SPEAK, NORTH)
            is not desk.stands("bob", Action.SPEAK, NORTH, Effect.DENY))


async def test_an_unfinished_removal_is_not_undone_by_somebody_who_never_saw_it(
    desk: Desk,
) -> None:
    seen, op = await desk.revision("unitadmin", "bob", NORTH), str(uuid4())
    desk.loses(1)
    assert _said(await desk.ask("unitadmin", "retract", "allow", "bob", "view", NORTH, op=op)) == (
        "incomplete", None)
    again = functools.partial(
        desk.ask, "wsadmin", "grant", "allow", "bob", "view", NORTH, revision=seen)
    assert _said(await again()) == ("rejected", "stale_revision")
    read = await desk.client.get(f"{OPERATIONS}/{op}", headers=_h("unitadmin"))
    assert (await read.json())["payload"]["outcome"] == "complete"
    assert await desk.may("bob", Action.VIEW, NORTH) is Verdict.DENIED


async def test_a_roster_that_can_no_longer_be_recorded_holds_up_nobodys_change(
    desk: Desk,
) -> None:
    await desk.world.bindings.record_operation(OperationRecord(
        "op-roster", "sync_membership", OperationJournalState.PENDING,
        MappingProxyType({"record": "pending", "binding": "pending", "publish": "pending"}),
        snapshot=MappingProxyType({
            "kind": "sync_membership", "target_scope": {"kind": "room", "id": NORTH.key},
            "members": [], "complete": True, "collection": "", "observed_ms": 1,
            "service": "bridge", "sync_source": ROSTER})))
    assert _said(await desk.ask("unitadmin", "grant", "allow", "bob", "speak", NORTH)) == (
        "complete", None)
    left, = await desk.world.bindings.incomplete_operations()
    assert left.operation_id == "op-roster"


async def test_a_revision_tells_nothing_of_statements_the_reader_may_not_read(
    desk: Desk,
) -> None:
    seen = await desk.revision("unitadmin", "carol", FAMILY)
    whole = await desk.revision("wsadmin", "carol", FAMILY)
    await desk.world.add(_allow("carol", Action.MANAGE_MEMBERS, FAMILY))
    assert await desk.revision("unitadmin", "carol", FAMILY) == seen
    assert await desk.revision("wsadmin", "carol", FAMILY) != whole
    # Nor does the operation itself tell of it, by refusing or by what it answers.
    stale = await desk.ask(
        "unitadmin", "grant", "allow", "carol", "view", FAMILY, revision="unseen")
    assert _said(stale) == ("rejected", "stale_revision") and stale["payload"]["revision"] == seen
    given = await desk.ask("unitadmin", "grant", "allow", "carol", "view", FAMILY, revision=seen)
    assert _said(given) == ("complete", None)
    assert given["payload"]["revision"] == await desk.revision("unitadmin", "carol", FAMILY)
    # A page that shows some actions only names the revision of all that may be read.
    page = await _getter(desk.client)(
        f"/v1/management/subjects?within={desk.rid[FAMILY]}&action=manage_members&person=carol",
        "wsadmin")
    held, = page["payload"]["items"][0]["statements"]
    assert held["revision"] == await desk.revision("wsadmin", "carol", FAMILY)


async def test_an_action_lost_between_asking_and_effect_changes_nothing(desk: Desk) -> None:
    gate, grants = desk.world.bindings, desk.world.grants
    assert isinstance(gate, _Gate) and isinstance(grants, _Grants)
    await desk.world.add(_allow("unitadmin", Action.MANAGE_MEMBERS, FAMILY))
    seen = await desk.revision("unitadmin", "bob", SOUTH)
    while not gate.asked.empty():
        gate.asked.get_nowait()
    grants.let_through.clear()
    losing = asyncio.create_task(desk.ask(
        "unitdelegate", "retract", "allow", "unitadmin", "manage_grants", FAMILY))
    await asyncio.wait_for(gate.asked.get(), 10)  # it holds the gate, its publish waiting
    asking = asyncio.create_task(desk.ask(
        "unitadmin", "grant", "allow", "bob", "view", SOUTH, revision=seen))
    await asyncio.wait_for(gate.asked.get(), 10)
    grants.let_through.set()
    assert _said(await losing) == ("complete", None)
    assert _said(await asking) == ("denied", "not_allowed")
    assert not desk.stands("bob", Action.VIEW, SOUTH)


async def test_the_same_id_again_is_the_same_operation_and_another_actors_is_their_own(
    desk: Desk,
) -> None:
    op, first = str(uuid4()), await desk.revision("unitadmin", "bob", SOUTH)
    ask = functools.partial(desk.ask, op=op, revision=first)
    given = await ask("unitadmin", "grant", "allow", "bob", "view", SOUTH)
    assert _said(given) == ("complete", None)
    assert _said(await desk.ask("wsadmin", "retract", "allow", "bob", "view", SOUTH)) == (
        "complete", None)
    again = await ask("unitadmin", "grant", "allow", "bob", "view", SOUTH)
    assert again["payload"] == {**given["payload"], "revision": None}
    assert not desk.stands("bob", Action.VIEW, SOUTH)  # not done a second time
    for other in (
            ("retract", "allow", "bob", "view", SOUTH), ("grant", "deny", "bob", "view", SOUTH),
            ("grant", "allow", "alice", "view", SOUTH), ("grant", "allow", "bob", "speak", SOUTH),
            ("grant", "allow", "bob", "view", NORTH)):
        assert _said(await ask("unitadmin", *other)) == ("rejected", "operation_conflict"), other
    assert _said(await ask("wsadmin", "grant", "allow", "bob", "view", SOUTH)) == (
        "complete", None)
    assert desk.stands("bob", Action.VIEW, SOUTH)  # done, not read back as the other's
    _, ended = await desk.post(
        "unitadmin", {"id": op, "kind": "end_session", "subject": "sess-other"})
    assert _said(ended) == ("rejected", "operation_conflict")


async def test_a_refusal_is_final_for_its_id(desk: Desk) -> None:
    op = str(uuid4())
    ask = functools.partial(
        desk.ask, "unitdelegate", "retract", "allow", "unitdelegate", "delegate", FAMILY, op=op)
    assert _said(await ask()) == ("rejected", "own_last_management_action")
    assert _said(await ask(confirmed=True)) == ("rejected", "own_last_management_action")
    assert desk.stands("unitdelegate", Action.DELEGATE, FAMILY)


# --- when a store fails -------------------------------------------------------


async def test_a_publish_that_fails_half_way_is_incomplete_and_finished_by_nora(
    desk: Desk,
) -> None:
    grants = desk.world.grants
    assert isinstance(grants, _Grants)
    grants.writes_down, op = True, str(uuid4())
    body = await desk.ask("unitadmin", "retract", "allow", "bob", "view", NORTH, op=op)
    assert _said(body) == ("incomplete", None) and body["payload"]["still"] is None
    read = await desk.client.get(f"{OPERATIONS}/{op}", headers=_h("unitadmin"))
    assert (await read.json())["payload"]["outcome"] == "incomplete"
    # Taken from Nora's record and blocked until the grant store says the same: never allowed.
    assert not desk.stands("bob", Action.VIEW, NORTH)
    assert await desk.may("bob", Action.VIEW, NORTH) is Verdict.UNAVAILABLE
    grants.writes_down = False
    await desk.world.authority.reconcile()
    assert await desk.may("bob", Action.VIEW, NORTH) is Verdict.DENIED
    read = await desk.client.get(f"{OPERATIONS}/{op}", headers=_h("unitadmin"))
    assert (await read.json())["payload"]["outcome"] == "complete"


async def test_what_cannot_be_checked_is_unavailable_and_what_may_have_begun_uncertain(
    desk: Desk, caplog: pytest.LogCaptureFixture,
) -> None:
    gate, grants = desk.world.bindings, desk.world.grants
    assert isinstance(gate, _Gate)
    before = set(desk.world.statements.statements)
    seen = await desk.revision("unitadmin", "bob", NORTH)
    ask = functools.partial(
        desk.ask, "unitadmin", "grant", "allow", "bob", "speak", NORTH, revision=seen)
    journaled = len(gate.operations)
    grants.down = True
    assert _said(await ask()) == ("unavailable", None)
    grants.down, desk.world.statements.down = False, True
    assert _said(await ask()) == ("unavailable", None)
    desk.world.statements.down, gate.journal_down = False, True
    with caplog.at_level(logging.INFO):
        assert _said(await ask()) == ("uncertain", None)
    assert "journal down" not in caplog.text and "bob" not in caplog.text
    gate.journal_down = False
    assert len(gate.operations) == journaled and desk.world.statements.statements == before
    assert _said(await ask()) == ("complete", None)  # the positive control
