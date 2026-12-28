"""Integration: from a Nora whom nobody looks after to a person who does, by the link that
`nora setup` prints, through the real public door on real Postgres, Kratos and Keto."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import aiohttp
import pytest
import sqlalchemy as sa
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nora.app import cli
from nora.app.public_door_process import PublicDoorProcess
from nora.domain.access_contract import (
    MANAGEMENT_ACTIONS,
    Action,
    Effect,
    Identity,
    Statement,
    authored,
)
from nora.domain.first_account import PrivateChat
from nora.domain.identity import Identifier
from nora.domain.managed import OperationJournalState, OutcomeStatus, unavailable
from nora.domain.resource_registry import INSTANCE
from nora.infra.ory import KratosClient
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema_managed import MANAGED_OPERATION, MANAGED_PERSON
from tests.integration.own_proofs_world import (
    ORIGIN,
    Answer,
    Browser,
    prove_with,
    sign_in_with,
)
from tests.integration.passkey_device import PasskeyDevice
from tests.integration.public_door_world import door_config, ory, started, until_ready

pytestmark = pytest.mark.integration
__all__ = ["ory"]

OVER = (401, {"error": "unauthorized"})
FIRST_WAS_ANOTHER = (409, {"error": "another_was_first"})


@dataclass
class Someone:
    """Somebody with the link, their browser, and the passkey they made."""

    browser: Browser
    secret: str
    ceremony: str = ""
    options: dict[str, Any] = field(default_factory=dict)
    device: PasskeyDevice = field(default_factory=lambda: PasskeyDevice(ORIGIN))
    made: dict[str, Any] = field(default_factory=dict)

    async def begins(self, name: str) -> Answer:
        status, body = await self.browser.step("set-up-passkey", secret=self.secret, name=name)
        if status == 200:
            self.ceremony, self.options = body["ceremony"], body["options"]
            self.made = self.device.create(self.options)
        return status, body

    async def finishes(self) -> Answer:
        return await self.browser.step(
            "set-up-session", secret=self.secret, ceremony=self.ceremony, credential=self.made)


@dataclass
class World:
    process: PublicDoorProcess
    http: aiohttp.ClientSession
    engine: Any
    cfg: Any
    out: Any
    monkeypatch: Any

    @property
    def managed(self) -> Any:
        return self.process.parts.shared.managed

    def stranger(self) -> Browser:
        return Browser(self.http, f"http://127.0.0.1:{self.process.port}")

    async def prints(self) -> tuple[str, str]:
        """What `nora setup` printed: the link, and what it said beside."""
        self.monkeypatch.setattr(cli, "_config", lambda _: self.cfg)
        parser = argparse.ArgumentParser()
        cli.add_subcommands(parser.add_subparsers(), argparse.ArgumentParser(add_help=False))
        args = parser.parse_args(["setup"])
        assert await args.func(args) == 0
        said = self.out.readouterr()
        return said.out.strip(), said.err

    async def someone(self, secret: str = "") -> Someone:
        if not secret:
            secret = (await self.prints())[0].partition("#")[2]
        return Someone(self.stranger(), secret)

    async def people(self) -> list[str]:
        async with self.engine.connect() as conn:
            return list(await conn.scalars(sa.select(MANAGED_PERSON.c.display_name)))

    async def journal(self) -> list[tuple[str, str, str]]:
        """Every row of the operation journal, whole."""
        async with self.engine.connect() as conn:
            return [(row.operation_id, row.kind, repr(tuple(row))) for row in await conn.execute(
                sa.select(MANAGED_OPERATION).order_by(MANAGED_OPERATION.c.operation_id))]

    async def names_an_administrator(self) -> Statement:
        given = Statement(
            Identity("at-the-host"), Action.DELEGATE, INSTANCE, Effect.ALLOW, authored())
        await self.managed.statements.change(add=[given], operation_id="host")
        return given


@pytest.fixture
async def world(
    example_config: Any, tmp_path: Any, ory: Any, clean_pg_url: str, capsys: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[World]:
    cfg = door_config(example_config, tmp_path, ory, portal_origin=ORIGIN)
    cfg._credentials = {**cfg.credentials, cfg.otp.secret_env: "synthetic-code-key"}
    engine = create_sql_engine(clean_pg_url)
    async with started(cfg) as process, aiohttp.ClientSession(
            cookie_jar=aiohttp.DummyCookieJar()) as http:
        await until_ready(process)
        yield World(process, http, engine, cfg, capsys, monkeypatch)
    await engine.dispose()


async def test_the_first_person_comes_in_with_the_link_and_looks_after_her(world: World) -> None:
    link, said = await world.prints()
    assert link.startswith(f"{ORIGIN}/set-up#") and "Nothing of hers answers" in said
    ada = await world.someone(link.partition("#")[2])
    for _ in range(2):  # opening uses nothing up
        assert await ada.browser.step("set-up", secret=ada.secret) == (
            200, {"name": world.cfg.doctrine.display_name})
    assert (await ada.begins("  Ada "))[0] == 200
    assert await world.people() == []
    status, body = await ada.finishes()
    assert (status, set(body)) == (200, {"expires_at"}) and ada.browser.token is not None

    assert await world.people() == ["Ada"]
    _, reach = await ada.browser.ask("GET", "/v1/management/resources")
    top = next(one for one in reach["payload"]["items"] if one["kind"] == "instance")
    assert set(top["actions"]) == {
        action.value for action in MANAGEMENT_ACTIONS - {Action.MANAGE_ROOMS}}  # a file holds those
    [proof] = await ada.browser.proofs()
    assert (proof["kind"], proof["removable"], proof["reason"]) == ("passkey", False, "last_proof")
    # Their passkey is their way in from now on, and is fresh proof for what they manage.
    again = world.stranger()
    assert (await sign_in_with(again, ada.device))[0] == 200
    assert (await again.step("new-proof", kind="second_factor"))[0] == 200
    # What is left is told at the same door, and one of it is put aside.
    _, told = await again.ask("GET", "/v1/management/set-up-steps")
    steps = {step["id"]: step["state"] for step in told["payload"]["items"]}
    assert (steps["passkey"], steps["own_account"], steps["answer"]) == ("done", "open", "open")
    status, put = await again.ask("POST", "/v1/management/operations", {
        "id": str(uuid.uuid4()), "kind": "put_aside_step", "subject": "own_account"})
    assert (status, put["outcome"]) == (200, "complete")
    _, told = await again.ask("GET", "/v1/management/set-up-steps")
    steps = {step["id"]: step["state"] for step in told["payload"]["items"]}
    assert steps["own_account"] == "aside"
    # Nobody comes in by the link again, and the host prints no other.
    late = await world.someone(ada.secret)
    assert await late.browser.step("set-up", secret=ada.secret) == OVER
    assert await late.begins("Late") == OVER
    assert await ada.finishes() == OVER
    with pytest.raises(cli.CliError, match="somebody looks after this Nora already"):
        await world.prints()


async def test_their_own_chat_comes_and_goes_and_the_passkey_of_the_link_stays(
    world: World,
) -> None:
    """The set-up link's passkey goes with no account, so undoing a claim shuts nobody out."""
    ada = await world.someone()
    await ada.begins("Ada")
    assert (await ada.finishes())[0] == 200
    chat = PrivateChat("signal", "+15550104567", frozenset({
        Identifier("signal", "phone", "+15550104567"),
        Identifier("signal", "uuid", str(uuid.uuid4()))}), "Synthetic Newcomer")
    service = world.process.parts.links._service

    async def asks(browser: Browser, kind: str, **said: Any) -> dict[str, Any]:
        status, body = await browser.ask("POST", "/v1/management/operations", {
            "id": str(uuid.uuid4()), "kind": kind, **said})
        assert status == 200, body
        return {"outcome": body["outcome"], **body["payload"]}

    async def step(browser: Browser) -> dict[str, Any]:
        _, told = await browser.ask("GET", "/v1/management/set-up-steps")
        return next(one for one in told["payload"]["items"] if one["id"] == "own_account")

    async def claims(browser: Browser) -> None:
        assert (await asks(browser, "await_account"))["outcome"] == "complete"
        [offer] = await service.first.offers(chat)
        assert offer.whose == "Ada"
        asked = await asks(browser, "claim_account", code=offer.code)
        assert (asked["reason"], asked["account"]["digits"]) == ("account_unconfirmed", "4567")
        assert (await asks(browser, "claim_account", code=offer.code, confirmed=True)
                )["outcome"] == "complete"

    left = await step(ada.browser)
    assert (left["state"], left["at_host"]) == ("open", False)
    assert (await prove_with(ada.browser, ada.device))[0] == 200  # who they are, by the passkey
    await claims(ada.browser)
    assert (await step(ada.browser))["state"] == "done"

    undone = await service.undo_claim(chat, asked_by="synthetic-message")
    assert undone.status is OutcomeStatus.COMPLETE, undone
    assert (await ada.browser.ask("GET", "/v1/management/set-up-steps"))[0] == 401
    again = world.stranger()
    assert (await sign_in_with(again, ada.device))[0] == 200
    assert [proof["kind"] for proof in await again.proofs()] == ["passkey"]
    assert (await step(again))["state"] == "open"
    await claims(again)  # and it can be theirs once more
    assert (await step(again))["state"] == "done"


async def test_of_two_who_hold_the_link_at_once_one_gets_in(world: World) -> None:
    """The link was read over a shoulder: whoever is second has changed nothing."""
    ada = await world.someone()
    eve = await world.someone(ada.secret)
    await ada.begins("Ada"), await eve.begins("Eve")
    # The database of a test's Kratos takes one writer. Two at once can cost one of them the
    # challenge of their passkey, so they come to Kratos in turn and to the link together.
    set_up, in_turn, together = world.process.parts.set_up, asyncio.Lock(), asyncio.Barrier(2)
    links = type(set_up._links)
    held, look_after = set_up._held, links.look_after

    async def _held(*args: Any) -> Any:
        await in_turn.acquire()
        return await held(*args)

    async def _look_after(self: Any, *args: Any, **what: Any) -> Any:
        in_turn.release()
        await together.wait()
        return await look_after(self, *args, **what)

    with world.monkeypatch.context() as steps:
        steps.setattr(set_up, "_held", _held)
        steps.setattr(links, "look_after", _look_after)
        async with asyncio.timeout(60):  # one that never comes to the link would hold the other
            answers = await asyncio.gather(ada.finishes(), eve.finishes())
    assert sorted(status for status, _ in answers) == [200, 409]
    first, second = (ada, eve) if answers[0][0] == 200 else (eve, ada)
    assert FIRST_WAS_ANOTHER in answers and second.browser.token is None
    assert len(await world.people()) == 1
    assert (await sign_in_with(world.stranger(), first.device))[0] == 200
    assert (await sign_in_with(world.stranger(), second.device))[0] == 401
    # The first one's identity holds their own passkey and no other.
    assert len(await first.browser.proofs()) == 1


@pytest.mark.parametrize("over", ["used", "used by another", "run out", "replaced"])
@pytest.mark.parametrize("checked", [True, False])
async def test_the_last_step_sent_again_once_the_link_is_over_asks_and_writes_nothing(
    world: World, over: str, checked: bool,
) -> None:
    ada = await world.someone()
    await ada.begins("Ada")
    if over == "used":
        assert (await ada.finishes())[0] == 200
    elif over == "used by another":
        eve = await world.someone(ada.secret)
        await eve.begins("Eve")
        assert (await eve.finishes())[0] == 200
    elif over == "run out":
        async with world.engine.begin() as conn:
            await conn.execute(sa.text(
                "UPDATE managed_operation SET snapshot = snapshot || "
                """'{"until": "2026-01-01T00:00:00+00:00"}' WHERE operation_id = 'set-up-link'"""))
    else:
        await world.prints()
    if not checked:  # a passkey that was not checked tells no more of the link than a good one
        ada.device.verifies = False
        ada.made = ada.device.create(ada.options)
    before, asked = await world.journal(), []

    async def _asked(*_: Any, **__: Any) -> Any:
        asked.append(over)
        raise OSError("Kratos was asked")

    set_up = world.process.parts.set_up
    with world.monkeypatch.context() as watched:
        for service, name in ((set_up._proofs, "passkey_of"), (set_up._proofs, "add"),
                              (set_up._proofs, "describe"), (set_up._proofs, "end_session"),
                              (set_up._opener, "open_session")):
            watched.setattr(type(service), name, _asked)
        for _ in range(2):
            assert await ada.finishes() == (
                FIRST_WAS_ANOTHER if over == "used by another" else OVER)
    assert asked == [] and await world.journal() == before


async def test_the_one_who_was_second_leaves_no_word_of_a_session(world: World) -> None:
    """Both were let past the first look, and the locked one decides."""
    ada = await world.someone()
    eve = await world.someone(ada.secret)
    await ada.begins("Ada"), await eve.begins("Eve")
    links = world.process.parts.set_up._links
    real = links.begun

    async def _then_ada(secret: str, ceremony: str) -> Any:
        first = await real(secret, ceremony)
        if ceremony == eve.ceremony:
            assert (await ada.finishes())[0] == 200
        return first

    with world.monkeypatch.context() as between:
        between.setattr(links, "begun", _then_ada)
        assert await eve.finishes() == FIRST_WAS_ANOTHER
    kinds = [kind for _, kind, _ in await world.journal()]
    assert kinds.count("passkey-session") == 1 and eve.browser.token is None


async def test_what_was_begun_by_another_link_or_browser_cannot_be_finished(world: World) -> None:
    ada, eve = await world.someone(), await world.someone()  # her link ended Ada's
    assert await ada.begins("Ada") == OVER
    await eve.begins("Eve")
    eve.ceremony = "0" * 8 + eve.ceremony[8:]
    assert await eve.finishes() == OVER
    assert await world.people() == []


async def test_stopped_before_the_record_the_same_request_goes_on(world: World) -> None:
    """Kratos has the identity, its passkey and a session, and Nora's record has nothing."""
    ada = await world.someone()
    await ada.begins("Ada")
    links = world.process.parts.set_up._links

    async def _away(*_: Any, **__: Any) -> Any:
        raise OSError("the database went away")

    with world.monkeypatch.context() as broken:
        broken.setattr(links, "look_after", _away)
        assert await ada.finishes() == (503, {"error": "unavailable"})
    assert ada.browser.token is None and await world.people() == []
    # Until it is finished the passkey opens nothing, here or anywhere else at this door.
    assert (await sign_in_with(world.stranger(), ada.device))[0] == 401
    assert (await ada.finishes())[0] == 200
    assert (await sign_in_with(world.stranger(), ada.device))[0] == 200


async def test_an_answer_that_was_lost_after_the_record_leaves_a_passkey_that_signs_in(
    world: World,
) -> None:
    ada = await world.someone()
    await ada.begins("Ada")
    links = world.process.parts.set_up._links
    real = links.look_after

    async def _then_gone(*args: Any, **kwargs: Any) -> Any:
        await real(*args, **kwargs)
        raise OSError("the answer was lost")

    with world.monkeypatch.context() as broken:
        broken.setattr(links, "look_after", _then_gone)
        assert (await ada.finishes())[0] == 503
    assert await ada.finishes() == OVER
    assert (await sign_in_with(ada.browser, ada.device))[0] == 200
    await world.managed.reconcile()
    _, reach = await ada.browser.ask("GET", "/v1/management/resources")
    assert reach["outcome"] == "ok" and reach["payload"]["items"]


async def test_a_device_that_does_not_check_its_owner_is_refused_and_another_is_taken(
    world: World,
) -> None:
    ada = await world.someone()
    ada.device.verifies = False
    await ada.begins("Ada")
    assert await ada.finishes() == (403, {"error": "refused"})
    ada.device = PasskeyDevice("https://elsewhere.example")
    await ada.begins("Ada")
    assert await ada.finishes() == (403, {"error": "refused"})
    ada.device = PasskeyDevice(ORIGIN)
    await ada.begins("Ada")
    assert (await ada.finishes())[0] == 200


async def test_the_link_opens_nothing_once_the_host_named_somebody_nor_after_they_lost_it(
    world: World,
) -> None:
    ada = await world.someone()
    await ada.begins("Ada")
    given = await world.names_an_administrator()
    assert await ada.browser.step("set-up", secret=ada.secret) == OVER
    assert await ada.finishes() == FIRST_WAS_ANOTHER
    await world.managed.statements.change(release=[given], operation_id="taken-back")
    assert await ada.browser.step("set-up", secret=ada.secret) == OVER
    assert (await ada.begins("Ada")) == OVER
    with pytest.raises(cli.CliError, match="or did"):
        await world.prints()
    assert await world.people() == []


async def test_with_the_grant_store_away_the_right_is_given_and_comes_in_force_later(
    world: World,
) -> None:
    ada = await world.someone()
    await ada.begins("Ada")
    grants = world.managed.grants

    async def _away(*_: Any, **__: Any) -> Any:
        return unavailable("transport:TimeoutError")

    with world.monkeypatch.context() as broken:
        broken.setattr(grants, "rebuild", _away)
        assert (await ada.finishes())[0] == 200
        _, reach = await ada.browser.ask("GET", "/v1/management/resources")
        assert not (reach["payload"] or {}).get("items")  # not in force, and nothing is guessed
        [owed] = await world.managed.bindings.incomplete_operations()
        assert owed.steps == {"record": "done", "publish": "pending"}
    await world.managed.reconcile()  # what the running Nora does by herself
    _, reach = await ada.browser.ask("GET", "/v1/management/resources")
    assert reach["payload"]["items"]
    done = await world.managed.bindings.operation(owed.operation_id)
    assert done.state is OperationJournalState.COMPLETE


async def test_with_the_record_or_the_identity_service_away_nothing_is_answered(
    world: World,
) -> None:
    ada = await world.someone()
    parts = world.process.parts

    async def _away(*_: Any, **__: Any) -> Any:
        raise OSError("away")

    for service in ("opens", "begin"):
        with world.monkeypatch.context() as broken:
            broken.setattr(parts.set_up._links, service, _away)
            assert (await ada.begins("Ada"))[0] == 503, service

    async def _no_answer(*_: Any, **__: Any) -> Any:
        return unavailable("transport:TimeoutError"), None

    with world.monkeypatch.context() as broken:
        broken.setattr(parts.shared.managed.registry, "ensure_identity", _no_answer)
        assert (await ada.begins("Ada"))[0] == 503
    assert (await ada.begins("Ada"))[0] == 200
    with world.monkeypatch.context() as broken:
        broken.setattr(parts.set_up._opener, "open_session", _no_answer)
        assert (await ada.finishes())[0] == 503
    assert (await ada.finishes())[0] == 200


async def test_another_origin_and_what_no_step_takes_are_refused(world: World) -> None:
    ada = await world.someone()
    ada.browser.origin = "https://elsewhere.example"
    assert (await ada.browser.step("set-up", secret=ada.secret))[0] == 403
    ada.browser.origin = ORIGIN
    for name in ("", "   ", "a\nb", "x" * 65):
        assert (await ada.browser.step(
            "set-up-passkey", secret=ada.secret, name=name))[0] == 400, name


async def test_no_secret_passkey_or_session_is_in_a_log_a_span_or_an_answer(
    world: World, caplog: pytest.LogCaptureFixture,
) -> None:
    spans, provider = InMemorySpanExporter(), trace.get_tracer_provider()
    if not isinstance(provider, TracerProvider):
        provider = TracerProvider()
        trace.set_tracer_provider(provider)
    provider.add_span_processor(SimpleSpanProcessor(spans))
    caplog.set_level(logging.DEBUG)
    ada = await world.someone()
    eve = await world.someone(ada.secret)
    said = [await ada.browser.step("set-up", secret=ada.secret),
            await ada.begins("Ada"), await eve.begins("Eve"),
            await ada.finishes(), await eve.finishes(), await ada.finishes()]
    assert [status for status, _ in said] == [200, 200, 200, 200, 409, 401]
    assert ada.browser.token is not None
    hidden = {"secret": ada.secret, "session": ada.browser.token,
              "attestation": ada.made["response"]["attestationObject"],
              "client data": ada.made["response"]["clientDataJSON"]}
    told = {
        "log": "\n".join(f"{one.getMessage()} {one.__dict__}" for one in caplog.records),
        "span": "\n".join(one.to_json() for one in spans.get_finished_spans()),
        "answer": json.dumps([body for _, body in said])}
    assert "/v1/sign-in/set-up-session" in told["span"] and told["log"]
    assert not [(what, where) for what, value in hidden.items()
                for where, text in told.items() if value in text]


async def test_whoever_was_begun_and_never_finished_is_nobody_at_kratos_too(world: World) -> None:
    ada = await world.someone()
    await ada.begins("Ada")
    first = await world.process.parts.set_up._links.begun(ada.secret, ada.ceremony)
    assert first is not None
    ory_urls = world.cfg.identity.managed
    admin = KratosClient(world.process.parts.shared.ory, ory_urls.kratos_admin_url)
    _, identity = await admin.get_by_external_id(first.person_id)
    assert identity is not None and identity.strong == frozenset()
    opener = world.process.parts.set_up._opener
    _, opened = await opener.open_session(external_id=first.person_id)
    assert opened is not None
    browser = world.stranger()
    browser.token = opened.token
    assert (await browser.ask("GET", "/v1/management/proofs"))[0] == 401
