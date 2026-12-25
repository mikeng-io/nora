"""Web tests for the `management` operations «grant» and «retract»: whoever looks after a place
changes access there, and nobody reaches above what they hold, shuts a unit off from everyone, or
overwrites what they did not see."""

from __future__ import annotations

import asyncio
import functools
import logging
from dataclasses import replace
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any
from uuid import UUID, uuid4

import pytest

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
from nora.domain.api import OperationOutcome
from nora.domain.authentication import HeldProof, SessionProof
from nora.domain.changes import decode_change, encode_change
from nora.domain.managed import (
    OperationJournalState,
    OperationRecord,
    PersonLifecycle,
    Verdict,
    unavailable,
)
from nora.domain.management import Scope, ScopeKind
from nora.people import ManagedChangeAudience, named_viewable_rooms
from nora.people.app import grant_operations
from nora.people.app.grant_operations import StatementAsked
from nora.people.app.management_reach import scope_of
from nora.people.app.session_operations import journal_id
from nora.policy import load_policy
from tests.web.management_desk import (
    NOTHING,
    OPERATIONS,
    Desk,
    Gate,
    Grants,
    proved,
    said,
)
from tests.web.management_desk import desk as desk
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
    _allow,
    _getter,
    _h,
    policy_text,
)

# --- what it does -------------------------------------------------------------


async def test_a_grant_and_its_retraction_take_effect_read_back_and_say_what_still_stands(
    desk: Desk,
) -> None:
    op = str(uuid4())
    given = await desk.ask("unitadmin", "grant", "allow", "bob", "view speak", NORTH, op=op)
    assert said(given) == ("complete", None)
    assert await desk.may("bob", Action.SPEAK, NORTH) is Verdict.ALLOWED
    payload = given["payload"]
    assert payload == {
        "id": op, "kind": "grant", "subject": "bob", "outcome": "complete", "reason": None,
        "recorded_at": payload["recorded_at"], "still": None,
        "link": None, "state": None, "code": None, "until": None, "proofs": None,
        "revision": await desk.revision("unitadmin", "bob", NORTH)}
    assert payload["recorded_at"] is not None
    response = await desk.client.get(f"{OPERATIONS}/{op}", headers=_h("unitadmin"))
    assert (await response.json())["payload"] == {**payload, "revision": None}
    others = await desk.client.get(f"{OPERATIONS}/{op}", headers=_h("wsadmin"))
    assert (await others.json())["outcome"] == "nothing_found"

    # The answer's revision is enough for the next change; anyone may speak in the hall.
    taken = await desk.ask("unitadmin", "retract", "allow", "bob", "view speak", NORTH,
                           revision=payload["revision"])
    assert said(taken) == ("complete", None) and taken["payload"]["still"] == []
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
    assert said(body) == ("complete", None)
    # View by the member list, speak by what anyone may do: both named alike.
    assert body["payload"]["still"] == ["speak", "view"]
    assert not desk.stands("bob", Action.VIEW, HALL)
    held = Statement(Identity("bob"), Action.VIEW, HALL, Effect.ALLOW, derived_from(ROSTER))
    assert held in desk.world.statements.statements
    shut = await desk.ask("roomadmin", "grant", "deny", "bob", "view speak", HALL)
    assert said(shut) == ("complete", None) and shut["payload"]["still"] is None
    assert await desk.may("bob", Action.VIEW, HALL) is Verdict.DENIED


async def test_still_is_told_once_and_only_of_an_allow_that_was_taken_back(desk: Desk) -> None:
    # Speak never stood for bob himself, though anyone may: nothing was taken back.
    body = await desk.ask("roomadmin", "retract", "allow", "bob", "speak", HALL)
    assert said(body) == ("complete", None) and body["payload"]["still"] is None
    # What a member list holds is named for somebody suspended too: it is theirs again after.
    await desk.world.bindings.set_lifecycle(
        person_id="bob", lifecycle=PersonLifecycle.SUSPENDED)
    op = str(uuid4())
    body = await desk.ask("roomadmin", "retract", "allow", "bob", "view speak", HALL, op=op)
    assert said(body) == ("complete", None) and body["payload"]["still"] == ["speak", "view"]
    read = await desk.client.get(f"{OPERATIONS}/{op}", headers=_h("roomadmin"))
    assert (await read.json())["payload"] == {**body["payload"], "still": None, "revision": None}


async def test_closing_what_was_never_open_to_anyone_blocks_nobody(desk: Desk) -> None:
    grants = desk.world.grants
    assert isinstance(grants, Grants)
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
    assert said(await desk.ask("unitadmin", "grant", "allow", "anyone", "view", NORTH)) == (
        "complete", None)
    assert await desk.may(None, Action.VIEW, NORTH) is Verdict.ALLOWED
    closed = await desk.ask("unitadmin", "retract", "allow", "anyone", "view", NORTH)
    assert said(closed) == ("complete", None) and closed["payload"]["still"] == []
    assert closed["payload"]["subject"] == "anyone"
    assert await desk.may(None, Action.VIEW, NORTH) is Verdict.DENIED
    for effect, actions, person in (
            ("deny", "view", "unitadmin"), ("allow", "direct", "unitadmin"),
            ("allow", "manage_members", "unitdelegate")):
        assert said(await desk.ask(person, "grant", effect, "anyone", actions, FAMILY)) == (
            "rejected", "invalid_statement")


async def test_direct_is_written_only_on_the_primary_unit(desk: Desk) -> None:
    assert said(await desk.ask("unitadmin", "grant", "allow", "bob", "direct", FAMILY)) == (
        "complete", None)
    assert said(await desk.ask("unitadmin", "grant", "allow", "bob", "direct", NORTH)) == (
        "rejected", "invalid_statement")


async def test_a_person_who_lost_a_room_is_told_their_access_changed_and_nobody_else(
    desk: Desk,
) -> None:
    audience = DocumentChangeAudience(functools.partial(
        named_viewable_rooms, topology=desk.world.topology, authority=desk.world.authority))
    before = {who: await audience.reach(who) for who in ("bob", "viewer")}
    assert said(await desk.ask("unitadmin", "retract", "allow", "bob", "view", NORTH)) == (
        "complete", None)
    after = {who: await audience.reach(who) for who in before}
    assert {who: after[who].lost_since(before[who]) for who in before} == {
        "bob": True, "viewer": False}


async def test_a_change_is_told_only_to_whoever_may_read_such_a_statement_there(
    desk: Desk,
) -> None:
    audience = ManagedChangeAudience(
        topology=desk.world.topology, authority=desk.world.authority)
    views = {who: await audience.reach(who) for who in (*ADMINS, "members", "viewer")}
    await desk.world.add(_allow("carol", Action.MANAGE_MEMBERS, HOME))
    desk.world.sessions.strong["carol"] = frozenset({"passkey"})

    async def told(person: str, subject: str, action: str, place: ResourceAddress) -> set[str]:
        desk.world.statements.told.clear()
        assert said(await desk.ask(person, "grant", "allow", subject, action, place)) == (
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
    audience = ManagedChangeAudience(
        topology=desk.world.topology, authority=desk.world.authority)
    before = {who: await audience.reach(who) for who in ("unitadmin", "roomadmin", "viewer")}
    assert said(await desk.ask(
        "unitdelegate", "retract", "allow", "unitadmin", "manage_grants", FAMILY)) == (
            "complete", None)
    after = {who: await audience.reach(who) for who in before}
    assert {who: (after[who].lost_since(before[who]), after[who].gained_since(before[who]))
            for who in before} == {
        "unitadmin": (True, True), "roomadmin": (False, False), "viewer": (False, False)}
    assert before["unitadmin"].gained_since(after["unitadmin"])
    desk.world.grants.down = True
    assert await audience.reach("viewer") is None


# --- who may ------------------------------------------------------------------


async def test_out_of_reach_not_theirs_to_change_and_not_there_are_one_answer(
    desk: Desk,
) -> None:
    proved(desk.world, "viewer")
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
                         "still": None, "revision": None,
                         "link": None, "state": None, "code": None, "until": None,
                         "proofs": None}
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
        assert said(body) == ("rejected", "no_such_subject"), subject
        assert body["payload"]["revision"] is None
    await world.bindings.set_membership(
        person_id="carol", scope=hall, member=True, source="sync")
    for subject in ("carol", "bob"):
        assert said(await desk.ask("roomadmin", "grant", "allow", subject, "speak", HALL)) == (
            "complete", None), subject


async def test_nobody_gives_denies_or_frees_themselves_a_management_action(desk: Desk) -> None:
    await desk.world.add(Statement(
        Identity("unitdelegate"), Action.MANAGE_GRANTS, FAMILY, Effect.DENY, authored()))
    before = set(desk.world.statements.statements)
    for kind, effect, action in (
            ("grant", "allow", "manage_members"), ("grant", "deny", "manage_members"),
            ("retract", "deny", "manage_grants")):
        assert said(await desk.ask(
            "unitdelegate", kind, effect, "unitdelegate", action, FAMILY)) == (
                "denied", "own_management"), (kind, effect)
    assert desk.world.statements.statements == before
    # Somebody else who may delegate there does all three.
    assert said(await desk.ask(
        "wsadmin", "retract", "deny", "unitdelegate", "manage_grants", FAMILY)) == (
            "complete", None)


async def test_a_management_action_goes_only_to_somebody_who_can_prove_themselves(
    desk: Desk,
) -> None:
    given = await desk.ask("unitdelegate", "grant", "allow", "carol", "manage_members", FAMILY)
    assert said(given) == ("rejected", "subject_without_second_factor")
    proved(desk.world, "carol")
    assert said(await desk.ask(
        "unitdelegate", "grant", "allow", "carol", "manage_members", FAMILY,
        their_proofs=["key-carol"])) == ("complete", None)
    desk.world.sessions.strong.pop("carol", None)
    assert said(await desk.ask(
        "unitdelegate", "retract", "allow", "carol", "manage_members", FAMILY)) == (
            "complete", None)


def _lent(desk: Desk, person: str = "carol", name: str = "key-lent") -> None:
    """A passkey somebody added in the name of `person`, from a phone they had lent."""
    desk.world.proofs.hold(HeldProof(name, "passkey", None, datetime.now(UTC), holder=person))


def _keys(desk: Desk, person: str = "carol") -> list[str]:
    return [proof.id for proof in desk.world.proofs.by_holder[person]]


async def _makes_carol(desk: Desk, *theirs: str, **more: Any) -> dict[str, Any]:
    return await desk.ask("unitdelegate", "grant", "allow", "carol", "manage_members", FAMILY,
                          **({"their_proofs": list(theirs)} if theirs else {}), **more)


async def test_before_a_first_management_action_what_is_not_theirs_is_named_and_goes(
    desk: Desk,
) -> None:
    proved(desk.world, "carol")
    _lent(desk)
    recorded = len(desk.world.bindings.operations)
    for theirs in ((), ("key-nobody-has",)):
        asked = await _makes_carol(desk, *theirs)
        assert said(asked) == ("rejected", "subject_proofs_unconfirmed")
        named = asked["payload"]["proofs"]
        assert [(p["id"], p["kind"]) for p in named] == [
            ("key-carol", "passkey"), ("key-lent", "passkey")]
        assert all(set(p) == {"id", "kind", "added_at"} for p in named)  # and not her word for it
    assert _keys(desk) == ["key-carol", "key-lent"]
    assert len(desk.world.bindings.operations) == recorded
    assert not desk.stands("carol", Action.MANAGE_MEMBERS, FAMILY)

    given = await _makes_carol(desk, "key-carol")

    assert said(given) == ("complete", None) and given["payload"]["proofs"] is None
    assert _keys(desk) == ["key-carol"]
    # One of her sessions may have been opened with it.
    assert not desk.world.sessions.by_token["token-carol"].active
    assert await desk.may("carol", Action.MANAGE_MEMBERS, FAMILY) is Verdict.ALLOWED


async def test_whoever_manages_already_is_not_asked_again_and_keeps_every_proof(
    desk: Desk,
) -> None:
    proved(desk.world, "carol")
    assert said(await _makes_carol(desk, "key-carol")) == ("complete", None)
    _lent(desk, name="key-of-her-own")
    more = await desk.ask("unitdelegate", "grant", "allow", "carol", "manage_grants", FAMILY,
                          their_proofs=["key-carol"])
    assert said(more) == ("complete", None)
    assert _keys(desk) == ["key-carol", "key-of-her-own"]


async def test_nothing_is_given_until_the_others_are_gone_and_every_sign_in_has_ended(
    desk: Desk, monkeypatch: pytest.MonkeyPatch,
) -> None:
    proved(desk.world, "carol")
    _lent(desk)
    proofs = desk.world.proofs
    proofs.down = True
    assert said(await _makes_carol(desk, "key-carol")) == ("unavailable", None)
    proofs.down = False
    with monkeypatch.context() as broken:
        async def lost(*_: str) -> Any:
            return unavailable("lost")
        broken.setattr(proofs, "remove", lost)
        assert said(await _makes_carol(desk, "key-carol")) == ("unavailable", None)
    # Also where nothing is left to remove: the sessions of what is gone have to end all the same.
    desk.registry.away = True
    for _ in range(2):
        assert said(await _makes_carol(desk, "key-carol")) == ("unavailable", None)
        assert _keys(desk) == ["key-carol"]
    assert not desk.stands("carol", Action.MANAGE_MEMBERS, FAMILY)
    desk.registry.away = False
    assert said(await _makes_carol(desk, "key-carol")) == ("complete", None)
    assert not desk.world.sessions.by_token["token-carol"].active
    assert await desk.world.bindings.client_sign_ins_ended("carol") == 1


async def test_who_signs_in_with_the_lent_one_while_it_is_removed_is_signed_out_too(
    desk: Desk, monkeypatch: pytest.MonkeyPatch,
) -> None:
    proved(desk.world, "carol")
    _lent(desk)
    sessions, whole = desk.world.sessions, desk.world.proofs.remove

    async def meanwhile(*which: str) -> Any:
        sessions.mint("borrower", replace(
            sessions.by_token["token-carol"], session_id="sess-borrower"))
        return await whole(*which)

    monkeypatch.setattr(desk.world.proofs, "remove", meanwhile)
    assert said(await _makes_carol(desk, "key-carol")) == ("complete", None)
    assert not sessions.by_token["borrower"].active


async def test_a_change_of_the_persons_own_that_does_not_end_keeps_nobody_waiting_for_long(
    desk: Desk, monkeypatch: pytest.MonkeyPatch,
) -> None:
    proved(desk.world, "carol")
    _lent(desk)
    monkeypatch.setattr(grant_operations, "_FIRST_SECONDS", 0.05)
    async with desk.world.bindings.person_lock("carol"):
        answered = await asyncio.wait_for(_makes_carol(desk, "key-carol"), timeout=5)
    assert said(answered) == ("unavailable", None)
    assert _keys(desk) == ["key-carol", "key-lent"]
    assert not desk.stands("carol", Action.MANAGE_MEMBERS, FAMILY)


async def test_only_a_first_management_action_removes_anything(desk: Desk) -> None:
    proved(desk.world, "carol")
    _lent(desk)
    for person, effect, action, place in (
            ("unitadmin", "allow", "speak", NORTH), ("unitdelegate", "deny", "delegate", FAMILY)):
        assert said(await desk.ask(person, "grant", effect, "carol", action, place,
                                   their_proofs=["key-carol"])) == ("complete", None)
    assert _keys(desk) == ["key-carol", "key-lent"]
    assert desk.world.sessions.by_token["token-carol"].active


async def test_what_was_removed_is_recorded_with_who_had_it_removed(desk: Desk) -> None:
    proved(desk.world, "carol")
    _lent(desk)
    await _makes_carol(desk, "key-carol")
    removed, = (record for record in desk.world.bindings.operations.values()
                if record.kind == "remove_unconfirmed_proofs")
    assert (removed.actor, dict(removed.snapshot)) == (
        "unitdelegate", {"subject": "carol", "proofs": ["key-lent"]})


async def test_the_same_request_again_removes_nothing_that_was_added_since(desk: Desk) -> None:
    proved(desk.world, "carol")
    op = str(uuid4())
    revision = await desk.revision("unitdelegate", "carol", FAMILY)
    assert said(await _makes_carol(desk, "key-carol", op=op, revision=revision)) == (
        "complete", None)
    assert said(await desk.ask(
        "unitdelegate", "retract", "allow", "carol", "manage_members", FAMILY)) == (
            "complete", None)
    _lent(desk, name="key-new")
    assert said(await _makes_carol(desk, "key-carol", op=op, revision=revision)) == (
        "complete", None)
    assert _keys(desk) == ["key-carol", "key-new"]


async def test_lifting_a_deny_of_a_management_action_asks_the_same_of_its_subject(
    desk: Desk,
) -> None:
    await desk.world.add(
        _allow("carol", Action.MANAGE_MEMBERS, HOME),
        Statement(Identity("carol"), Action.MANAGE_MEMBERS, FAMILY, Effect.DENY, authored()))
    lift = functools.partial(
        desk.ask, "unitdelegate", "retract", "deny", "carol", "manage_members", FAMILY)
    assert said(await lift()) == ("rejected", "subject_without_second_factor")
    assert await desk.may("carol", Action.MANAGE_MEMBERS, FAMILY) is Verdict.DENIED
    desk.world.sessions.strong["carol"] = frozenset({"passkey"})
    assert said(await lift()) == ("complete", None)
    assert await desk.may("carol", Action.MANAGE_MEMBERS, FAMILY) is Verdict.ALLOWED


async def test_nothing_is_done_for_a_session_that_has_ended(desk: Desk) -> None:
    asked = StatementAsked(
        uuid4(), "grant", Effect.ALLOW, Identity("bob"), frozenset({Action.VIEW}),
        desk.rid[SOUTH], NOTHING)
    journaled = len(desk.world.bindings.operations)
    desk.world.sessions.end("sess-unitadmin")  # after the door let the request in
    assert (await desk.submit("unitadmin", asked)).outcome.value == "unavailable"
    assert len(desk.world.bindings.operations) == journaled
    proved(desk.world, "unitadmin")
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
    assert said(first) == ("complete", None)
    desk.world.directory.channels[GUILD] = {CHANNEL: "hall"}  # reached still, as retired
    for revision in (first["payload"]["revision"], "unseen"):
        assert said(await desk.ask("spaceadmin", "retract", "allow", "bob", "view", SIDE,
                                   revision=revision)) == ("denied", "not_allowed")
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
        desk.world.sessions.strong.pop("spaceadmin", None)


async def test_a_change_needs_fresh_proof(desk: Desk) -> None:
    body = {"id": str(uuid4()), "kind": "grant", "effect": "allow", "subject": "bob",
            "actions": ["speak"], "resource": desk.rid[NORTH], "revision": NOTHING}
    token = "token-unitadmin"  # noqa: S105 — synthetic test fixture
    session = desk.world.sessions.by_token[token]
    desk.world.sessions.by_token[token] = replace(session, proofs=(
        SessionProof(datetime(2026, 12, 1, tzinfo=UTC), second_factor=True),))
    for kind in ("grant", "retract"):
        assert await desk.post("unitadmin", {**body, "kind": kind}) == (
            403, {"error": "fresh_proof_required", "step": "second_factor",
                  "steps": ["passkey"]})
    contract = await (await desk.client.get("/v1/contract", headers=_h("bob"))).json()
    submit = contract["paths"][OPERATIONS]["post"]
    assert {"grant", "retract"} <= set(submit["x-nora-fresh-proof"])
    assert submit["x-nora-callers"] == ["person"]


@pytest.mark.parametrize("just_signed_in", [False, True])
async def test_somebody_without_a_second_factor_is_told_so_before_a_proof_is_asked_for(
    desk: Desk, just_signed_in: bool,
) -> None:
    sessions, token = desk.world.sessions, "token-unitadmin"
    sessions.strong.pop("unitadmin", None)
    sessions.by_token[token] = replace(sessions.by_token[token], proofs=(SessionProof(
        datetime.now(UTC) if just_signed_in else datetime(2026, 12, 1, tzinfo=UTC),
        second_factor=False),))
    op, journaled = str(uuid4()), len(desk.world.bindings.operations)
    refused = await desk.ask("unitadmin", "grant", "allow", "bob", "speak", NORTH, op=op)
    assert said(refused) == ("denied", "no_second_factor")
    assert refused["payload"]["id"] == op and refused["payload"]["recorded_at"] is None
    # And when it is taken off just after the door had asked.
    late = await desk.submit("unitadmin", StatementAsked(
        UUID(op), "grant", Effect.ALLOW, Identity("bob"), frozenset({Action.SPEAK}),
        desk.rid[NORTH], NOTHING))
    assert late.payload is not None and late.payload.reason == "no_second_factor"
    assert len(desk.world.bindings.operations) == journaled
    proved(desk.world, "unitadmin")  # the same id, once there is a proof to give
    assert said(await desk.ask("unitadmin", "grant", "allow", "bob", "speak", NORTH, op=op)) == (
        "complete", None)


async def test_access_and_management_actions_are_never_written_together(desk: Desk) -> None:
    status, _ = await desk.post("wsadmin", {
        "id": str(uuid4()), "kind": "grant", "effect": "allow", "subject": "bob",
        "actions": ["speak", "delegate"], "resource": desk.rid[HOME], "revision": NOTHING})
    assert status == 400


# --- nobody is locked out -----------------------------------------------------


async def test_the_last_who_may_delegate_in_a_unit_cannot_be_taken_away(desk: Desk) -> None:
    async def leave(**more: Any) -> tuple[str, str | None]:
        return said(await desk.ask("wsadmin", "retract", "allow", "wsadmin", "delegate", HOME,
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
    assert said(await desk.ask("second", "grant", "deny", "wsadmin", "delegate", HOME)) == (
        "rejected", "last_administrator")
    assert said(await desk.ask("wsadmin", "retract", "deny", "second", "delegate", WORK)) == (
        "complete", None)
    assert await leave() == ("complete", None)
    assert await desk.may("wsadmin", Action.DELEGATE, WORK) is Verdict.DENIED


async def test_an_unfinished_removal_is_done_before_anybody_counts_who_is_left(
    desk: Desk,
) -> None:
    await desk.world.add(_allow("second", Action.DELEGATE, HOME))
    desk.loses(1)
    assert said(await desk.ask("second", "retract", "allow", "wsadmin", "delegate", HOME)) == (
        "incomplete", None)
    assert desk.stands("wsadmin", Action.DELEGATE, HOME)
    leave = functools.partial(desk.ask, "second", "retract", "allow", "second", "delegate", HOME,
                              confirmed=True)
    desk.loses(9)  # who will be left cannot be told while the first is not recorded
    assert said(await leave()) == ("unavailable", None)
    desk.loses(0)
    assert said(await leave()) == ("rejected", "last_administrator")
    assert not desk.stands("wsadmin", Action.DELEGATE, HOME)
    assert await desk.may("second", Action.DELEGATE, WORK) is Verdict.ALLOWED


async def test_giving_up_ones_own_last_management_action_is_said_twice(desk: Desk) -> None:
    async def leave(person: str, action: str, place: ResourceAddress, **more: Any) -> Any:
        return said(await desk.ask(person, "retract", "allow", person, action, place, **more))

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
    assert said(body) == ("complete", None) and body["payload"]["revision"] is None


# --- several at once, and again -----------------------------------------------


async def test_two_administrators_at_once_do_not_overwrite_each_other_unseen(desk: Desk) -> None:
    seen = await desk.revision("unitadmin", "bob", NORTH)
    assert seen == await desk.revision("wsadmin", "bob", NORTH)
    answers = await asyncio.gather(
        desk.ask("unitadmin", "grant", "deny", "bob", "speak", NORTH, revision=seen),
        desk.ask("wsadmin", "grant", "allow", "bob", "speak", NORTH, revision=seen))
    assert sorted(said(a) for a in answers) == [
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
    assert said(await desk.ask("unitadmin", "retract", "allow", "bob", "view", NORTH, op=op)) == (
        "incomplete", None)
    again = functools.partial(
        desk.ask, "wsadmin", "grant", "allow", "bob", "view", NORTH, revision=seen)
    assert said(await again()) == ("rejected", "stale_revision")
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
    assert said(await desk.ask("unitadmin", "grant", "allow", "bob", "speak", NORTH)) == (
        "complete", None)
    left, = await desk.world.bindings.incomplete_operations()
    assert left.operation_id == "op-roster"


async def test_a_change_nora_refuses_is_closed_and_holds_up_nobody_elses(desk: Desk) -> None:
    world, op = desk.world, uuid4()
    gone = Scope(ScopeKind.ROOM, f"discord/{GUILD}/300000000000000099")
    key = journal_id("spaceadmin", op)
    await world.bindings.record_operation(OperationRecord(
        key, "grant_access", OperationJournalState.INCOMPLETE,
        MappingProxyType({"record": "pending", "binding": "pending", "publish": "pending"}),
        snapshot=MappingProxyType({
            "kind": "grant_access", "effect": "allow", "subject": "bob", "actions": ["view"],
            "target_scope": {"kind": "room", "id": gone.id}}), actor="spaceadmin"))
    ask = functools.partial(desk.ask, "unitadmin", "grant", "allow", "bob", "speak")

    async def reads_back() -> tuple[str, str | None]:
        response = await desk.client.get(f"{OPERATIONS}/{op}", headers=_h("spaceadmin"))
        payload = (await response.json())["payload"]
        return payload["outcome"], payload["reason"]

    world.directory.failing.add(GUILD)  # a process that cannot tell whether the room is gone
    assert said(await ask(NORTH)) == ("unavailable", None)
    assert await reads_back() == ("incomplete", None)
    world.directory.failing.clear()  # one that knows every room refuses it, and that ends it
    assert said(await ask(NORTH)) == ("complete", None)
    assert await reads_back() == ("denied", "not_allowed")
    assert await world.bindings.incomplete_operations() == ()
    world.directory.failing.add(GUILD)
    assert said(await ask(SOUTH)) == ("incomplete", None)


async def test_a_journal_entry_that_can_never_be_applied_holds_up_nobodys_change(
    desk: Desk,
) -> None:
    await desk.world.bindings.record_operation(OperationRecord(
        "op-unreadable", "grant_access", OperationJournalState.PENDING,
        MappingProxyType({"record": "pending", "publish": "pending"}),
        snapshot=MappingProxyType({
            "kind": "grant_access", "effect": "allow", "subject": "bob", "actions": ["fly"],
            "target_scope": {"kind": "room", "id": NORTH.key}})))
    assert said(await desk.ask("unitadmin", "grant", "allow", "bob", "speak", NORTH)) == (
        "complete", None)
    left, = await desk.world.bindings.incomplete_operations()
    assert left.operation_id == "op-unreadable"  # refused each time, and nobody waits for it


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
    assert said(stale) == ("rejected", "stale_revision") and stale["payload"]["revision"] == seen
    given = await desk.ask("unitadmin", "grant", "allow", "carol", "view", FAMILY, revision=seen)
    assert said(given) == ("complete", None)
    assert given["payload"]["revision"] == await desk.revision("unitadmin", "carol", FAMILY)
    # A page that shows some actions only names the revision of all that may be read.
    page = await _getter(desk.client)(
        f"/v1/management/subjects?within={desk.rid[FAMILY]}&action=manage_members&person=carol",
        "wsadmin")
    held, = page["payload"]["items"][0]["statements"]
    assert held["revision"] == await desk.revision("wsadmin", "carol", FAMILY)


async def test_an_action_lost_between_asking_and_effect_changes_nothing(desk: Desk) -> None:
    gate, grants = desk.world.bindings, desk.world.grants
    assert isinstance(gate, Gate) and isinstance(grants, Grants)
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
    assert said(await losing) == ("complete", None)
    assert said(await asking) == ("denied", "not_allowed")
    assert not desk.stands("bob", Action.VIEW, SOUTH)


async def test_the_same_id_again_is_the_same_operation_and_another_actors_is_their_own(
    desk: Desk,
) -> None:
    op, first = str(uuid4()), await desk.revision("unitadmin", "bob", SOUTH)
    ask = functools.partial(desk.ask, op=op, revision=first)
    given = await ask("unitadmin", "grant", "allow", "bob", "view", SOUTH)
    assert said(given) == ("complete", None)
    assert said(await desk.ask("wsadmin", "retract", "allow", "bob", "view", SOUTH)) == (
        "complete", None)
    again = await ask("unitadmin", "grant", "allow", "bob", "view", SOUTH)
    assert again["payload"] == {**given["payload"], "revision": None}
    assert not desk.stands("bob", Action.VIEW, SOUTH)  # not done a second time
    for other in (
            ("retract", "allow", "bob", "view", SOUTH), ("grant", "deny", "bob", "view", SOUTH),
            ("grant", "allow", "alice", "view", SOUTH), ("grant", "allow", "bob", "speak", SOUTH),
            ("grant", "allow", "bob", "view", NORTH)):
        assert said(await ask("unitadmin", *other)) == ("rejected", "operation_conflict"), other
    assert said(await ask("wsadmin", "grant", "allow", "bob", "view", SOUTH)) == (
        "complete", None)
    assert desk.stands("bob", Action.VIEW, SOUTH)  # done, not read back as the other's
    _, ended = await desk.post(
        "unitadmin", {"id": op, "kind": "end_session", "subject": "sess-other"})
    assert said(ended) == ("rejected", "operation_conflict")


async def test_nobody_waits_at_the_gate_for_the_sign_in_service_or_a_second_reach_read(
    desk: Desk, monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate, sessions, asked = desk.world.bindings, desk.world.sessions, list[tuple[str, bool]]()
    assert isinstance(gate, Gate)

    def watched(name: str) -> None:
        whole = getattr(sessions, name)

        async def told(**of: str) -> Any:
            asked.append((of["external_id"], gate.held))
            return await whole(**of)
        monkeypatch.setattr(sessions, name, told)

    watched("strong_proofs")
    watched("list_sessions")
    proved(desk.world, "carol")
    before = desk.world.grants.asks
    done = await desk.submit("unitdelegate", StatementAsked(
        uuid4(), "grant", Effect.ALLOW, Identity("carol"), frozenset({Action.MANAGE_MEMBERS}),
        desk.rid[FAMILY], await desk.revision("unitdelegate", "carol", FAMILY),
        their_proofs=frozenset({"key-carol"})))
    assert done.outcome.value == "complete"
    assert {who for who, _ in asked} == {"unitdelegate", "carol"}
    assert not any(held for _, held in asked)
    # Two for the page that names the revision, one for the reach, two for the caller's authority.
    assert desk.world.grants.asks - before == 5


async def test_a_refusal_is_final_for_its_id(desk: Desk) -> None:
    op = str(uuid4())
    ask = functools.partial(
        desk.ask, "unitdelegate", "retract", "allow", "unitdelegate", "delegate", FAMILY, op=op)
    assert said(await ask()) == ("rejected", "own_last_management_action")
    assert said(await ask(confirmed=True)) == ("rejected", "own_last_management_action")
    assert desk.stands("unitdelegate", Action.DELEGATE, FAMILY)


# --- when a store fails -------------------------------------------------------


async def test_a_publish_that_fails_half_way_is_incomplete_and_finished_by_nora(
    desk: Desk,
) -> None:
    grants = desk.world.grants
    assert isinstance(grants, Grants)
    grants.writes_down, op = True, str(uuid4())
    body = await desk.ask("unitadmin", "retract", "allow", "bob", "view", NORTH, op=op)
    assert said(body) == ("incomplete", None) and body["payload"]["still"] is None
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
    assert isinstance(gate, Gate)
    before = set(desk.world.statements.statements)
    seen = await desk.revision("unitadmin", "bob", NORTH)
    ask = functools.partial(
        desk.ask, "unitadmin", "grant", "allow", "bob", "speak", NORTH, revision=seen)
    journaled = len(gate.operations)
    grants.down = True
    assert said(await ask()) == ("unavailable", None)
    grants.down, desk.world.statements.down = False, True
    assert said(await ask()) == ("unavailable", None)
    desk.world.statements.down, gate.journal_down = False, True
    with caplog.at_level(logging.INFO):
        # The door reads the same journal to know who asks, so there it is not begun at all.
        assert await ask() == {"error": "unavailable"}
        begun = await desk.submit("unitadmin", StatementAsked(
            uuid4(), "grant", Effect.ALLOW, Identity("bob"), frozenset({Action.SPEAK}),
            desk.rid[NORTH], seen))
        assert begun.outcome is OperationOutcome.UNCERTAIN
    assert "journal down" not in caplog.text and "bob" not in caplog.text
    gate.journal_down = False
    assert len(gate.operations) == journaled and desk.world.statements.statements == before
    assert said(await ask()) == ("complete", None)  # the positive control
