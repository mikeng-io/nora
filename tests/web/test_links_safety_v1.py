"""What a link may never leave behind (`docs/design/identity/linking.md`): a stranger nobody can
take out, a session of an account that is gone, a request that waits for nothing."""

from __future__ import annotations

from collections import Counter
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from nora.domain.access_contract import Action, Effect, Identity, Statement, authored
from nora.domain.identity import Identifier
from nora.domain.managed import MembershipState, OutcomeStatus, unavailable
from nora.domain.management import Scope, ScopeKind
from nora.domain.resource_registry import room_address
from nora.people.app.session_operations import from_record, journal_id
from tests.web.link_door_helpers import ACCOUNTS, LINKS, OPERATIONS, LinkWorld

ADA = Identifier("signal", "uuid", "a0000001-0000-4000-8000-000000000001")
BEN = Identifier("telegram", "user_id", "3001")


@pytest.fixture
async def world(aiohttp_client: Any) -> LinkWorld:
    """Ada registered first, then Ben."""
    w = await LinkWorld().open(aiohttp_client)
    w.ada_account = await w.account("ada", ADA)
    w.ben_account = await w.account("ben", BEN)
    w.ada, w.ben = await w.sign_in("ada", ADA), await w.sign_in("ben", BEN)
    return w


@pytest.mark.parametrize("asks", ["stranger", "borrowed phone"])
async def test_a_borrowed_phone_joins_no_stranger_for_good(world, asks):
    """Ada's phone is borrowed by Ben, who signs in with it and approves both sides himself."""
    sides = [(world.ben, world.ben_account), (world.ada, world.ada_account)]
    (asking, asked), (bringing, brought) = sides if asks == "stranger" else reversed(sides)
    await world.bring(asking, asked, bringing, brought)
    await world.approve(bringing)
    assert (await world.approve(asking))["state"] == "linked"
    assert await world.holder_of(ADA) == await world.holder_of(BEN) == "ada"

    stranger = await world.sign_in("ada", BEN)
    kept_out = await world.do(stranger, "unlink", world.ada_account)
    assert (kept_out["outcome"], kept_out["reason"]) == ("rejected", "account_not_proved")
    owner = await world.sign_in("ada", ADA)
    assert (await world.do(owner, "unlink", world.ben_account))["outcome"] == "complete"
    assert await world.holder_of(BEN) is None and await world.holder_of(ADA) == "ada"


async def test_an_account_brought_in_does_not_hand_its_identity_to_somebody_older(aiohttp_client):
    """Sam joined Vera with her borrowed phone; now his own account alone would give her side."""
    w = await LinkWorld().open(aiohttp_client)
    older = Identifier("discord", "user_id", "1001")
    tom_account = await w.account("tom", older)
    vera_account, sam_account = await w.account("vera", ADA), await w.account("sam", BEN)
    vera, sam = await w.sign_in("vera", ADA), await w.sign_in("sam", BEN)
    await w.bring(sam, sam_account, vera, vera_account)
    await w.approve(vera)
    assert (await w.approve(sam))["state"] == "linked"

    tom, lent = await w.sign_in("tom", older), await w.sign_in("vera", BEN)
    own = await w.bring(tom, tom_account, lent, sam_account)
    assert (own["outcome"], own["reason"]) == ("rejected", "account_brought_in")
    other = await w.bring(lent, sam_account, tom, tom_account)  # Tom learns nothing of Vera
    assert (other["outcome"], other["reason"]) == ("rejected", "no_such_code")
    assert (await w.read(lent, LINKS))["payload"]["items"] == []

    owner = await w.sign_in("vera", ADA)
    opened = await w.bring(tom, tom_account, owner, vera_account)
    assert opened["outcome"] == "complete"
    shown = await w.open_link(owner)
    await w.do(owner, "refuse_link", shown["id"], revision=shown["revision"])

    # Once nobody is left who could take it out, it stands for itself.
    assert (await w.do(owner, "unlink", vera_account))["outcome"] == "complete"
    alone = await w.sign_in("vera", BEN)
    assert (await w.bring(tom, tom_account, alone, sam_account))["outcome"] == "complete"


async def test_who_manages_access_can_take_the_other_out_though_registered_later(world):
    await world.manage("ben")
    ben = await world.sign_in("ben", BEN, passkey=True)
    await world.bring(ben, world.ben_account, world.ada, world.ada_account)
    await world.approve(world.ada)
    assert (await world.approve(ben))["state"] == "linked"
    older = await world.sign_in("ben", ADA, passkey=True)
    assert (await world.do(older, "unlink", world.ben_account))["reason"] == "account_not_proved"
    manager = await world.sign_in("ben", BEN, passkey=True)
    assert (await world.do(manager, "unlink", world.ada_account))["outcome"] == "complete"


async def test_a_session_ends_with_its_account_while_the_sign_in_service_is_away(world):
    second = Identifier("discord", "user_id", "42")
    other = await world.account("ada", second)
    lent = await world.sign_in("ada", second)
    passkey = await world.sign_in("ada", None, passkey=True)
    world.sessions.strong.clear()  # so a code still is fresh proof

    async def _away(**_kwargs: Any) -> Any:
        return unavailable("down")

    whole, world.registry.drop_sessions = world.registry.drop_sessions, _away
    op_id = str(uuid4())
    assert (await world.do(lent, "unlink", other, op_id=op_id))["outcome"] == "incomplete"
    assert await world.read(lent, ACCOUNTS) == {"error": "unauthorized"}
    mine = f"{OPERATIONS}/{op_id}"
    for token in (world.ada, passkey):  # opened another way, so still the person's
        assert (await world.read(token, mine))["payload"]["outcome"] == "incomplete"

    world.registry.drop_sessions = whole
    await world.services.reconcile()
    back = await world.sign_in("ada", ADA)
    assert (await world.read(back, mine))["payload"]["outcome"] == "complete"


async def _second_approval_while_away(w: LinkWorld) -> tuple[str, dict[str, Any]]:
    await w.bring(w.ben, w.ben_account, w.ada, w.ada_account)
    await w.approve(w.ada)
    link, op_id = await w.open_link(w.ben), str(uuid4())
    w.registry.down = True
    answer = await w.do(w.ben, "approve_link", link["id"], revision=link["revision"], op_id=op_id)
    w.registry.down = False
    assert answer["outcome"] == "incomplete"
    return f"{OPERATIONS}/{op_id}", answer


async def test_an_approval_nora_carries_out_later_reads_as_linked(world):
    path, _ = await _second_approval_while_away(world)
    assert (await world.read(world.ben, path))["payload"]["outcome"] == "incomplete"
    await world.services.reconcile()
    settled = await world.portal.settled(
        "ben", await _recorded(world, "ben", path.rsplit("/", 1)[1]))
    assert (settled.outcome.value, settled.state) == ("complete", "linked")


async def _recorded(w: LinkWorld, person: str, op_id: str) -> Any:
    """The operation as its actor's record has it, whose own session the link may have ended."""
    record = await w.bindings.operation(journal_id(person, UUID(op_id)))
    return from_record(record)


async def test_an_approval_nobody_could_carry_out_in_time_says_that_it_lapsed(world):
    path, answer = await _second_approval_while_away(world)
    world.ahead = timedelta(minutes=15)
    read = (await world.read(world.ben, path))["payload"]
    assert (read["outcome"], read["reason"]) == ("rejected", "link_lapsed")
    again = await world.do(world.ben, "approve_link", answer["subject"], op_id=answer["id"],
                           revision="another")
    assert again["reason"] == "operation_conflict"
    assert await world.holder_of(BEN) == "ben"


async def test_an_approval_that_was_not_recorded_is_unavailable(world):
    await world.bring(world.ben, world.ben_account, world.ada, world.ada_account)
    link = await world.open_link(world.ada)

    async def _away(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("down")

    whole, world.links.decide = world.links.decide, _away
    answer = await world.do(world.ada, "approve_link", link["id"], revision=link["revision"])
    assert answer["outcome"] == "unavailable"
    world.links.decide = whole
    assert (await world.open_link(world.ada))["brought"]["approved"] is False


async def test_a_request_refused_for_good_is_closed_and_not_shown_with_two_approvals(world):
    await world.bring(world.ben, world.ben_account, world.ada, world.ada_account)
    await world.approve(world.ada)
    link = await world.open_link(world.ben)
    await world.manage("ada")  # what both would have agreed to is no longer what it does
    answer = await world.do(world.ben, "approve_link", link["id"], revision=link["revision"])
    assert (answer["outcome"], answer["reason"]) == ("rejected", "stale_revision")
    for token in (world.ada, world.ben):
        assert (await world.read(token, LINKS))["payload"]["items"] == []
    await world.services.reconcile()
    assert await world.holder_of(BEN) == "ben"


def _says(person: str, room: str) -> Statement:
    return Statement(Identity(person), Action.VIEW, room_address("signal", room), Effect.ALLOW,
                     authored())


async def test_where_not_every_room_is_known_the_link_is_whole_at_once(world):
    """Whoever joins two people moves what each holds, and asks of no room whether it is there."""
    for person in ("ada", "ben"):
        assert (await world.bindings.set_membership(
            person_id=person, scope=Scope(ScopeKind.ROOM, f"discord/unlisted/{person}"),
            member=True, source="sync")).status is OutcomeStatus.COMPLETE
        await world.statements.change(add=[_says(person, person)], operation_id=f"of-{person}")
    await world.bring(world.ben, world.ben_account, world.ada, world.ada_account)
    await world.approve(world.ada)
    world.services.topology.partial = True
    answer = await world.approve(world.ben)
    assert (answer["outcome"], answer["reason"]) == ("complete", None)
    [stays] = {await world.holder_of(ADA), await world.holder_of(BEN)}
    for person in ("ada", "ben"):
        assert not await world.bindings.identity_held(person)
    assert set(await world.statements.all_statements()) == {
        _says(stays, "ada"), _says(stays, "ben")}
    lists = await world.bindings.memberships_for(stays)
    assert {(one.scope.id, one.state) for one in lists} == {
        (f"discord/unlisted/{person}", MembershipState.MEMBER) for person in ("ada", "ben")}
    assert not await world.bindings.incomplete_operations()


async def test_a_link_is_incomplete_until_nora_has_ended_the_sessions_of_the_other(world):
    await world.bring(world.ben, world.ben_account, world.ada, world.ada_account)
    await world.approve(world.ada)

    async def _away(**_kwargs: Any) -> Any:
        return unavailable("down")

    whole, world.registry.drop_sessions = world.registry.drop_sessions, _away
    answer = await world.approve(world.ben)
    assert (answer["outcome"], answer["reason"]) == ("incomplete", None)
    [stays] = {await world.holder_of(ADA), await world.holder_of(BEN)}
    assert await world.bindings.identity_held(stays)  # joined, and nobody acts as them yet
    recorded = await _recorded(world, "ben", answer["id"])
    assert (await world.portal.settled("ben", recorded)).outcome.value == "incomplete"

    world.registry.drop_sessions = whole
    await world.services.reconcile()
    assert not await world.bindings.identity_held(stays)
    settled = await world.portal.settled("ben", recorded)
    assert (settled.outcome.value, settled.state) == ("complete", "linked")


@pytest.mark.parametrize("label", [
    "+852 9000 0102", "(852) 9000-0102", "９０００ ０１０２", "mobile 9.0.0.0.0.1.0.2", "9000010"])
async def test_a_label_that_spells_a_number_is_not_shown(world, label):
    phone = Identifier("signal", "phone", "+85290000102")
    account = await world.account("cat", phone, label=label)
    cat = await world.sign_in("cat", phone)
    await world.bring(cat, account, world.ada, world.ada_account)
    assert (await world.open_link(world.ada))["asked"]["label"] == "…0102"


async def test_a_label_with_a_few_digits_is_shown_unless_they_are_the_identifier(world):
    for identifier, label, shown in (
            (Identifier("telegram", "user_id", "5512"), "old 5 5 1 2", None),
            (Identifier("telegram", "user_id", "5513"), "Phone 2 of 3", "Phone 2 of 3")):
        person = f"holder-{identifier.value}"
        account = await world.account(person, identifier, label=label)
        token = await world.sign_in(person, identifier)
        opened = await world.bring(token, account, world.ada, world.ada_account)
        items = (await world.read(world.ada, LINKS))["payload"]["items"]
        [link] = [item for item in items if item["id"] == opened["link"]]
        assert link["asked"]["label"] == shown


async def test_a_code_and_a_session_stand_for_the_account_as_it_was(world):
    code = (await world.do(world.ben, "link_code", world.ben_account))["code"]
    await world.bindings.bind_identifiers(  # Ben's still, but not what was proved
        account_id=world.ben_account,
        identifiers=frozenset({Identifier("telegram", "user_id", "3002")}))
    dead = await world.do(world.ada, "link", world.ada_account, code=code)
    assert (dead["outcome"], dead["reason"]) == ("rejected", "no_such_code")
    old = await world.do(world.ben, "link_code", world.ben_account)
    assert (old["outcome"], old["reason"]) == ("rejected", "account_not_proved")
    again = await world.sign_in("ben", BEN)
    assert (await world.do(again, "link_code", world.ben_account))["code"]


async def test_without_a_key_no_code_is_offered_made_or_taken(aiohttp_client):
    world = await LinkWorld(code_key=b"").open(aiohttp_client)
    account = await world.account("ada", ADA)
    ada = await world.sign_in("ada", ADA)
    [item] = (await world.read(ada, ACCOUNTS))["payload"]["items"]
    assert (item["can"], item["reason"]) == (["unlink"], "linking_not_set_up")
    for kind, said in (("link_code", {}), ("link", {"code": "0000-0000-0000"})):
        refused = await world.do(ada, kind, account, **said)
        assert (refused["outcome"], refused["reason"]) == ("rejected", "linking_not_set_up")


async def test_a_list_asks_each_store_as_often_for_many_as_for_one(world, monkeypatch):
    calls: Counter[str] = Counter()

    def _count(store: Any, name: str) -> None:
        whole = getattr(store, name)

        async def _counted(*args: Any, **kwargs: Any) -> Any:
            calls[name] += 1
            return await whole(*args, **kwargs)

        monkeypatch.setattr(store, name, _counted)

    for store, names in (
            (world.bindings, ("bound_accounts", "accounts_for", "record_for", "account_record")),
            (world.links, ("open_for", "that_brought", "get")),
            (world.statements, ("all_statements",))):
        for name in names:
            _count(store, name)

    async def _asked(path: str) -> dict[str, int]:
        calls.clear()
        assert (await world.read(world.ada, path))["outcome"] == "ok"
        return dict(calls)

    async def _more(n: int) -> None:
        extra = Identifier("telegram", "user_id", f"77{n}")
        await world.account("ada", Identifier("discord", "user_id", f"88{n}"))
        account = await world.account(f"friend-{n}", extra)
        token = await world.sign_in(f"friend-{n}", extra)
        await world.bring(token, account, world.ada, world.ada_account)

    await _more(1)
    one = [await _asked(path) for path in (ACCOUNTS, LINKS)]
    for n in range(2, 5):
        await _more(n)
    assert [await _asked(path) for path in (ACCOUNTS, LINKS)] == one
    # One `bound_accounts` is the door asking whether the session's account is still the person's.
    assert one == [
        {"bound_accounts": 2, "all_statements": 1, "that_brought": 1},
        {"open_for": 1, "bound_accounts": 2, "all_statements": 1}]
