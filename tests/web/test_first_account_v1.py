"""Claiming a first account through the public door: `docs/design/identity/linking.md`, «The
first account». Each rule of that section has its test here; what a bridge admits and what the
chat is answered have theirs beside those."""

from __future__ import annotations

import itertools
import time
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest

from nora.app.public_door import _reached_at
from nora.config import load
from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
    derived_from,
)
from nora.domain.first_account import PrivateChat
from nora.domain.identity import Identifier
from nora.domain.managed import ManagedPerson, ObservedMember, OutcomeStatus, PersonLifecycle
from nora.domain.management import (
    AccountObservation,
    Actor,
    ActorKind,
    Operation,
    Target,
    TargetKind,
)
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.people.app.roster_provisioning import RosterProvisioning
from tests.web.link_door_helpers import ACCOUNTS, OPERATIONS, UNIT, LinkWorld

NEW = Identifier("signal", "uuid", "c0000001-0000-4000-8000-000000000001")
PHONE = Identifier("signal", "phone", "+15550104567")
ELSEWHERE = Identifier("telegram", "user_id", "2002")
CHAT = PrivateChat("signal", "+15550104567", frozenset({NEW, PHONE}), "Synthetic Newcomer")
OTHERS_CHAT = PrivateChat("telegram", "2002", frozenset({ELSEWHERE}), "Somebody Else")
UNIT_ADDRESS = ResourceAddress(ResourceKind.UNIT, UNIT.id)


class FirstWorld(LinkWorld):
    """The door, with people who came in without an account."""

    async def newcomer(self, person: str, *, manages: bool = True, name: str = "") -> str:
        """Somebody with a passkey and no account, and a session of theirs."""
        named = name or person.title()
        if isinstance(self.bindings, SqlBindingStore):
            async with self.bindings._engine.begin() as conn:
                await conn.exec_driver_sql(
                    "INSERT INTO managed_person (person_id, display_name) VALUES ($1, $2)",
                    (person, named))
        else:
            self.bindings.people[person] = ManagedPerson(
                person, PersonLifecycle.ACTIVE, display_name=named)
        await self.registry.ensure_identity(external_id=person, traits={})
        if manages:
            await self.manage(person)
        return await self.sign_in(person, None, passkey=True)

    async def noticed(self, *identifiers: Identifier) -> str:
        """Somebody a member list registered by itself, or an account it saw once more."""
        held = await self.bindings.record_for(account=identifiers[0])
        done = await self.services.registration.apply(Operation(
            f"observe-{uuid4()}", "observe_account",
            Actor(ActorKind.SERVICE, service_id="synthetic",
                  sources=frozenset({identifiers[0].platform})),
            Target(TargetKind.ACCOUNT, account=identifiers[0]),
            AccountObservation(frozenset(identifiers)),
            {"ownership": "0" if held is None else str(held.revision)}))
        assert done.status is OutcomeStatus.COMPLETE, done
        return done.detail

    async def say(self, person: str, action: Action, effect: Effect, *, by_list: bool = False):
        await self.statements.change(add=[Statement(
            Identity(person), action, UNIT_ADDRESS, effect,
            derived_from("sync:synthetic") if by_list else authored())],
            operation_id=f"seed-{uuid4()}")

    async def code(self, chat: PrivateChat = CHAT) -> str:
        """The one code Nora gives this chat now."""
        [offer] = await self.holder.first.offers(chat)
        return offer.code

    async def claim(self, token: str, code: str, *, confirmed: bool = True, **more: Any):
        return await self.do(token, "claim_account", code=code, confirmed=confirmed, **more)


@pytest.fixture(params=["memory", "sql"])
async def world(request: Any, clean_pg_url: str, aiohttp_client: Any) -> Any:
    if request.param == "memory":
        yield await FirstWorld().open(aiohttp_client)
        return
    engine = create_sql_engine(clean_pg_url)
    yield await FirstWorld(SqlBindingStore(engine)).open(aiohttp_client)
    await engine.dispose()


@pytest.fixture
async def small(aiohttp_client: Any) -> FirstWorld:
    """The same over the fakes alone, for what no database decides."""
    return await FirstWorld().open(aiohttp_client)


async def test_the_whole_way_from_a_passkey_to_an_account_and_back(world):
    ada = await world.newcomer("ada")
    waits = await world.do(ada, "await_account")
    assert (waits["outcome"], waits["reason"]) == ("complete", None)
    assert waits["until"] and waits["reach"] == [
        {"platform": "signal", "account": "+15550199999"},
        {"platform": "telegram", "account": "nora_test_bot"}]
    assert waits["makes_codes"] is True

    [offer] = await world.holder.first.offers(CHAT)
    assert offer.whose == "Ada"
    op_id = str(uuid4())
    shown = await world.claim(ada, offer.code, confirmed=False, op_id=op_id)
    whose = {"platform": "signal", "name": "Synthetic Newcomer", "digits": "4567"}
    assert (shown["outcome"], shown["reason"], shown["account"]) == (
        "rejected", "account_unconfirmed", whose)
    assert await world.holder_of(NEW) is None, "it counted before it was confirmed"

    done = await world.claim(ada, offer.code, op_id=op_id)
    assert (done["outcome"], done["account"]) == ("complete", whose)
    assert await world.holder_of(NEW) == await world.holder_of(PHONE) == "ada"
    [account] = (await world.read(ada, ACCOUNTS))["payload"]["items"]
    assert account["platform"] == "signal"
    [claim] = await world.bindings.claims()
    assert claim.actor == "ada", "it is not recorded as the person's own act"

    assert (await world.holder.undo_claim(CHAT, asked_by="m1")).status is OutcomeStatus.COMPLETE
    assert await world.holder_of(NEW) is None


async def test_the_same_operation_again_answers_the_same_and_claims_once(world):
    ada = await world.newcomer("ada")
    wait_id, claim_id = str(uuid4()), str(uuid4())
    first = await world.do(ada, "await_account", op_id=wait_id)
    again = await world.do(ada, "await_account", op_id=wait_id)
    assert again == {**first, "recorded_at": again["recorded_at"]}
    code = await world.code()
    done = await world.claim(ada, code, op_id=claim_id)
    again = await world.claim(ada, code, op_id=claim_id)
    assert again == {**done, "recorded_at": again["recorded_at"]}
    assert len(await world.bindings.claims()) == 1
    over = await world.do(ada, "await_account", op_id=wait_id)
    assert (over["until"], over["reach"]) == (None, None), "a wait that is over still reads as one"


async def test_only_a_manager_without_an_account_can_wait(small):
    nobody = await small.newcomer("nobody", manages=False)
    assert (await small.do(nobody, "await_account"))["reason"] == "not_allowed"
    await small.account("ben", ELSEWHERE)
    await small.manage("ben")
    ben = await small.sign_in("ben", ELSEWHERE, passkey=True)
    assert (await small.do(ben, "await_account"))["reason"] == "account_held"
    assert await small.holder.first.offers(CHAT) == ()


async def test_it_needs_a_strong_proof_that_is_fresh(small):
    await small.newcomer("ada")
    old = await small.sign_in("ada", None, passkey=True, ago=timedelta(hours=1))
    weak = await small.sign_in("ada", None)
    for token in (old, weak):
        for kind, said in (("await_account", {}), ("claim_account", {"code": "x"})):
            response = await small.client.post(
                OPERATIONS, headers={"Authorization": f"Bearer {token}"},
                json={"id": str(uuid4()), "kind": kind, **said})
            body = await response.json()
            assert response.status in (401, 403), (kind, body)
    assert await small.bindings.incomplete_operations() == ()


async def test_nobody_is_given_a_code_while_nobody_waits_and_none_after(small):
    assert await small.holder.first.offers(CHAT) == ()
    ada = await small.newcomer("ada")
    await small.do(ada, "await_account")
    code = await small.code()
    small.ahead = timedelta(minutes=15)
    assert await small.holder.first.offers(CHAT) == ()
    assert (await small.claim(ada, code))["reason"] == "not_waiting"


async def test_a_wait_ends_for_who_no_longer_manages_and_is_checked_at_the_claim(small):
    ada = await small.newcomer("ada")
    await small.do(ada, "await_account")
    code = await small.code()
    await small.statements.change(
        release=[Statement(Identity("ada"), Action.MANAGE_GRANTS, UNIT_ADDRESS, Effect.ALLOW,
                           authored())], operation_id="taken-away")
    assert await small.holder.first.offers(CHAT) == ()
    assert (await small.claim(ada, code))["reason"] == "not_allowed"
    assert await small.holder_of(NEW) is None


async def test_a_few_wrong_codes_end_the_wait_and_every_code_it_gave(world):
    ada = await world.newcomer("ada")
    await world.do(ada, "await_account")
    code = await world.code()
    for at in range(4):
        said = await world.claim(ada, f"WRNG-{at}", confirmed=bool(at % 2))
        assert (said["reason"], said["account"]) == ("no_such_code", None)
    assert (await world.claim(ada, "WRNG-5", confirmed=False))["reason"] == "not_waiting"
    assert (await world.claim(ada, code))["reason"] == "not_waiting"
    assert await world.holder.first.offers(CHAT) == ()
    # Another wait is another chance, and the old code is still worth nothing.
    await world.do(ada, "await_account")
    assert (await world.claim(ada, code))["reason"] == "no_such_code"
    assert (await world.claim(ada, await world.code()))["outcome"] == "complete"


async def test_a_code_is_used_once(world):
    ada = await world.newcomer("ada")
    await world.do(ada, "await_account")
    code = await world.code()
    assert (await world.claim(ada, code))["outcome"] == "complete"
    assert (await world.claim(ada, code))["reason"] in ("account_held", "not_waiting")
    await world.holder.undo_claim(CHAT, asked_by="m1")
    ada = await world.sign_in("ada", None, passkey=True)
    await world.do(ada, "await_account")
    assert (await world.claim(ada, code))["reason"] == "no_such_code"


async def test_who_waits_anew_waits_once_and_the_first_code_is_over(world):
    ada = await world.newcomer("ada")
    await world.do(ada, "await_account")
    first = await world.code()
    await world.do(ada, "await_account")
    assert await world.code() != first
    assert (await world.claim(ada, first))["reason"] == "no_such_code"


async def test_two_who_wait_each_have_their_own_code_from_one_chat(world):
    ada, ben = await world.newcomer("ada"), await world.newcomer("ben")
    await world.do(ada, "await_account")
    await world.do(ben, "await_account")
    offers = {offer.whose: offer.code for offer in await world.holder.first.offers(CHAT)}
    assert set(offers) == {"Ada", "Ben"}
    assert (await world.claim(ada, offers["Ben"], confirmed=False))["reason"] == "no_such_code"
    assert (await world.claim(ben, offers["Ben"]))["outcome"] == "complete"
    # The chat is Ben's now, so the code it had for Ada is worth nothing any more.
    late = await world.claim(ada, offers["Ada"])
    assert (late["reason"], await world.holder_of(NEW)) == ("account_taken", "ben")


async def test_a_code_from_somebody_elses_chat_shows_whose_it_is_and_changes_nothing(small):
    ada = await small.newcomer("ada")
    await small.do(ada, "await_account")
    sent = await small.code(OTHERS_CHAT)
    shown = await small.claim(ada, sent, confirmed=False)
    assert shown["account"] == {"platform": "telegram", "name": "Somebody Else", "digits": None}
    assert await small.holder_of(ELSEWHERE) is None
    assert (await small.claim(ada, await small.code()))["outcome"] == "complete"


@pytest.mark.parametrize("name, shown", [
    ("Your own \u202echat\u200b\n (Ada)", "Your own chat (Ada)"),
    ("call +1 555 010 4567", None), ("x" * 200, "x" * 64), ("\u200b", None), (None, None)])
async def test_a_chat_cannot_dress_its_name_up_as_an_account(small, name, shown):
    ada = await small.newcomer("ada")
    await small.do(ada, "await_account")
    code = await small.code(PrivateChat("signal", "x", CHAT.identifiers, name))
    said = await small.claim(ada, code, confirmed=False)
    assert said["account"] == {"platform": "signal", "name": shown, "digits": "4567"}


async def test_a_link_code_never_claims_and_a_claim_code_never_links(world):
    ada = await world.newcomer("ada")
    await world.do(ada, "await_account")
    ben_account = await world.account("ben", ELSEWHERE)
    ben = await world.sign_in("ben", ELSEWHERE)
    link_code = (await world.do(ben, "link_code", ben_account))["code"]
    assert (await world.claim(ada, link_code))["reason"] == "no_such_code"
    assert (await world.do(ben, "link", ben_account, code=await world.code()))[
        "reason"] == "no_such_code"
    assert await world.holder_of(ELSEWHERE) == "ben"


async def test_an_account_a_list_registered_is_nobodys_and_keeps_its_own_past(world):
    stranger = await world.noticed(NEW)
    await world.say(stranger, Action.SPEAK, Effect.ALLOW, by_list=True)
    ada = await world.newcomer("ada")
    await world.do(ada, "await_account")
    assert (await world.claim(ada, await world.code()))["outcome"] == "complete"
    assert await world.holder_of(NEW) == "ada"
    # Whatever is asked by a person's ids is what they said: the two share none.
    assert await world.bindings.identity_ids("ada") == ("ada",)
    assert await world.bindings.identity_ids(stranger) == (stranger,)


async def _signed_in(world: FirstWorld, stranger: str) -> None:
    await world.sign_in(stranger, NEW)


async def _allowed(world: FirstWorld, stranger: str) -> None:
    await world.say(stranger, Action.DIRECT, Effect.ALLOW)


async def _another_account(world: FirstWorld, stranger: str) -> None:
    await world.account(stranger, ELSEWHERE)


async def _linked(world: FirstWorld, stranger: str) -> None:
    await world.bindings.add_alias(former_id="somebody-before", person_id=stranger)


async def _member_by_hand(world: FirstWorld, stranger: str) -> None:
    await world.bindings.set_membership(
        person_id=stranger, scope=UNIT, member=True, source="authored")


async def _unlinked(world: FirstWorld, stranger: str) -> None:
    await world.bindings.revoke_binding(account=NEW)


@pytest.mark.parametrize("became", [
    _signed_in, _allowed, _another_account, _linked, _member_by_hand, _unlinked])
async def test_an_account_that_is_somebodys_is_refused(world, became):
    stranger = await world.noticed(NEW)
    ada = await world.newcomer("ada")
    await world.do(ada, "await_account")
    code = await world.code()
    assert (await world.claim(ada, code, confirmed=False))["reason"] == "account_unconfirmed"
    # After the page showed it, and before it was confirmed: everything is asked again.
    await became(world, stranger)
    said = await world.claim(ada, code)
    assert (said["outcome"], said["reason"]) == ("rejected", "account_taken")
    assert await world.holder_of(NEW) in (stranger, None)


async def test_an_account_registered_by_somebody_or_from_a_file_is_theirs(world):
    await world.account("carol", NEW)
    ada = await world.newcomer("ada")
    await world.do(ada, "await_account")
    assert (await world.claim(ada, await world.code()))["reason"] == "account_taken"


async def test_a_list_that_saw_an_account_later_does_not_make_it_nobodys(world):
    """What a file brought in names no registration, and one observation of it proves none."""
    await world.account("carol", NEW)
    await world.noticed(NEW, PHONE)
    ada = await world.newcomer("ada")
    await world.do(ada, "await_account")
    assert (await world.claim(ada, await world.code()))["reason"] == "account_taken"


async def _suspended(world: FirstWorld, stranger: str) -> None:
    await world.bindings.set_lifecycle(
        person_id=stranger, lifecycle=PersonLifecycle.SUSPENDED)


async def _inactive_in_kratos(world: FirstWorld, stranger: str) -> None:
    await world.registry.set_state(external_id=stranger, active=False)


async def _denied(world: FirstWorld, stranger: str) -> None:
    await world.say(stranger, Action.SPEAK, Effect.DENY)


async def test_an_account_that_talked_with_her_in_private_is_somebodys(small):
    stranger = await small.noticed(NEW)
    ada = await small.newcomer("ada")
    await small.do(ada, "await_account")
    code = await small.code()
    small.talked.add(stranger)
    assert (await small.claim(ada, code))["reason"] == "account_taken"
    assert await small.holder_of(NEW) == stranger


async def _said_no(world: FirstWorld, stranger: str) -> None:
    world.said_no.add(stranger)


@pytest.mark.parametrize("became", [_suspended, _inactive_in_kratos, _denied, _said_no])
async def test_an_account_with_a_restriction_is_never_claimed_out_of_it(world, became):
    stranger = await world.noticed(NEW)
    ada = await world.newcomer("ada")
    await world.do(ada, "await_account")
    code = await world.code()
    assert (await world.claim(ada, code, confirmed=False))["reason"] == "account_unconfirmed"
    await became(world, stranger)
    assert (await world.claim(ada, code))["reason"] == "account_restricted"
    assert await world.holder_of(NEW) == stranger


async def test_what_cannot_be_read_is_not_claimed(small):
    stranger = await small.noticed(NEW)
    ada = await small.newcomer("ada")
    await small.do(ada, "await_account")
    code = await small.code()
    await small.bindings.hold_identity(person_id=stranger, operation_id="publishing")
    assert (await small.claim(ada, code))["outcome"] == "unavailable"
    assert await small.holder_of(NEW) == stranger
    await small.bindings.release_identity_hold(person_id=stranger, operation_id="publishing")
    assert (await small.claim(ada, code))["outcome"] == "complete"


async def test_two_accounts_in_one_chat_are_not_one_to_claim(world):
    await world.noticed(NEW)
    await world.noticed(PHONE)
    ada = await world.newcomer("ada")
    await world.do(ada, "await_account")
    assert (await world.claim(ada, await world.code()))["reason"] == "account_taken"


#: Each list is read later than the one before.
_LATER = itertools.count()


async def _listed(world: FirstWorld, *members: set[Identifier]) -> OutcomeStatus:
    """A room's whole member list, read anew."""
    of = world.services
    return (await RosterProvisioning(
        of.bindings, of.registry, of.topology, of.registration, of.authority).apply(
            operation_id=str(uuid4()), actor=Actor(
                ActorKind.SERVICE, service_id="synthetic", sources=frozenset({"signal"})),
            scope=UNIT, collection="a-group",
            members=[ObservedMember(frozenset(member), "person") for member in members],
            complete_roster=True, observed_ms=int(time.time() * 1000) + next(_LATER))).status


async def _unknown_on_lists(world) -> list[bool]:
    return [mark.unnamed != 0 for mark in await world.bindings.member_list_marks()]


OTHER = Identifier("signal", "uuid", "c0000001-0000-4000-8000-000000000009")


@pytest.mark.parametrize("known, proved", [(PHONE, NEW), (NEW, PHONE)], ids=["phone", "uuid"])
async def test_a_chat_that_shows_one_address_waits_until_a_list_tells_whose_the_other_is(
        world, known, proved):
    """Claimed at once, one account would be two identities, and stop the room's member list."""
    assert await _listed(world, {known}, {OTHER}) is OutcomeStatus.COMPLETE
    older = await world.holder_of(known)
    chat = PrivateChat("signal", PHONE.value, frozenset({proved}))
    ada = await world.newcomer("ada")
    await world.do(ada, "await_account")
    code = await world.code(chat)
    for confirmed in (False, True):
        assert (await world.claim(ada, code, confirmed=confirmed))["reason"] == "account_unproven"
    assert (await world.holder_of(proved), await world.holder_of(known)) == (None, older)

    assert await _listed(world, {known, proved}, {OTHER}) is OutcomeStatus.COMPLETE
    assert await world.holder_of(proved) == older
    assert (await world.claim(ada, code))["outcome"] == "complete"
    assert await world.holder_of(known) == await world.holder_of(proved) == "ada"
    assert await _listed(world, {known, proved}, {OTHER}) is OutcomeStatus.COMPLETE


@pytest.mark.parametrize("told", [{NEW}, {NEW, PHONE}], ids=["as it was", "with its number"])
@pytest.mark.parametrize("ends", ["claimed again", "left"])
async def test_a_claim_that_was_undone_is_somebody_unknown_until_it_is_claimed_or_leaves(
        world, told, ends):
    """The list goes on, and says that one on it is nobody; of whoever left, nothing stays."""
    third = Identifier("signal", "uuid", "c0000001-0000-4000-8000-000000000008")
    assert await _listed(world, {NEW}, {OTHER}, {third}) is OutcomeStatus.COMPLETE
    assert await _unknown_on_lists(world) == [False]
    ada = await world.newcomer("ada")
    await world.do(ada, "await_account")
    chat = PrivateChat("signal", PHONE.value, frozenset({NEW}))
    assert (await world.claim(ada, await world.code(chat)))["outcome"] == "complete"
    assert (await world.holder.undo_claim(chat, asked_by="m1")).status is OutcomeStatus.COMPLETE

    assert await _listed(world, told, {OTHER}) is OutcomeStatus.COMPLETE
    assert {held.person_id for held in await world.bindings.members_of(UNIT)
            if any(source.startswith("sync:") for source in held.sources)} == {
                await world.holder_of(OTHER)}
    assert await _unknown_on_lists(world) == [True]
    assert await world.holder_of(NEW) is None, "a list gave an unlinked account to somebody"
    if ends == "left":
        assert await _listed(world, {OTHER}) is OutcomeStatus.COMPLETE
        assert await _unknown_on_lists(world) == [False]
        return
    ada = await world.sign_in("ada", None, passkey=True)
    await world.do(ada, "await_account")
    assert (await world.claim(ada, await world.code(chat)))["outcome"] == "complete"
    assert await _listed(world, told, {OTHER}) is OutcomeStatus.COMPLETE
    assert await _unknown_on_lists(world) == [False]


async def test_a_claim_by_the_wrong_person_is_undone_in_the_chat_and_claimed_anew(world):
    """Somebody who was talked out of their code is not shut out for good."""
    mallory, ada = await world.newcomer("mallory"), await world.newcomer("ada")
    await world.do(mallory, "await_account")
    assert (await world.claim(mallory, await world.code()))["outcome"] == "complete"
    assert (await world.holder.undo_claim(CHAT, asked_by="m1")).status is OutcomeStatus.COMPLETE
    await world.do(ada, "await_account")
    assert (await world.claim(ada, await world.code()))["outcome"] == "complete"
    assert await world.holder_of(NEW) == "ada"


async def test_where_she_is_written_to_is_unknown_until_she_says_so_herself(world):
    ada, op_id = await world.newcomer("ada"), str(uuid4())
    found, world.found_at = world.found_at, None  # she is away, and the door knows the names alone
    waits = await world.do(ada, "await_account", op_id=op_id)
    assert waits["outcome"] == "complete" and waits["until"]
    assert (waits["makes_codes"], waits["reach"]) == (None, [
        {"platform": "signal", "account": None}, {"platform": "telegram", "account": None}])

    world.found_at = {**found, "telegram": None}  # back, and one bridge can't tell
    await world._she_looks(0)
    again = await world.do(ada, "await_account", op_id=op_id)
    assert (again["until"], again["makes_codes"], again["reach"]) == (waits["until"], True, [
        {"platform": "signal", "account": "+15550199999"},
        {"platform": "telegram", "account": None}])


@pytest.mark.parametrize("name", [
    "nora\u202etset", "nora\x07test", "nora\ntest", " ", " nora", "n" * 10_000],
    ids=["direction", "control", "line", "blank", "space", "long"])
async def test_a_name_that_is_not_plain_is_unknown_and_never_mended(small, name):
    """Mended it would be the name of somebody else."""
    small.found_at = {"telegram": name, "discord": "nora.test"}
    waits = await small.do(await small.newcomer("ada"), "await_account")
    assert waits["reach"] == [{"platform": "telegram", "account": None},
                              {"platform": "discord", "account": "nora.test"}]


@pytest.mark.parametrize("since", ["no right", "a chat account"])
async def test_the_same_wait_asked_again_tells_nothing_to_who_may_not_wait_any_more(world, since):
    ada, op_id = await world.newcomer("ada"), str(uuid4())
    assert (await world.do(ada, "await_account", op_id=op_id))["reach"]
    if since == "no right":
        held = [said for said in await world.statements.all_statements()
                if said.subject == Identity("ada")]
        await world.statements.change(release=held, operation_id=f"take-{uuid4()}")
    else:
        await world.account("ada", ELSEWHERE)
    again = await world.do(ada, "await_account", op_id=op_id)
    assert (again["until"], again["reach"], again["makes_codes"]) == (None, None, None)


async def test_who_manages_nothing_is_not_told_whether_codes_are_given(aiohttp_client):
    bare = await FirstWorld(code_key=b"").open(aiohttp_client)
    nobody = await bare.newcomer("nobody", manages=False)
    said = await bare.do(nobody, "await_account")
    assert (said["reason"], said["makes_codes"]) == ("not_allowed", None)
    assert (await bare.claim(nobody, "x"))["reason"] == "not_allowed"


async def test_an_account_that_is_no_chat_leaves_the_first_to_be_claimed(world):
    ada = await world.newcomer("ada")
    await world.account("ada", Identifier("life360", "member_id", "synthetic-member"))
    assert (await world.do(ada, "await_account"))["outcome"] == "complete"
    assert (await world.claim(ada, await world.code()))["outcome"] == "complete"
    assert await world.holder_of(NEW) == "ada"
    assert (await world.do(ada, "await_account"))["reason"] == "account_held"


async def test_undoing_is_only_for_an_account_a_claim_brought(world):
    await world.account("carol", ELSEWHERE)
    assert await world.holder.undo_claim(OTHERS_CHAT, asked_by="m1") is None
    assert await world.holder.undo_claim(CHAT, asked_by="m2") is None
    assert await world.holder_of(ELSEWHERE) == "carol"


async def test_without_a_key_nobody_waits(aiohttp_client):
    bare = await FirstWorld(code_key=b"").open(aiohttp_client)
    ada = await bare.newcomer("ada")
    for op_id in (str(uuid4()),) * 2:
        said = await bare.do(ada, "await_account", op_id=op_id)
        assert (said["reason"], said["makes_codes"]) == ("linking_not_set_up", False)
    assert (await bare.claim(ada, "x"))["reason"] == "linking_not_set_up"


async def test_a_wait_that_is_over_is_closed_and_a_running_one_is_not(world):
    ada, ben = await world.newcomer("ada"), await world.newcomer("ben")
    await world.do(ada, "await_account")
    world.ahead = timedelta(minutes=10)
    await world.do(ben, "await_account")
    world.ahead = timedelta(minutes=16)
    await world.holder.first.end_lapsed()
    [left] = await world.bindings.incomplete_operations()
    assert left.snapshot["person_id"] == "ben"


def test_the_page_offers_the_platforms_where_a_private_message_reaches_her(example_config_path):
    cfg = load(example_config_path, require_secrets=False)
    named = cfg.platforms.signal.model_copy(update={"enabled": True, "account": "+15550199999"})
    others = {name: one.model_copy(update={"enabled": name == "telegram"})
              for name, one in cfg.platforms if name != "signal"}

    def offered(mode: str) -> list[str]:
        platforms = cfg.platforms.model_copy(update={
            **others, "signal": named.model_copy(update={"mode": mode})})
        return _reached_at(cfg.model_copy(update={"platforms": platforms}))

    assert offered("bridge") == ["signal", "telegram"]
    assert offered("direct") == ["telegram"], "it drops every private message there"
