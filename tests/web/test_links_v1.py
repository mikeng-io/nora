"""Linking and unlinking through the public door (`docs/design/identity/linking.md`), over the
real link service: what each side proves, sees and may do, and what a code gives away."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest

from nora.domain.account_linking import ConsentSurface
from nora.domain.identity import Identifier
from nora.domain.managed import OperationJournalState, OutcomeStatus, unavailable
from nora.domain.management import LinkSide
from nora.people.app.holder_link import HolderProof
from tests.web.link_door_helpers import ACCOUNTS, LINKS, OPERATIONS, LinkWorld

ADA = Identifier("discord", "user_id", "1001")
ADA_2 = Identifier("telegram", "user_id", "1002")
BEN = Identifier("signal", "uuid", "b0000001-0000-4000-8000-000000000001")
BEN_PHONE = Identifier("signal", "phone", "+85290000102")
CAT = Identifier("telegram", "user_id", "3001")


@pytest.fixture
async def world(aiohttp_client: Any) -> LinkWorld:
    """Ada registered first, then Ben, then Cat; each is signed in with their own account."""
    w = await LinkWorld().open(aiohttp_client)
    w.ada_account = await w.account("ada", ADA, label="Ada's Discord")
    w.ben_account = await w.account("ben", BEN, BEN_PHONE)
    w.cat_account = await w.account("cat", CAT)
    w.ada, w.ben = await w.sign_in("ada", ADA), await w.sign_in("ben", BEN)
    w.cat = await w.sign_in("cat", CAT)
    return w


async def _requested(w: LinkWorld) -> dict[str, Any]:
    """Ben asked for a code and Ada brought it."""
    return await w.bring(w.ben, w.ben_account, w.ada, w.ada_account)


async def test_both_approvals_link_the_accounts_and_end_the_retired_identitys_sessions(world):
    opened = await _requested(world)
    assert (opened["outcome"], opened["reason"]) == ("complete", None)
    shown = await world.open_link(world.ada)
    assert shown["id"] == opened["link"] and shown["state"] == "open"
    assert shown["asked"] == {
        "platform": "signal", "label": "…0102", "yours": False, "approved": False}
    assert shown["brought"] == {
        "platform": "discord", "label": "Ada's Discord", "yours": True, "approved": False}
    assert shown["effect"]["survivor"] == "brought"  # Ada was registered first

    first = await world.approve(world.ada)
    assert (first["outcome"], first["state"]) == ("complete", "waiting")
    assert await world.holder_of(BEN) == "ben"
    assert (await world.open_link(world.ben))["brought"]["approved"] is True

    second = await world.approve(world.ben)
    assert (second["outcome"], second["state"]) == ("complete", "linked")
    assert await world.holder_of(BEN) == "ada"
    assert (await world.read(world.ben, LINKS)) == {"error": "unauthorized"}
    accounts = (await world.read(world.ada, ACCOUNTS))["payload"]["items"]
    assert {a["id"] for a in accounts} == {world.ada_account, world.ben_account}
    assert (await world.read(world.ada, LINKS))["payload"]["items"] == []


async def test_a_forwarded_code_links_nothing_and_its_holder_can_refuse_the_stranger(world):
    code = (await world.do(world.ben, "link_code", world.ben_account))["code"]
    stranger = await world.do(world.cat, "link", world.cat_account, code=code)
    assert stranger["outcome"] == "complete"
    assert (await world.approve(world.cat))["state"] == "waiting"
    assert await world.holder_of(CAT) == "cat"

    seen = await world.open_link(world.ben)
    assert seen["brought"]["platform"] == "telegram"
    refused = await world.do(world.ben, "refuse_link", seen["id"], revision=seen["revision"])
    assert refused["outcome"] == "complete"
    for token in (world.ben, world.cat):
        assert (await world.read(token, LINKS))["payload"]["items"] == []
    late = await world.do(world.ben, "approve_link", seen["id"], revision=seen["revision"])
    assert (late["outcome"], late["reason"]) == ("rejected", "no_such_link")
    assert await world.holder_of(BEN) == "ben"


@pytest.mark.parametrize("dead", ["used", "lapsed", "changed hands", "suspended"])
async def test_a_dead_code_is_answered_exactly_as_one_never_made(world, dead):
    code = (await world.do(world.ben, "link_code", world.ben_account))["code"]
    if dead == "used":
        assert (await world.do(world.cat, "link", world.cat_account, code=code))["link"]
    elif dead == "lapsed":
        world.ahead = timedelta(minutes=15)
    elif dead == "changed hands":
        await world.bindings.revoke_binding(account=BEN)
    else:
        await world.registry.set_state(external_id="ben", active=False)
    answers = []
    for tried in (code, "0000-0000-0000", "nonsense"):
        answer = await world.do(world.ada, "link", world.ada_account, code=tried)
        answers.append({k: v for k, v in answer.items() if k != "id"})
    assert answers[0] == answers[1] == answers[2]
    assert (answers[0]["outcome"], answers[0]["reason"]) == ("rejected", "no_such_code")


async def test_a_code_is_read_however_it_was_typed(world):
    code = (await world.do(world.ben, "link_code", world.ben_account))["code"]
    typed = f" {code.lower().replace('-', ' ').replace('1', 'l').replace('0', 'o')} "
    assert (await world.do(world.ada, "link", world.ada_account, code=typed))["link"]


async def test_a_code_brought_by_its_own_identity_opens_nothing_and_stays_live(world):
    other = Identifier("discord", "user_id", "2002")
    second = await world.account("ben", other)
    code = (await world.do(world.ben, "link_code", world.ben_account))["code"]
    own = await world.do(await world.sign_in("ben", other), "link", second, code=code)
    assert (own["outcome"], own["reason"]) == ("rejected", "own_code")
    assert (await world.read(world.ben, LINKS))["payload"]["items"] == []
    assert (await world.do(world.ada, "link", world.ada_account, code=code))["link"]


async def test_an_account_that_changed_after_an_approval_is_not_linked(world):
    await _requested(world)
    assert (await world.approve(world.ada))["state"] == "waiting"
    link = await world.open_link(world.ben)
    ben = world.bindings.accounts[world.ben_account]
    await world.bindings.bind_identifiers(  # the account's record moved on
        account_id=ben.account_id,
        identifiers=frozenset({Identifier("signal", "phone", "+85290000105")}))
    again = await world.sign_in("ben", BEN)
    late = await world.do(again, "approve_link", link["id"], revision=link["revision"])
    assert (late["outcome"], late["reason"]) == ("rejected", "stale_revision")
    assert await world.holder_of(BEN) == "ben" and not world.bindings.aliases


async def test_of_two_requests_for_one_account_only_the_first_carried_out_moves_it(world):
    await _requested(world)
    code = (await world.do(world.ben, "link_code", world.ben_account))["code"]
    assert (await world.do(world.cat, "link", world.cat_account, code=code))["link"]
    assert (await world.approve(world.ada))["state"] == "waiting"
    assert (await world.approve(world.cat))["state"] == "waiting"
    for link in (await world.read(world.ben, LINKS))["payload"]["items"][:2]:
        await world.do(world.ben, "approve_link", link["id"], revision=link["revision"])
    assert await world.holder_of(BEN) == "ada" and await world.holder_of(CAT) == "cat"
    assert (await world.read(world.cat, LINKS))["payload"]["items"] == []


async def _acts(w: LinkWorld, token: str) -> dict[str, tuple[list[str], str | None]]:
    items = (await w.read(token, ACCOUNTS))["payload"]["items"]
    return {a["id"]: (a["can"], a["reason"]) for a in items}


async def test_an_account_says_why_it_cannot_be_linked(world):
    steam = await world.account("ada", Identifier("steam", "steam_id", "4001"))
    await world.manage("ada")
    by_code = await _acts(world, world.ada)
    assert by_code == {world.ada_account: (["unlink"], "second_factor_needed"),
                       steam: ([], "account_not_linkable")}
    passkey = await world.sign_in("ada", None, passkey=True)
    assert (await _acts(world, passkey))[world.ada_account] == (["link"], None)


async def test_a_request_offers_the_survivors_its_viewer_may_name(world):
    await _requested(world)
    link = await world.open_link(world.ada)
    assert link["survivors"] == ["asked", "brought"]
    await world.account("ada", ADA_2)
    elsewhere = await world.sign_in("ada", ADA_2)
    assert (await world.open_link(elsewhere))["survivors"] == []
    await world.manage("ben")
    assert (await world.open_link(world.ada))["survivors"] == ["asked"]
    assert (await world.open_link(world.ben))["survivors"] == []  # by code, no second factor


async def test_a_side_is_given_only_with_the_account_the_session_was_opened_with(world):
    other = await world.account("ada", ADA_2)
    for kind, said in (("link_code", {}), ("link", {"code": "0000-0000-0000"})):
        refused = await world.do(world.ada, kind, other, **said)
        assert (refused["outcome"], refused["reason"]) == ("rejected", "account_not_proved")
    assert await _acts(world, world.ada) == {
        world.ada_account: (["link", "unlink"], None), other: ([], "account_not_proved")}

    await _requested(world)
    link = await world.open_link(world.ada)
    for kind in ("approve_link", "refuse_link"):
        elsewhere = await world.do(
            await world.sign_in("ada", ADA_2), kind, link["id"], revision=link["revision"])
        assert elsewhere["reason"] == "account_not_proved"
    foreign = await world.do(world.ada, "link_code", world.ben_account)
    invented = await world.do(world.ada, "link_code", str(uuid4()))
    assert foreign["reason"] == invented["reason"] == "no_such_account"


async def test_two_administrators_link_with_a_passkey_and_never_without(world):
    for person in ("ada", "ben"):
        await world.manage(person)
    refused = await world.do(world.ada, "link_code", world.ada_account)
    assert (refused["outcome"], refused["reason"]) == ("rejected", "second_factor_needed")

    # A passkey stands for any account of theirs, whichever way the session was opened.
    ada = await world.sign_in("ada", None, passkey=True)
    ben = await world.sign_in("ben", None, passkey=True)
    assert (await world.bring(ben, world.ben_account, ada, world.ada_account))["link"]
    link = await world.open_link(ada)
    chosen = await world.do(
        ada, "choose_survivor", link["id"], revision=link["revision"], survivor="asked")
    assert chosen["outcome"] == "complete"
    assert (await world.approve(ada))["state"] == "waiting"
    assert (await world.approve(ben))["state"] == "linked"
    assert await world.holder_of(ADA) == "ben"


async def test_the_only_administrator_survives_and_approves_from_no_chat(world):
    await world.manage("ben")  # registered after Ada
    ben = await world.sign_in("ben", BEN, passkey=True)
    assert (await world.bring(ben, world.ben_account, world.ada, world.ada_account))["link"]
    link = await world.open_link(world.ada)
    assert link["effect"]["survivor"] == "asked"
    refused = await world.do(
        world.ada, "choose_survivor", link["id"], revision=link["revision"], survivor="brought")
    assert (refused["outcome"], refused["reason"]) == ("rejected", "survivor_not_allowed")

    chat = HolderProof(BEN, "ben", "synthetic-daemon", ConsentSurface.SIGNAL_PRIVATE, world.now())
    said = {"request_id": link["id"], "effect_id": link["revision"], "approve": True}
    from_chat = await world.holder.decide_shown(chat, operation_id="op-chat", **said)
    assert from_chat.outcome.detail == "second-factor-needed"
    ada_chat = HolderProof(ADA, "ada", "synthetic", ConsentSurface.DISCORD_REAUTH, world.now())
    allowed = await world.holder.decide_shown(ada_chat, operation_id="op-ada", **said)
    assert allowed.outcome.status is OutcomeStatus.COMPLETE


async def test_another_survivor_voids_the_approvals_and_every_challenge_sent_before(world):
    await _requested(world)
    before = await world.open_link(world.ada)
    sent = await world.links.challenge(before["id"], side=LinkSide.RECEIVING)
    assert (await world.approve(world.ada))["state"] == "waiting"
    chosen = await world.do(
        world.ben, "choose_survivor", before["id"], revision=before["revision"], survivor="asked")
    assert chosen["outcome"] == "complete"

    after = await world.open_link(world.ada)
    assert after["effect"]["survivor"] == "asked" and after["revision"] != before["revision"]
    assert not after["asked"]["approved"] and not after["brought"]["approved"]
    stale = await world.do(world.ben, "approve_link", before["id"], revision=before["revision"])
    assert (stale["outcome"], stale["reason"]) == ("rejected", "stale_revision")
    replayed = await world.holder.decide_from_transport(
        sender=frozenset({BEN}), issuer="synthetic-daemon",
        timestamp_ms=int(world.now().timestamp() * 1000), request_id=before["id"], nonce=sent,
        approve=True)
    assert replayed.status is OutcomeStatus.DENIED
    assert (await world.approve(world.ada))["state"] == "waiting"
    assert (await world.approve(world.ben))["state"] == "linked"
    assert await world.holder_of(ADA) == "ben"


async def test_an_account_there_before_the_link_unlinks_one_brought_in_and_never_the_reverse(
    world,
):
    await _requested(world)
    await world.approve(world.ada)
    await world.approve(world.ben)
    late = await world.account("ada", ADA_2)  # held only after the link
    brought = await world.sign_in("ada", BEN)
    for token, target in ((brought, world.ada_account), (brought, late),
                          (await world.sign_in("ada", ADA_2), world.ben_account)):
        refused = await world.do(token, "unlink", target)
        assert (refused["outcome"], refused["reason"]) == ("rejected", "account_not_proved")
    assert await world.holder_of(BEN) == "ada"

    ended = await world.do(world.ada, "unlink", world.ben_account)
    assert ended["outcome"] == "complete"
    assert await world.holder_of(BEN) is None and await world.holder_of(ADA) == "ada"
    for token in (world.ada, brought):
        assert (await world.read(token, ACCOUNTS)) == {"error": "unauthorized"}


async def test_a_passkey_alone_names_no_account_and_unlinks_none(world):
    token = await world.sign_in("ada", None, passkey=True)
    refused = await world.do(token, "unlink", world.ada_account)
    assert (refused["outcome"], refused["reason"]) == ("rejected", "account_not_proved")
    assert await world.holder_of(ADA) == "ada"


async def test_the_brought_in_account_unlinks_itself(world):
    await _requested(world)
    await world.approve(world.ada)
    await world.approve(world.ben)
    assert (await world.do(
        await world.sign_in("ada", BEN), "unlink", world.ben_account))["outcome"] == "complete"
    assert await world.holder_of(BEN) is None and await world.holder_of(ADA) == "ada"


async def test_nobody_else_learns_of_a_request_and_its_operations_answer_as_for_none(world):
    link = (await _requested(world))["link"]
    assert (await world.read(world.ben, f"{LINKS}/{link}"))["outcome"] == "ok"
    seen = await world.read(world.cat, f"{LINKS}/{link}")
    invented = await world.read(world.cat, f"{LINKS}/{uuid4()}")
    assert (seen["outcome"], seen["payload"]) == (invented["outcome"], invented["payload"])
    assert seen["outcome"] == "nothing_found"
    assert (await world.read(world.cat, LINKS))["payload"]["items"] == []
    revision = (await world.open_link(world.ada))["revision"]
    for target in (link, str(uuid4())):
        answer = await world.do(world.cat, "approve_link", target, revision=revision)
        assert (answer["outcome"], answer["reason"]) == ("rejected", "no_such_link")


async def test_every_link_operation_needs_a_recent_proof(world):
    old = await world.sign_in("ada", ADA, ago=timedelta(minutes=6))
    for kind, said in (
        ("link_code", {}), ("link", {"code": "x"}), ("unlink", {}),
        ("approve_link", {"revision": "r"}), ("refuse_link", {"revision": "r"}),
        ("choose_survivor", {"revision": "r", "survivor": "asked"}),
    ):
        answer = await world.do(old, kind, world.ada_account, **said)
        assert answer == {"error": "fresh_proof_required", "step": "sign_in"}
    assert (await world.do(world.ada, "link_code", world.ada_account))["code"]


async def test_a_code_is_in_its_own_operations_answers_and_in_no_record_log_or_metric(
        world, caplog):
    op_id = str(uuid4())
    with caplog.at_level(logging.DEBUG):
        first = await world.do(world.ben, "link_code", world.ben_account, op_id=op_id)
        assert await world.do(world.ben, "link_code", world.ben_account, op_id=op_id) == first
        read_back = (await world.read(world.ben, f"{OPERATIONS}/{op_id}"))["payload"]
        assert read_back == {**first, "code": None, "until": None}
        opened_id = str(uuid4())
        opened = await world.do(
            world.ada, "link", world.ada_account, op_id=opened_id, code=first["code"])
        other = await world.do(
            world.ada, "link", world.ada_account, op_id=opened_id, code="0000-0000-0000")
    again = await world.do(world.ben, "link_code", world.ben_account, op_id=op_id)
    assert first["until"] is not None  # and used now, so it is not shown again
    assert again == {**first, "code": None, "until": None}
    read_back = (await world.read(world.ada, f"{OPERATIONS}/{opened_id}"))["payload"]
    assert read_back == opened and opened["link"]
    assert (other["outcome"], other["reason"]) == ("rejected", "operation_conflict")
    stored = repr(world.bindings.operations) + repr(world.links.requests)
    for written in (first["code"], first["code"].replace("-", "")):
        for kept in (stored, caplog.text, world.metrics.render()):
            assert written not in kept


async def test_a_label_that_holds_an_identifier_is_never_shown(world):
    number = Identifier("whatsapp", "phone", "+85290000104")
    account = await world.account("dan", number, label="mine +85290000104")
    dan = await world.sign_in("dan", number)
    assert (await world.bring(dan, account, world.ada, world.ada_account))["link"]
    shown = (await world.open_link(world.ada))["asked"]
    assert (shown["platform"], shown["label"]) == ("whatsapp", "…0104")


async def test_what_cannot_be_read_is_unavailable_and_never_empty(world):
    await _requested(world)
    world.statements.down = True
    accounts = await world.read(world.ada, ACCOUNTS)
    assert accounts["outcome"] == "ok" and accounts["from"]["complete"] is False
    assert [(a["can"], a["reason"]) for a in accounts["payload"]["items"]] == [(None, None)]
    assert (await world.do(world.ada, "link_code", world.ada_account))["outcome"] == "unavailable"
    world.statements.down = False

    async def _down(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("down")

    world.links.open_for = _down
    assert (await world.read(world.ada, LINKS))["outcome"] == "unavailable"


async def test_approvals_given_while_kratos_is_away_are_carried_out_once_it_is_back(world):
    await _requested(world)
    await world.approve(world.ada)
    link = await world.open_link(world.ben)
    world.registry.down = True
    answer = await world.do(world.ben, "approve_link", link["id"], revision=link["revision"])
    assert answer["outcome"] == "incomplete" and await world.holder_of(BEN) == "ben"
    await world.services.reconcile()
    assert await world.holder_of(BEN) == "ben"
    world.registry.down = False
    await world.services.reconcile()
    assert await world.holder_of(BEN) == "ada"


async def test_an_unlink_cut_off_half_way_is_incomplete_and_finished_later(world):
    async def _away(**_kwargs: Any) -> Any:
        return unavailable("down")

    whole, world.registry.drop_sessions = world.registry.drop_sessions, _away
    answer = await world.do(world.ada, "unlink", world.ada_account)
    assert answer["outcome"] == "incomplete" and await world.holder_of(ADA) is None
    world.registry.drop_sessions = whole
    await world.services.reconcile()
    assert (await world.read(world.ada, ACCOUNTS)) == {"error": "unauthorized"}
    unfinished = [r for r in world.bindings.operations.values()
                  if r.state is not OperationJournalState.COMPLETE]
    assert unfinished == []
