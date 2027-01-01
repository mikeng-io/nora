"""`management` `set-up-steps`, `put_aside_step` and `take_up_step` at the public door over the
record in Postgres: what is told of each step, from what, to whom, and who puts one aside."""

from __future__ import annotations

import functools
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from nora.app.api import build_public_door, public_routes
from nora.app.set_up_steps_api import SetUpSteps, may_do, step_operations_route
from nora.app.status_api import RecordedHealth, recorded_parts
from nora.config.models import ProviderConfig
from nora.domain.access_contract import MANAGEMENT_ACTIONS, Action
from nora.domain.api import FreshProofStep, MissingProof, ProofWay
from nora.domain.authentication import HeldProof, PersonSession
from nora.domain.connections import model_service
from nora.domain.identity import Identifier
from nora.domain.managed import AccountState, ManagedAccount, ManagedPerson, PersonLifecycle
from nora.domain.resource_registry import INSTANCE
from nora.domain.source_health import STATUS_SCOPE
from nora.infra.sql.connections import ConnectionDesk, ConnectionFacts, Given, SqlConnections
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.health_history import SqlHealthHistory
from nora.infra.sql.schema import DEPLOY_REVISION, MESSAGES, SOURCE_HEALTH
from nora.infra.sql.schema_usage import MODEL_CALL
from nora.infra.sql.set_up_steps import SqlSetUpSteps
from nora.infra.sql.setting_reads import SqlSettingReads
from nora.people import OwnProofs, read_by_management
from tests.builders import override_config
from tests.web import test_management_reach_api as reach
from tests.web.test_management_reach_api import World, _allow, _h, _seeded

PATH, OPERATIONS = "/v1/management/set-up-steps", "/v1/management/operations"
ASIDE, UP = "put_aside_step", "take_up_step"
SECOND = "your-judge-model-id"  # [judge] model in config.example.toml
ORDER = ["passkey", "model", "second_model", "group", "account", "own_account", "room", "answer"]


@dataclass
class Door:
    client: Any
    world: World
    engine: Any
    cfg: Any
    fresh: dict[str, bool] = field(default_factory=lambda: {"is": True})

    async def read(self, person: str = "first") -> dict[str, Any]:
        response = await self.client.get(PATH, headers=_h(person))
        body: dict[str, Any] = await response.json()
        return body

    async def steps(self, person: str = "first") -> dict[str, dict[str, Any]]:
        found = await self.read(person)
        assert found["outcome"] == "ok", found
        return {item.pop("id"): item for item in found["payload"]["items"]}

    async def states(self, person: str = "first") -> dict[str, str]:
        return {step: item["state"] for step, item in (await self.steps(person)).items()}

    async def ask(
        self, kind: str, step: str, person: str = "first", id_: str = "",
    ) -> tuple[int, dict[str, Any]]:
        response = await self.client.post(OPERATIONS, headers=_h(person), json={
            "id": id_ or str(uuid.uuid4()), "kind": kind, "subject": step})
        return response.status, await response.json()

    async def write(self, table: sa.Table, **row: Any) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(sa.insert(table).values(**row))

    async def reports(self, scope: str, outcome: str) -> None:
        await self.write(SOURCE_HEALTH, source="signal", scope=scope, event="poll",
                         outcome=outcome, detail="", at_ms=_now_ms())

    async def key_at_host(self, provider: str) -> None:
        await ConnectionDesk(self.engine).say_at_host({model_service(provider): None})

    async def starts(self, **settings: Any) -> None:
        await self.write(DEPLOY_REVISION, started_at=datetime.now(UTC), manifest_status="ok",
                         version="8.1.0", settings=settings)


def _now_ms() -> int:
    return int(datetime.now(UTC).timestamp() * 1000)


def _passkey(holder: str) -> HeldProof:
    return HeldProof("p1", "passkey", None, datetime.now(UTC), None, holder)


async def _door(world: World, engine: Any, cfg: Any, aiohttp_client: Any) -> Door:
    made = Door(None, world, engine, cfg)

    async def _missing(_caller: Any) -> MissingProof | None:
        return None if made.fresh["is"] else MissingProof(
            FreshProofStep.SECOND_FACTOR, (ProofWay.PASSKEY,))

    proofs = OwnProofs(
        bindings=world.bindings, proofs=world.proofs, statements=world.statements,
        sessions=world.sessions, fresh_proof=None, portal_origin="https://nora.example.com")
    steps = SetUpSteps(
        cfg, SqlSetUpSteps(engine), SqlSettingReads(engine),
        RecordedHealth(recorded_parts(cfg), SqlHealthHistory(engine)), world.bindings,
        world.topology, proofs, SqlConnections(engine))
    made.client = await aiohttp_client(build_public_door(
        routes=public_routes(
            bindings=world.bindings, sessions=world.sessions, topology=world.topology,
            authority=world.authority, steps=steps),
        metrics=world.metrics, bindings=world.bindings, sessions=world.sessions,
        operations=(step_operations_route(
            steps.record, fresh_proof=_missing, by_management=lambda step: functools.partial(
                read_by_management, topology=world.topology, authority=world.authority,
                manages=may_do(step))),)))
    return made


@pytest.fixture
async def engine(clean_pg_url: str) -> AsyncIterator[Any]:
    made = create_sql_engine(clean_pg_url)
    yield made
    await made.dispose()


@pytest.fixture
async def new(
    engine: Any, aiohttp_client: Any, tmp_path: Path, example_config: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> Door:
    """A Nora who has one person looking after her, by a passkey, and nothing else."""
    monkeypatch.setattr(reach, "policy_text", lambda **_: 'default = "deny"\n')
    world = World(tmp_path)
    await _first(world)
    cfg = override_config(example_config, {"providers": {
        "maker": ProviderConfig(base_url="http://maker.invalid/v1", api_key_env="NOBODY")}})
    return await _door(world, engine, cfg, aiohttp_client)


@pytest.fixture
async def old(
    engine: Any, aiohttp_client: Any, tmp_path: Path, example_config: Any,
) -> Door:
    """A Nora with groups and rooms."""
    world = await _seeded(tmp_path)
    await _first(world)
    return await _door(world, engine, example_config, aiohttp_client)


async def _first(world: World) -> None:
    # Somebody who came by the set-up link has no account anywhere.
    world.bindings.people["first"] = ManagedPerson(
        "first", PersonLifecycle.ACTIVE, display_name="First")
    world.sessions.mint("token-first", PersonSession(
        session_id="sess-first", external_id="first", authenticated_at=reach.NOW,
        expires_at=reach.NOW + timedelta(days=1), methods=("passkey",)))
    await world.add(*(_allow("first", action, INSTANCE) for action in MANAGEMENT_ACTIONS))
    world.proofs.hold(_passkey("first"))


async def test_groups_and_rooms_are_done_here_once_her_record_holds_them(
    new: Door, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await new.starts()
    assert (await new.steps())["group"]["at_host"] and (await new.steps())["room"]["at_host"]
    monkeypatch.setattr(type(new.world.topology), "record", object())
    told = await new.steps()
    assert not told["group"]["at_host"] and not told["room"]["at_host"]


async def test_a_new_nora_tells_her_first_person_what_is_left_and_what_it_keeps(new: Door) -> None:
    await new.starts()
    told = await new.steps()
    assert list(told) == ORDER
    assert {step: item["state"] for step, item in told.items()} == {
        **dict.fromkeys(ORDER, "open"), "passkey": "done"}
    assert told["passkey"]["keeps"] == [] and told["model"]["keeps"] == ["answering"]
    assert told["group"]["keeps"] == ["talking_here", "adding_rooms"]
    assert [step for step in ORDER if step != "answer" and not told[step]["keeps"]] == ["passkey"]
    # The file of the host holds the settings here, and the groups and rooms.
    assert [step for step in ORDER if told[step]["at_host"]] == [
        "model", "second_model", "group", "account", "own_account", "room"]


async def test_their_own_chat_is_claimed_here_once_codes_can_be_made(
    new: Door,
) -> None:
    """Without the key of the codes, which the host has, no code can be made."""
    assert (await new.steps())["own_account"]["at_host"]
    new.cfg._credentials = {new.cfg.otp.secret_env: "synthetic-code-key"}
    assert not (await new.steps())["own_account"]["at_host"]


async def test_each_step_is_done_once_what_it_is_for_is_there_and_open_once_it_is_gone(
    new: Door,
) -> None:
    async def left() -> list[str]:
        return [step for step, state in (await new.states()).items() if state == "open"]

    await new.starts()
    assert left_is(await left(), "second_model",
                   "model", "group", "account", "own_account", "room", "answer")
    await new.starts(**{"llm.model": "talker", "llm.provider": "maker"})
    assert left_is(await left(), "second_model",
                   "model", "group", "account", "own_account", "room", "answer")
    await new.key_at_host("maker")  # and with a key she can use it
    assert left_is(await left(), "second_model",
                   "group", "account", "own_account", "room", "answer")
    await new.reports("", "down")  # she has an account there, though it does not work now
    assert left_is(await left(), "second_model",
                   "group", "own_account", "room", "answer")
    await new.world.bindings.register(
        person=new.world.bindings.people["first"], account=ManagedAccount(
            account_id="place", person_id="first", platform="life360", state=AccountState.BOUND,
            identifiers=frozenset({Identifier("life360", "member_id", "synthetic-member")})))
    assert left_is(await left(), "second_model",
                   "group", "own_account", "room", "answer"), "it is no chat"
    await new.world.bindings.register(
        person=new.world.bindings.people["first"], account=ManagedAccount(
            account_id="chat", person_id="first", platform="signal", state=AccountState.BOUND,
            identifiers=frozenset({Identifier("signal", "uuid", str(uuid.uuid4()))})))
    assert left_is(await left(), "second_model",
                   "group", "room", "answer")
    await new.write(MESSAGES, platform="signal", conversation_id="r", conversation_type="group",
                    sender_id="her", ts=1, body="hello", is_nora=1)
    assert left_is(await left(), "second_model",
                   "group", "room")

    await new.starts()
    await new.reports(STATUS_SCOPE, "not_set_up")
    new.world.proofs.by_holder.clear()
    assert left_is(await left(), "second_model",
                   "passkey", "model", "account", "group", "room")


def left_is(left: list[str], *expected: str) -> bool:
    return set(left) == set(expected)


async def test_a_model_on_bedrock_needs_no_key(
    engine: Any, aiohttp_client: Any, tmp_path: Path, example_config: Any,
) -> None:
    world = await _seeded(tmp_path)
    await _first(world)
    cfg = override_config(example_config, {"providers": {
        "aws": ProviderConfig(api="bedrock-converse", region="us-east-1")}})
    door = await _door(world, engine, cfg, aiohttp_client)
    for model, state in (("", "open"), ("talker", "done")):
        await door.starts(**{"llm.model": model, "llm.provider": "aws"})
        assert (await door.states())["model"] == state


@pytest.mark.parametrize("fact, state", [
    (ConnectionFacts(given=Given(reach.NOW, "first")), "done"),
    (ConnectionFacts(at_host=True), "done"),
    (ConnectionFacts(given=Given(reach.NOW, "first"), paused=True), "open"),
    (ConnectionFacts(), "open"),
])
async def test_a_model_is_there_once_its_provider_has_a_key_she_may_use(
    new: Door, monkeypatch: pytest.MonkeyPatch, fact: ConnectionFacts, state: str,
) -> None:
    async def _facts(_self: Any) -> dict[str, ConnectionFacts]:
        return {"models.maker": fact, "models.other": ConnectionFacts(at_host=True)}

    monkeypatch.setattr(SqlConnections, "connection_facts", _facts)
    await new.starts(**{"llm.model": "talker", "llm.provider": "maker"})
    assert (await new.states())["model"] == state


async def test_the_second_model_is_there_once_it_answered_a_check(new: Door) -> None:
    await new.starts(**{"llm.model": "talker"})
    minute = iter(range(1, 60))

    async def calls(model: str, job: str, outcome: str) -> None:
        await new.write(MODEL_CALL, at=reach.NOW + timedelta(minutes=next(minute)), job=job,
                        model=model, duration_ms=1, outcome=outcome)

    async def told() -> tuple[str, list[str]]:
        step = (await new.steps())["second_model"]
        return step["state"], step["keeps"]

    left = ("open", ["keeping_what_has_to_be_checked"])
    assert await told() == left
    # Another model, another job of the same one, and a call that failed say nothing of it.
    await calls("talker", "checking", "ok")
    await calls(SECOND, "talking", "ok")
    await calls(SECOND, "checking", "failed")
    assert await told() == left
    await calls(SECOND, "reviewing", "ok")
    assert await told() == ("done", [])
    await calls(SECOND, "checking", "failed")
    assert await told() == left


async def test_the_second_model_awaited_is_the_one_she_started_with(new: Door) -> None:
    """It is chosen on the page, after this process read the settings."""
    chosen = {"model_routes.lesson_check.provider": "openrouter",
              "model_routes.lesson_check.model": "chosen/second"}
    await new.starts(**{"llm.model": "talker", "llm.provider": "maker"}, **chosen)
    for minute, (model, state) in enumerate(((SECOND, "open"), ("chosen/second", "done")), 1):
        await new.write(MODEL_CALL, at=reach.NOW + timedelta(minutes=minute), job="checking",
                        model=model, duration_ms=1, outcome="ok")
        assert (await new.states())["second_model"] == state, model


async def test_a_second_factor_is_no_passkey(new: Door) -> None:
    held = new.world.proofs.by_holder["first"]
    held[:] = [replace(held[0], kind="second_factor")]
    assert (await new.states())["passkey"] == "open"


async def test_what_somebody_else_said_or_a_stored_wish_is_no_first_answer(new: Door) -> None:
    await new.write(MESSAGES, platform="signal", conversation_id="r", conversation_type="group",
                    sender_id="+15550100", ts=1, body="hello", is_nora=0)
    assert (await new.states())["answer"] == "open"


async def test_a_nora_with_groups_and_rooms_has_those_steps_done(old: Door) -> None:
    states = await old.states()
    assert (states["group"], states["room"]) == ("done", "done")


async def test_a_step_put_aside_asks_for_nobody_until_it_is_taken_up_or_done(new: Door) -> None:
    await new.starts()
    status, said = await new.ask(ASIDE, "model")
    assert (status, said["outcome"], said["payload"]["subject"]) == (200, "complete", "model")
    told = (await new.steps())["model"]
    assert (told["state"], told["keeps"]) == ("aside", ["answering"])
    await new.ask(UP, "model")
    assert (await new.states())["model"] == "open"
    await new.ask(ASIDE, "model")
    await new.starts(**{"llm.model": "talker"})
    await new.key_at_host("")
    assert (await new.states())["model"] == "done", "putting it aside hid that it is done"
    await new.starts()
    assert (await new.states())["model"] == "aside"


async def test_only_who_holds_an_action_on_the_instance_is_told(old: Door) -> None:
    await old.world.add(_allow("bob", Action.MANAGE_CREDENTIALS, INSTANCE))
    for person in ("first", "wsadmin", "bob"):
        assert (await old.read(person))["outcome"] == "ok", person
    for person in ("unitadmin", "unitdelegate", "spaceadmin", "viewer", "carol"):
        found = await old.read(person)
        assert (found["outcome"], found["payload"]) == ("nothing_found", None), person


async def test_a_step_is_put_aside_only_by_who_may_do_it(old: Door) -> None:
    await old.world.add(_allow("bob", Action.MANAGE_CREDENTIALS, INSTANCE))
    assert (await old.ask(ASIDE, "account", "bob"))[1]["outcome"] == "complete"
    assert (await old.ask(ASIDE, "answer", "bob"))[1]["outcome"] == "complete"
    for person, step in (("bob", "model"), ("bob", "group"), ("wsadmin", "account"),
                         ("unitadmin", "group"), ("unitadmin", "answer"), ("viewer", "room")):
        for kind in (ASIDE, UP):
            old.fresh["is"] = False  # it is not theirs, however they prove who they are
            assert (await old.ask(kind, step, person))[1].get("outcome") == "denied", person
            old.fresh["is"] = True
            assert (await old.ask(kind, step, person))[1]["outcome"] == "denied", person


@pytest.mark.parametrize("kind", [ASIDE, UP])
async def test_a_change_of_a_step_needs_fresh_proof(new: Door, kind: str) -> None:
    await new.ask(UP if kind == ASIDE else ASIDE, "model")
    before = await new.states()
    new.fresh["is"] = False
    status, said = await new.ask(kind, "model")
    assert (status, said["error"], await new.states()) == (403, "fresh_proof_required", before)


async def test_the_same_operation_counts_once_and_its_id_is_the_askers_own(new: Door) -> None:
    id_ = str(uuid.uuid4())
    _, first = await new.ask(ASIDE, "room", id_=id_)
    await new.ask(UP, "room")
    _, again = await new.ask(ASIDE, "room", id_=id_)
    assert (again["payload"], (await new.states())["room"]) == (first["payload"], "open")
    for kind, step in ((UP, "room"), (ASIDE, "group")):
        _, other = await new.ask(kind, step, id_=id_)
        assert (other["outcome"], other["payload"]["reason"]) == (
            "rejected", "operation_conflict")
    read = await new.client.get(f"{OPERATIONS}/{id_}", headers=_h("first"))
    assert (await read.json())["payload"] == first["payload"]
    assert (await new.ask(ASIDE, "nothing"))[0] == 400


@pytest.mark.parametrize("lost", ["proofs", "journal", "health", "messages", "starts", "keys"])
async def test_a_step_that_cannot_be_told_leaves_no_answer_that_says_open(
    new: Door, lost: str,
) -> None:
    if lost == "proofs":
        new.world.proofs.down = True
    else:
        table = {"journal": "managed_operation", "health": "source_health_stretch",
                 "messages": "messages", "starts": "deploy_revision",
                 "keys": "host_connection"}[lost]
        async with new.engine.begin() as conn:
            await conn.execute(sa.text(f"ALTER TABLE {table} RENAME TO gone"))
    found = await new.read()
    assert (found["outcome"], found["payload"]) == ("unavailable", None)
