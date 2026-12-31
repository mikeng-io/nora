"""Integration: a person's own passkeys and second factor through the real public door, against
the real pinned Kratos v26.2.0 on the configuration committed in `deploy/ory`.

The device is software and answers WebAuthn as a browser does; everything between it and
Kratos is Nora's own code. One Kratos serves the file; each test admits its own people.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import Any

import pytest

from nora.domain.access_contract import Action, Effect, Identity
from nora.domain.api import Caller, CallerKind, OperationOutcome
from nora.domain.changes import management_notice
from nora.domain.identity import Identifier
from nora.domain.managed import (
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
    unavailable,
)
from nora.infra.ory import KratosProofClient
from nora.people import GrantOperations
from nora.people.adapters.file_backend import FileTopologySource
from nora.people.adapters.kratos_proofs import KratosProofAuthority
from nora.people.app.grant_operations import StatementAsked
from nora.people.app.managed import ManagedServices
from nora.people.app.management_reach import NOTHING_STANDS, resource_id, scope_of
from nora.policy import Conversation, Policy
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed_registry import FakeLinkRequests
from tests.integration.managed_ory import kratos_service
from tests.integration.own_proofs_world import (
    NOWHERE,
    OPERATIONS,
    ORIGIN,
    UNIT,
    World,
    add_passkey,
    add_second_factor,
    needs,
    next_code,
    prove_with,
    served,
    sign_in_with,
)
from tests.integration.passkey_device import PasskeyDevice
from tests.integration.test_person_caller_ory import _totp_code

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def kratos_urls() -> Iterator[tuple[str, str]]:
    with kratos_service() as kratos:
        yield kratos.public_url, kratos.admin_url


@pytest.fixture
async def world(kratos_urls: tuple[str, str]) -> AsyncIterator[World]:
    async for made in served(*kratos_urls):
        yield made


async def test_a_passkey_is_added_shown_to_its_holder_and_signs_them_in(world: World) -> None:
    name, browser = await world.person()
    assert await browser.proofs() == []
    before = await world.sessions(name)
    device = await add_passkey(browser)
    (shown,) = await browser.proofs()
    assert set(shown) == {"id", "kind", "label", "added_at", "removable", "reason"}
    assert (shown["kind"], shown["label"], shown["removable"]) == ("passkey", None, True)
    assert await world.sessions(name) == before  # Nora's own sessions for it are ended

    elsewhere = world.stranger()
    status, body = await sign_in_with(elsewhere, device)
    assert (status, set(body)) == (200, {"expires_at"})
    status, me = await elsewhere.ask("GET", "/v1/management/identities")
    assert me["payload"]["items"][0]["id"] == name
    # The passkey is this session's fresh proof too; the code the first one began with is not.
    assert (await browser.step("new-proof", kind="passkey")) == (
        403, needs("passkey"))
    assert (await elsewhere.step("new-proof", kind="passkey"))[0] == 200


async def test_a_used_ceremony_a_wrong_origin_and_an_unknown_passkey_read_alike(
    world: World,
) -> None:
    name, browser = await world.person()
    device = await add_passkey(browser)
    _, opened = await world.stranger().step("passkey")
    ceremony, options = opened["ceremony"], opened["options"]
    assert options["userVerification"] == "required" and "allowCredentials" not in options
    answered = device.get(options)
    elsewhere = PasskeyDevice("https://portal.example", key=device.key,
                              credential=device.credential, user_handle=device.user_handle)
    untouched = PasskeyDevice(ORIGIN, verifies=False, key=device.key,
                              credential=device.credential, user_handle=device.user_handle)
    unknown = PasskeyDevice(ORIGIN, user_handle="bm9ib2R5")
    refused = (401, {"error": "unauthorized"})
    before = await world.sessions(name)
    for wrong in (elsewhere.get(options), untouched.get(options), unknown.get(options)):
        assert await world.stranger().step(
            "passkey-session", ceremony=ceremony, credential=wrong) == refused
    assert await world.stranger().step(
        "passkey-session", ceremony=str(uuid.uuid4()), credential=answered) == refused

    used = {"ceremony": ceremony, "credential": answered}
    assert (await world.stranger(origin="https://portal.example").step(
        "passkey-session", **used)) == (403, {"error": "forbidden"})
    assert (await world.stranger().step("passkey-session", **used))[0] == 200
    again = world.stranger()
    assert await again.step("passkey-session", **used) == refused
    assert again.token is None and await world.sessions(name) == before + 1


async def test_kratos_itself_refuses_a_passkey_shown_on_another_site(
    world: World, kratos_urls: tuple[str, str],
) -> None:
    _, browser = await world.person()
    device = await add_passkey(browser)
    client = KratosProofClient(world.http, *kratos_urls)
    _, flow = await client.begin_sign_in()
    assert flow is not None and flow.options is not None
    device.origin = "https://portal.example"
    outcome, token = await client.sign_in(flow.flow_id, json.dumps(device.get(flow.options)))
    assert (outcome.status, token) == (OutcomeStatus.DENIED, None)


async def test_a_new_passkey_from_another_site_or_for_another_person_is_refused(
    world: World,
) -> None:
    _, browser = await world.person()
    _, other = await world.person()
    _, opened = await browser.step("new-proof", kind="passkey")
    ceremony, options = opened["ceremony"], opened["options"]
    assert options["authenticatorSelection"]["userVerification"] == "required"
    elsewhere = PasskeyDevice("https://portal.example").create(options)
    device = PasskeyDevice(ORIGIN)
    here = device.create(options)
    for asking, credential in ((browser, elsewhere), (other, here)):
        _, body = await asking.do("add_proof", subject=ceremony, credential=credential)
        assert (body["outcome"], body["payload"]["reason"]) == ("rejected", "proof_refused")
        assert await asking.proofs() == []
    _, body = await browser.do("add_proof", subject=ceremony, credential=here)
    assert body["outcome"] == "complete"
    assert (await sign_in_with(browser, device))[0] == 200  # the fresh proof is the passkey now
    _, body = await browser.do("add_proof", subject=ceremony, credential=here)
    assert (body["outcome"], body["payload"]["reason"]) == ("rejected", "proof_refused")
    assert len(await browser.proofs()) == 1


async def test_a_passkey_renews_the_session_it_is_shown_in_and_opens_no_other(
    world: World,
) -> None:
    name, browser = await world.person()
    device = await add_passkey(browser)
    other = await world.by_code(name)
    kept, before = browser.token, await world.sessions(name)
    sent = {"id": str(uuid.uuid4()), "kind": "turn_on_recognition"}
    assert await browser.ask("POST", OPERATIONS, sent) == (403, needs("passkey"))
    _, read = await browser.ask("GET", f"{OPERATIONS}/{sent['id']}")
    assert read["outcome"] == "nothing_found"

    status, body = await prove_with(browser, device)
    assert (status, set(body)) == (200, {"until"})
    assert browser.token == kept and await world.sessions(name) == before
    assert (await browser.step("new-proof", kind="passkey"))[0] == 200
    assert (await other.step("new-proof", kind="passkey")) == (403, needs("passkey"))


async def test_a_proof_of_somebody_else_or_one_used_before_renews_nothing(world: World) -> None:
    name, browser = await world.person()
    device = await add_passkey(browser)
    somebody, other = await world.person()
    theirs = await add_passkey(other)
    refused = (403, {"error": "refused"})
    before = await world.sessions(name), await world.sessions(somebody)
    assert await prove_with(browser, theirs) == refused
    _, opened = await browser.step("passkey")
    shown = {"kind": "passkey", "ceremony": opened["ceremony"]}
    untouched = PasskeyDevice(ORIGIN, verifies=False, key=device.key,
                              credential=device.credential, user_handle=device.user_handle)
    assert await browser.step(
        "proof", **shown, credential=untouched.get(opened["options"])) == refused
    assert (await browser.step("new-proof", kind="passkey"))[0] == 403
    shown["credential"] = device.get(opened["options"])
    assert (await world.stranger().step("proof", **shown))[0] == 401
    assert (await browser.step("proof", **shown))[0] == 200
    assert await browser.step("proof", **shown) == refused
    assert (await world.sessions(name), await world.sessions(somebody)) == before


async def test_a_proof_keeps_its_holders_word_for_as_long_as_it_is_held(world: World) -> None:
    name, browser = await world.person()
    device = await add_passkey(browser, label="  the blue phone ")
    await prove_with(browser, device)
    await add_second_factor(browser, label="\u624b\u6a5f")
    await prove_with(browser, device)
    await add_passkey(browser)
    words = {proof["label"]: proof["id"] for proof in await browser.proofs()}
    assert set(words) == {"the blue phone", "\u624b\u6a5f", None}
    _, body = await browser.do("remove_proof", subject=words["the blue phone"])
    assert body["outcome"] == "complete"
    assert {proof["label"] for proof in await browser.proofs()} == {"\u624b\u6a5f", None}
    _, identity = await world.admin.get_by_external_id(name)
    assert identity is not None and "the blue phone" not in str(identity.metadata_admin)
    for unfit in ("", "   ", "x" * 65, "two\nlines"):
        assert (await browser.do("add_proof", subject=str(uuid.uuid4()), code="123456",
                                 label=unfit))[0] == 400


async def test_another_persons_proof_reads_and_is_removed_like_one_that_does_not_exist(
    world: World,
) -> None:
    name, holder = await world.person()
    await add_passkey(holder)
    (theirs,) = await holder.proofs()
    _, asking = await world.person()
    answers = []
    for proof_id in (theirs["id"], "passkey:000000000000"):
        _, read = await asking.ask("GET", f"/v1/management/proofs/{proof_id}")
        _, removed = await asking.do("remove_proof", subject=proof_id)
        assert removed["payload"].pop("id") and removed["payload"].pop("subject") == proof_id
        answers.append([(a["outcome"], a["payload"]) for a in (read, removed)])
    assert answers[0] == answers[1]
    assert answers[0][0] == ("nothing_found", None)
    assert answers[0][1][1]["reason"] == "no_such_proof"
    assert await holder.proofs() == [theirs]
    assert world.told and set(world.told) == {management_notice("proofs", person=name)}


async def test_whoever_holds_a_management_action_keeps_their_last_proof(world: World) -> None:
    name, browser = await world.person()
    first = await add_passkey(browser)
    await sign_in_with(browser, first)
    await add_passkey(browser)
    await world.allow(name)
    one, two = await browser.proofs()
    assert (one["removable"], two["removable"]) == (True, True)
    # Both at once: one of them goes, and the one left stays.
    answers = await asyncio.gather(*(
        browser.do("remove_proof", subject=proof["id"]) for proof in (one, two)))
    outcomes = sorted((body["outcome"], body["payload"]["reason"]) for _, body in answers)
    assert outcomes == [("complete", None), ("rejected", "last_proof")]
    (left,) = await browser.proofs()
    assert (left["removable"], left["reason"]) == (False, "last_proof")


async def test_a_passkey_they_do_not_call_theirs_is_gone_before_they_manage_anything(
    world: World,
) -> None:
    keeper, keeping = await world.person()
    await add_passkey(keeping)
    await world.allow(keeper, Action.DELEGATE)
    topology = FileTopologySource(Policy(conversations=(
        Conversation(platform="signal", ids=frozenset({"hall"}), persons=None, unit=UNIT.key),)))
    services = ManagedServices(
        world.bindings, world.statements, FakeGrantStore(), topology, world.services.registry,
        FakeLinkRequests(), proofs=world.services.proofs)
    await services.authority.publish()
    name, browser = await world.person()
    own = await add_passkey(browser)
    (theirs,) = await browser.proofs()
    await prove_with(browser, own)
    lent = await add_passkey(browser)
    assert (await sign_in_with(world.stranger(), lent))[0] == 200
    _, (session, *_) = await world.authority.list_sessions(external_id=keeper)
    grants = GrantOperations(services=services, sessions=world.authority)

    async def give(*said: str) -> Any:
        answer = await grants.submit(
            Caller(CallerKind.PERSON, person_id=keeper, session_id=session.session_id),
            StatementAsked(uuid.uuid4(), "grant", Effect.ALLOW, Identity(name),
                           frozenset({Action.MANAGE_MEMBERS}), resource_id(UNIT), NOTHING_STANDS,
                           their_proofs=frozenset(said) or None))
        return answer.payload

    await world.bindings.set_membership(
        person_id=name, scope=scope_of(UNIT), member=True, source="test")
    asked = await give()
    assert asked.reason == "subject_proofs_unconfirmed" and len(asked.proofs) == 2
    given = await give(theirs["id"])
    assert (given.outcome, given.reason) == (OperationOutcome.COMPLETE, None)
    assert await world.sessions(name) == 0
    assert (await sign_in_with(world.stranger(), lent))[0] == 401
    back = world.stranger()
    assert (await sign_in_with(back, own))[0] == 200
    assert [proof["id"] for proof in await back.proofs()] == [theirs["id"]]


async def test_a_passkey_that_waited_while_its_person_was_given_something_to_manage_is_not_added(
    world: World,
) -> None:
    name, browser = await world.person()
    _, opened = await browser.step("new-proof", kind="passkey")
    made = PasskeyDevice(ORIGIN).create(opened["options"])
    async with world.bindings.person_lock(name):
        waiting = asyncio.create_task(browser.do(
            "add_proof", subject=opened["ceremony"], credential=made))
        await asyncio.sleep(0.5)
        assert not waiting.done()
        await world.allow(name)
        await world.services.registry.drop_sessions(external_id=name)
    _, body = await waiting
    assert body["outcome"] != "complete"
    _, held = await world.services.proofs.held(name)
    assert held == ()


async def test_somebody_who_manages_nothing_may_remove_their_last_proof(world: World) -> None:
    name, browser = await world.person()
    await world.allow(name, Action.VIEW)
    await sign_in_with(browser, await add_passkey(browser))
    (held,) = await browser.proofs()
    _, body = await browser.do("remove_proof", subject=held["id"])
    assert body["outcome"] == "complete" and await browser.proofs() == []


async def test_the_last_proof_stays_when_the_statements_cannot_be_read(
    world: World, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, browser = await world.person()
    await sign_in_with(browser, await add_passkey(browser))
    (held,) = await browser.proofs()

    async def _down() -> Any:
        raise RuntimeError("down")

    monkeypatch.setattr(world.statements, "all_statements", _down)
    _, body = await browser.do("remove_proof", subject=held["id"])
    assert body["outcome"] == "unavailable"
    assert await browser.proofs() == [{**held, "removable": None}]


async def test_a_second_factor_is_set_up_proves_again_once_per_code_and_goes(
    world: World,
) -> None:
    name, browser = await world.person()
    secret = await add_second_factor(browser)
    (held,) = await browser.proofs()
    assert (held["kind"], held["label"]) == ("second_factor", None)
    remove = {"subject": held["id"]}
    fresh = await world.by_code(name)
    assert await fresh.do("remove_proof", **remove) == (
        403, needs("second_factor"))
    refused = (403, {"error": "refused"})
    code = next_code(secret)
    proof = {"kind": "second_factor", "code": code}
    wrong = f"{(int(code) + 1) % 10**6:06d}"
    assert await fresh.step("proof", **{**proof, "code": wrong}) == refused
    kept, before = fresh.token, await world.sessions(name)
    status, body = await fresh.step("proof", **proof)
    assert (status, set(body)) == (200, {"until"}) and fresh.token == kept
    assert await world.sessions(name) == before  # this session holds the proof, no other does
    assert await fresh.step("proof", **proof) == refused  # a code counts once
    assert await fresh.step("new-proof", kind="second_factor") == refused  # one at a time
    _, body = await fresh.do("remove_proof", **remove)
    assert body["outcome"] == "complete" and await fresh.proofs() == []


async def test_guessing_a_second_factor_ends_even_with_the_right_code(world: World) -> None:
    name, browser = await world.person()
    secret = await add_second_factor(browser)
    right = next_code(secret)
    asking = await world.by_code(name)
    for guess in range(5):
        wrong = f"{(int(right) + 1 + guess) % 10**6:06d}"
        assert (await asking.step("proof", kind="second_factor", code=wrong))[0] == 403
    assert (await asking.step("proof", kind="second_factor", code=right))[0] == 403


async def test_the_code_that_sets_the_app_up_is_no_proof_on_top_of_that(world: World) -> None:
    name, browser = await world.person()
    _, opened = await browser.step("new-proof", kind="second_factor")
    code = _totp_code(str(opened["secret"]), time.time())
    _, body = await browser.do("add_proof", subject=opened["ceremony"], code=code)
    assert body["outcome"] == "complete"
    assert await (await world.by_code(name)).step(
        "proof", kind="second_factor", code=code) == (403, {"error": "refused"})


async def test_a_try_counts_and_a_code_is_used_up_only_once_kratos_answered(
    world: World, monkeypatch: pytest.MonkeyPatch,
) -> None:
    name, browser = await world.person()
    secret = await add_second_factor(browser)
    asking, shown = await world.by_code(name), {
        "kind": "second_factor", "code": next_code(secret)}
    with monkeypatch.context() as away:
        async def _away(*_: Any) -> Outcome:
            return unavailable("down")

        away.setattr(KratosProofClient, "prove_totp", _away)
        for _ in range(6):  # more than the tries there are
            assert (await asking.step("proof", **shown))[0] == 503
    assert (await asking.step("proof", **shown))[0] == 200


async def test_an_administrator_without_a_strong_proof_is_sent_to_the_host_for_every_act(
    world: World,
) -> None:
    name, browser = await world.person()
    _, opened = await browser.step("new-proof", kind="passkey")
    await world.allow(name)
    at_host = (403, {**needs("host_code"), "reason": "set_up_at_host"})
    assert await browser.step("new-proof", kind="passkey") == at_host
    assert await browser.step("proof", kind="code", challenge_id="any", code="123456") == at_host
    assert await browser.do(
        "add_proof", subject=opened["ceremony"],
        credential=PasskeyDevice(ORIGIN).create(opened["options"])) == at_host
    assert await browser.do("turn_on_social_reading") == at_host
    assert await browser.proofs() == []


async def test_one_answer_opens_one_session_however_often_and_however_spelled(
    world: World, monkeypatch: pytest.MonkeyPatch,
) -> None:
    name, browser = await world.person()
    device = await add_passkey(browser)
    before = await world.sessions(name)
    _, opened = await browser.step("passkey")
    flow, answered = uuid.UUID(opened["ceremony"]), device.get(opened["options"])

    ready = [await world.opener.open_session(external_id=name) for _ in range(8)]

    async def _taken(*_: Any) -> tuple[Outcome, Any]:
        # What Kratos does with one answer that comes several times at the same moment.
        return ready.pop()

    monkeypatch.setattr(KratosProofAuthority, "sign_in", _taken)
    answers = await asyncio.gather(*(
        world.stranger().step("passkey-session", ceremony=spelled, credential=answered)
        for spelled in (str(flow), str(flow).upper(), flow.hex, flow.hex.upper()) * 2))
    assert sorted(status for status, _ in answers) == [200] + [401] * 7
    assert await world.sessions(name) == before + 1


async def test_a_new_passkey_whose_device_did_not_check_its_owner_is_refused(
    world: World,
) -> None:
    _, browser = await world.person()
    _, opened = await browser.step("new-proof", kind="passkey")
    device = PasskeyDevice(ORIGIN, verifies=False)
    _, body = await browser.do(
        "add_proof", subject=opened["ceremony"], credential=device.create(opened["options"]))
    assert (body["outcome"], body["payload"]["reason"]) == ("rejected", "proof_refused")
    assert await browser.proofs() == []


async def test_removing_a_proof_ends_every_other_session_of_the_person(world: World) -> None:
    name, browser = await world.person()
    device = await add_passkey(browser)
    await sign_in_with(world.stranger(), device)
    await prove_with(browser, device)
    (held,) = await browser.proofs()
    assert await world.sessions(name) == 2
    _, body = await browser.do("remove_proof", subject=held["id"])
    assert body["outcome"] == "complete"
    assert await world.sessions(name) == 1 and await browser.proofs() == []


async def test_a_proof_goes_with_the_account_it_came_through_and_so_does_what_it_let_in(
    world: World,
) -> None:
    name, _ = await world.person()
    second = await world.second_account(name)
    first = await add_passkey(await world.through(name), label="first")
    opened = world.stranger()
    await sign_in_with(opened, first)
    let_in = await add_passkey(opened, label="let in by the first")
    await world.unlink(name, await world.second_account(name, "third"))
    for stays in (first, let_in):
        assert (await sign_in_with(world.stranger(), stays))[0] == 200
    other = await world.through(name, second)
    await prove_with(other, first)
    kept = await add_passkey(other, label="through the other account")
    outcome = await world.unlink(name)
    assert (outcome.status, outcome.detail) == (OutcomeStatus.COMPLETE, "")
    for gone in (first, let_in):
        assert (await sign_in_with(world.stranger(), gone))[0] == 401
    left = world.stranger()
    assert (await sign_in_with(left, kept))[0] == 200
    (shown,) = await left.proofs()
    assert shown["label"] == "through the other account"


async def test_a_passkey_of_an_unlinked_account_is_refused_before_kratos_has_heard_of_it(
    world: World, kratos_urls: tuple[str, str],
) -> None:
    name, _ = await world.person()
    await world.second_account(name)
    device = await add_passkey(await world.through(name))
    client = world.services.proofs.client  # type: ignore[union-attr]
    object.__setattr__(client, "admin_url", NOWHERE)
    assert (await world.unlink(name)).status is OutcomeStatus.INCOMPLETE
    object.__setattr__(client, "admin_url", kratos_urls[1])
    assert (await sign_in_with(world.stranger(), device))[0] == 401
    (finished,) = await world.services.reconcile()
    assert finished.outcome == "complete"
    _, found = await client.proofs(name)
    assert found is not None and found.passkeys == ()


async def test_a_proof_is_not_added_through_an_account_that_was_unlinked_meanwhile(
    world: World, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The door let the request in; the account goes while it waits for the person's lock."""
    name, _ = await world.person()
    second = await world.second_account(name)
    first = await add_passkey(await world.through(name, second))
    browser = world.stranger()
    assert (await sign_in_with(browser, first))[0] == 200
    _, opened = await browser.step("new-proof", kind="passkey")
    lock = world.bindings.person_lock

    @asynccontextmanager
    async def _unlinked_first(person_id: str) -> AsyncIterator[None]:
        await world.bindings.revoke_binding(account=Identifier("signal", "uuid", second))
        async with lock(person_id):
            yield

    monkeypatch.setattr(world.bindings, "person_lock", _unlinked_first)
    status, body = await browser.do(
        "add_proof", subject=opened["ceremony"],
        credential=PasskeyDevice(ORIGIN).create(opened["options"]))
    assert (status, body["outcome"], body["payload"]["reason"]) == (
        200, "rejected", "proof_refused")
    _, found = await world.services.proofs.client.proofs(name)  # type: ignore[union-attr]
    assert found is not None and len(found.passkeys) == 1


async def test_a_session_ends_with_its_passkeys_account_while_kratos_cannot_end_it(
    world: World, monkeypatch: pytest.MonkeyPatch,
) -> None:
    name, _ = await world.person()
    second = await world.second_account(name)
    lent = await add_passkey(await world.through(name, second))
    own = await world.through(name)
    await prove_with(own, lent)
    kept = await add_passkey(own, label="kept")
    borrowed, mine = world.stranger(), world.stranger()
    assert (await sign_in_with(borrowed, lent))[0] == 200
    assert (await sign_in_with(mine, kept))[0] == 200
    (held,) = [proof for proof in await mine.proofs() if proof["label"] == "kept"]

    async def _away(**_kwargs: Any) -> Outcome:
        return unavailable("down")

    monkeypatch.setattr(world.services.registry, "drop_sessions", _away)
    assert (await world.unlink(name, second)).status is OutcomeStatus.INCOMPLETE
    assert await world.sessions(name) > 1  # Kratos still has them all

    assert (await borrowed.do("remove_proof", subject=held["id"]))[0] == 401
    assert (await borrowed.ask("GET", "/v1/management/proofs"))[0] == 401
    assert "kept" in [proof["label"] for proof in await mine.proofs()]


async def test_an_administrators_last_proof_outlives_the_account_and_still_signs_in(
    world: World,
) -> None:
    name, _ = await world.person()
    await world.second_account(name)
    device = await add_passkey(await world.through(name))
    await world.allow(name)
    outcome = await world.unlink(name)
    left = world.stranger()
    assert (await sign_in_with(left, device))[0] == 200
    (held,) = await left.proofs()
    assert outcome.detail == f"last_proof_stays:{held['id']}"
    another = await add_passkey(left)  # so the page can advise another, and to remove this one
    _, body = await left.do("remove_proof", subject=held["id"])
    assert body["outcome"] == "complete"
    assert (await sign_in_with(world.stranger(), another))[0] == 200


async def test_what_an_identity_set_up_before_it_was_linked_counts_for_nothing(
    world: World,
) -> None:
    former, before = await world.person()
    device = await add_passkey(before)
    name, browser = await world.person()
    await world.bindings.consolidate(survivor=name, former=former)
    assert await browser.proofs() == []
    assert (await sign_in_with(world.stranger(), device))[0] == 401
    await world.allow(name)
    at_host = (403, {**needs("host_code"), "reason": "set_up_at_host"})
    assert await browser.step("new-proof", kind="passkey") == at_host
    await world.statements.change(operation_id="taken", release=list(
        await world.statements.all_statements()))
    await add_passkey(browser)  # nobody is locked out by having been linked
    (own,) = await browser.proofs()
    assert own["removable"] is True


async def test_unlinking_somebody_suspended_leaves_no_proof_for_when_they_are_back(
    world: World,
) -> None:
    name, _ = await world.person()
    second = await world.second_account(name)
    device = await add_passkey(await world.through(name))
    await world.lifecycle(name, active=False)
    assert (await world.unlink(name)).status is OutcomeStatus.COMPLETE
    await world.lifecycle(name, active=True)
    assert (await sign_in_with(world.stranger(), device))[0] == 401
    assert await (await world.through(name, second)).proofs() == []


async def test_changing_proofs_never_holds_the_lock_that_sign_in_shares(
    world: World, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, browser = await world.person()

    def _taken() -> Any:
        raise AssertionError("the shared lock was taken")

    monkeypatch.setattr(world.bindings, "mutation", _taken)
    await prove_with(browser, await add_passkey(browser))
    (held,) = await browser.proofs()
    _, body = await browser.do("remove_proof", subject=held["id"])
    assert body["outcome"] == "complete"


async def test_a_step_of_the_signed_in_takes_only_the_browsers_own_session(
    world: World,
) -> None:
    _, browser = await world.person()
    assert (await world.stranger().step("new-proof", kind="passkey"))[0] == 401
    async with world.http.post(
        f"{world.base}/v1/sign-in/new-proof", json={"kind": "passkey"},
        headers={"Origin": ORIGIN, "Authorization": f"Bearer {browser.token}"},
    ) as resp:
        assert resp.status == 401
    browser.origin = "https://portal.example"
    assert await browser.step("new-proof", kind="passkey") == (403, {"error": "forbidden"})


async def test_a_suspended_persons_passkey_reads_as_an_unknown_one(world: World) -> None:
    name, browser = await world.person()
    device = await add_passkey(browser)
    # Nora's own record alone: Kratos still thinks the identity active and opens a session.
    await world.bindings.set_lifecycle(person_id=name, lifecycle=PersonLifecycle.SUSPENDED)
    before = await world.sessions(name)
    assert await sign_in_with(world.stranger(), device) == (401, {"error": "unauthorized"})
    assert await world.sessions(name) == before


async def test_the_ways_are_the_installations_and_the_same_for_everybody(world: World) -> None:
    _, browser = await world.person()
    offered = (200, {"code_platforms": ["signal"], "codes_unavailable": False, "passkey": True,
                     "providers": []})
    assert await world.stranger().step("ways") == offered
    await add_passkey(browser)
    assert await browser.step("ways") == offered


async def test_with_kratos_away_nothing_is_offered_refused_or_shown_as_none(
    kratos_urls: tuple[str, str],
) -> None:
    """Who is asking is still known here: only what holds the proofs is away."""
    async for world in served(*kratos_urls, proofs_at=(NOWHERE, NOWHERE)):
        _, browser = await world.person()
        unavailable = (503, {"error": "unavailable"})
        assert await world.stranger().step("ways") == unavailable
        assert await world.stranger().step("passkey") == unavailable
        assert await browser.step("new-proof", kind="passkey") == unavailable
        assert await browser.step(
            "proof", kind="second_factor", code="123456") == unavailable
        options = {"challenge": "bm9uZQ", "rpId": "localhost"}
        shown = PasskeyDevice(ORIGIN, user_handle="bm9ib2R5").get(options)
        given = {"ceremony": str(uuid.uuid4()), "credential": shown}
        assert await world.stranger().step("passkey-session", **given) == unavailable
        assert await browser.step("proof", kind="passkey", **given) == unavailable
        status, body = await browser.ask("GET", "/v1/management/proofs")
        assert (status, body["outcome"], body["payload"]) == (503, "unavailable", None)
        _, body = await browser.do("remove_proof", subject="passkey:000000000000")
        assert body["outcome"] == "unavailable"


async def test_kratos_is_told_a_name_as_the_label_of_a_proof_that_is_being_made(
    world: World,
) -> None:
    name, browser = await world.person("Ada")

    async def told() -> dict[str, Any]:
        _, identity = await world.admin.get_by_external_id(name)
        assert identity is not None
        return identity.traits

    assert await told() == {}
    status, opened = await browser.step("new-proof", kind="passkey")
    assert status == 200 and opened["options"]["user"]["displayName"] == "Ada"
    device = await add_passkey(browser)

    # What Nora calls them by now, whatever Kratos was told before.
    await world.bindings.set_display_name(person_id=name, display_name="Ada Lovelace")
    assert await told() == {"display_name": "Ada"}
    await prove_with(browser, device)
    await add_second_factor(browser)
    async with world.http.get(
            f"{world.admin.admin_url}/admin/identities/by/external/{name}",
            params={"include_credential": "totp"}) as read:
        app = (await read.json())["credentials"]["totp"]["config"]["totp_url"]
    assert ":Ada%20Lovelace?" in app
    await world.bindings.set_display_name(person_id=name, display_name="Countess")
    _, me = await browser.ask("GET", "/v1/management/identities")
    assert me["payload"]["items"][0]["name"] == "Countess"


async def test_somebody_without_a_name_can_make_a_passkey(world: World) -> None:
    _, browser = await world.person()
    assert (await sign_in_with(world.stranger(), await add_passkey(browser)))[0] == 200
