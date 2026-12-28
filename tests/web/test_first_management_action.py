"""Web tests for the first management action somebody is given: what they do not call theirs is
gone, and every sign-in of theirs has ended, before they manage anything."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest

from nora.domain.access_contract import Action, Effect, Identity
from nora.domain.authentication import HeldProof
from nora.domain.managed import Verdict, denied, unavailable
from nora.domain.management import Actor, ActorKind, Delegation, Operation, Target, TargetKind
from nora.people.app import grant_operations
from nora.people.app.management_reach import scope_of
from tests.web.management_desk import Desk, proved, said
from tests.web.management_desk import desk as desk
from tests.web.test_management_reach_api import FAMILY, NORTH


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


async def test_nobody_is_given_the_rooms_while_the_file_at_the_host_holds_them(
    desk: Desk,
) -> None:
    """A release from before the action reads no statement of it, so a way back would break."""
    before = desk.world.statements.statements
    for effect in ("allow", "deny"):
        assert said(await desk.ask("unitdelegate", "grant", effect, "bob", "manage_rooms", FAMILY)
                    ) == ("rejected", "at_host")
    scope = scope_of(FAMILY)
    assert scope is not None
    for effect in Effect:
        written = await desk.world.authority.apply(Operation(
            operation_id=str(uuid4()), kind="delegate",
            actor=Actor(ActorKind.INSTALLATION, person_id="installation:local"),
            target=Target(TargetKind.SCOPE, scope=scope), payload=Delegation(
                subject=Identity("bob"), actions=frozenset({Action.MANAGE_ROOMS}), effect=effect),
            observed_revisions={"authority": "unversioned"}))
        assert written == denied("rooms-at-host")
    assert desk.world.statements.statements == before
