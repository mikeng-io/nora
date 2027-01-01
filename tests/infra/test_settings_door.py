"""Settings at the public door, over PostgreSQL and with the loop of a running Nora beside it: who
reads and changes them, what is refused, and what is told of a change. The door and the loop each
have the login that an install gives them."""

from __future__ import annotations

import asyncio
import functools
import json
import tomllib
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
import tomlkit

from nora.app.api import build_public_door, public_operations, public_routes
from nora.app.live_settings import LiveSettings, SettingsLoop
from nora.app.settings import import_settings
from nora.app.settings_api import (
    DoorSettings,
    manages_settings,
    settings_routes,
    told_changes,
)
from nora.app.settings_operations_api import setting_operations_route
from nora.config import load
from nora.config.provider_catalog import CATALOG
from nora.config.settings import SETTINGS
from nora.domain.access_contract import Action
from nora.domain.api import FreshProofStep, MissingProof, ProofWay, decode_cursor
from nora.domain.resource_registry import INSTANCE
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.revisions import SqlRevisionStore
from nora.infra.sql.schema_managed import MANAGED_OPERATION, SETTING, SETTING_REQUEST
from nora.infra.sql.setting_reads import SqlSettingReads
from nora.infra.sql.setting_requests import SqlSettingRequests
from nora.infra.sql.settings import put_setting
from nora.music.wire import person_names
from nora.people import read_by_management
from nora.presence import composition
from nora.testing.statement_record import FakeStatementRecord
from tests.builders import override_config
from tests.infra.test_settings_store import GENERATED, _write
from tests.process_logins import own_logins
from tests.web.test_management_reach_api import ADMINS, World, _allow, _h, _seeded

OPERATIONS = "/v1/management/operations"
READS = tuple(f"/v1/management/{name}"
              for name in ("settings", "doctrine-layers", "configuration-changes"))
#: What the file holds beside the settings, and nobody is told.
PRIVATE = ("generated.invalid", "GENERATED_KEY", "PLANTED_ABSENT", "planted.invalid", "_env")


@dataclass
class Door:
    client: Any
    engine: Any
    path: Path
    live: LiveSettings
    loop: SettingsLoop
    world: World
    may: dict[str, bool] = field(default_factory=lambda: {"fresh": True, "still": True})
    nora: asyncio.Task[None] | None = None
    logins: tuple[Any, ...] = ()

    def start_nora(self) -> None:
        self.nora = asyncio.create_task(self.loop.run())

    async def stop_nora(self) -> None:
        if self.nora is not None:
            self.nora.cancel()
            await asyncio.gather(self.nora, return_exceptions=True)
            self.nora = None

    async def close(self) -> None:
        await self.stop_nora()
        for engine in (*self.logins, self.engine):
            await engine.dispose()

    async def get(self, path: str, person: str = "unitadmin") -> dict[str, Any]:
        body: dict[str, Any] = await (await self.client.get(path, headers=_h(person))).json()
        return body

    async def items(self, path: str = READS[0]) -> list[dict[str, Any]]:
        body = await self.get(path)
        assert body["outcome"] == "ok", body
        found: list[dict[str, Any]] = body["payload"]["items"]
        return found

    async def setting(self, name: str) -> dict[str, Any]:
        return next(item for item in await self.items() if item["id"] == name)

    async def ask(self, person: str, name: str, *, id_: str = "", **of: Any) -> dict[str, Any]:
        response = await self.client.post(OPERATIONS, headers=_h(person), json={
            "id": id_ or str(uuid.uuid4()), "subject": name,
            "kind": "set_setting" if "value" in of else "unset_setting", **of})
        body: dict[str, Any] = await response.json()
        return {"status": response.status, **body}

    async def held(self) -> tuple[Any, ...]:
        async with self.engine.connect() as conn:
            return tuple([
                [tuple(row) for row in await conn.execute(
                    sa.select(*table.c).order_by(*table.primary_key))]
                for table in (SETTING, MANAGED_OPERATION, SETTING_REQUEST)])


def _add_what_is_private(path: Path) -> None:
    # A provider whose key is not there, and a network that needs reading social networks.
    data = tomllib.loads(path.read_text("utf-8"))
    data["providers"]["keyless"] = {
        "base_url": "http://planted.invalid/v1", "api_key_env": "PLANTED_ABSENT"}
    data["social"] = {**data.get("social", {}), "linkedin": {"enabled": True}}
    data["dreamer"]["model"] = "generated/dreams"
    path.write_text(tomlkit.dumps(data), "utf-8")


async def _open(
    source: str, url: str, logins: dict[str, str], aiohttp_client: Any, tmp_path: Path, path: Path,
) -> Door:
    """The door, with two people who may manage settings beside what else they manage."""
    _write(path, GENERATED)
    engine = create_sql_engine(url)
    if source == "database":
        await import_settings(engine, path, operation_id="generated-import", actor=None)
        _write(path, dict.fromkeys(GENERATED), source=source)
    _add_what_is_private(path)
    world = await _seeded(tmp_path)
    await world.add(*(_allow(person, Action.MANAGE_SETTINGS, INSTANCE)
                      for person in ("unitadmin", "wsadmin")))
    cfg = await asyncio.to_thread(load, path, require_secrets=False)
    live = LiveSettings(cfg, path)
    await SqlRevisionStore(engine).record_deploy(
        started_at=datetime.now(UTC), manifest_status="absent", version=None, git_sha=None,
        built_at=None, image_id=None, hostname="", settings=live.at_start)
    theirs = functools.partial(read_by_management, topology=world.topology,
                               authority=world.authority, manages=manages_settings)
    made = Door(None, engine, path, live, None, world)  # type: ignore[arg-type]

    async def _still(caller: Any, read: Callable[[bool], Awaitable[Any]]) -> Any:
        return await theirs(caller, read if made.may["still"] else lambda _: read(False))

    async def _missing(_caller: Any) -> MissingProof | None:
        return None if made.may["fresh"] else MissingProof(
            FreshProofStep.SECOND_FACTOR, (ProofWay.PASSKEY,))

    of_door, of_main = (create_sql_engine(logins[name]) for name in ("door", "main"))
    made.logins = (of_door, of_main)
    made.loop = SettingsLoop(of_main, path, live, by_management=_still,
                             sleep=lambda _: asyncio.sleep(0.02))
    reads = DoorSettings(cfg, SqlSettingReads(of_door), SqlSettingRequests(of_door),
                         person_names(world.bindings.person))
    made.client = await aiohttp_client(build_public_door(
        routes=settings_routes(reads, by_management=theirs, by_changes=functools.partial(
            read_by_management, topology=world.topology, authority=world.authority,
            manages=told_changes)),
        operations=(setting_operations_route(
            reads.requests, at_host=reads.at_host, by_management=theirs, fresh_proof=_missing,
            wait=60),),
        metrics=world.metrics, bindings=world.bindings, sessions=world.sessions))
    return made


@pytest.fixture
def config_path(example_config_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("GENERATED_KEY", "generated")
    monkeypatch.delenv("PLANTED_ABSENT", raising=False)
    return example_config_path


@pytest.fixture
def logins(clean_pg_url: str) -> Iterator[dict[str, str]]:
    with own_logins(clean_pg_url) as made:
        yield made


@pytest.fixture
async def door(
    clean_pg_url: str, logins: dict[str, str], aiohttp_client: Any, tmp_path: Path,
    config_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[Door]:
    monkeypatch.setenv("DATABASE_URL", clean_pg_url)
    made = await _open("database", clean_pg_url, logins, aiohttp_client, tmp_path, config_path)
    made.start_nora()
    try:
        yield made
    finally:
        await made.close()


async def test_every_setting_is_told_from_its_declaration_and_nothing_private_is(door):
    items = await door.items()
    assert [item["id"] for item in items] == list(SETTINGS)
    assert {item["id"]: item["value"] for item in items} == GENERATED
    for item in items:
        assert set(item["words"]) == {"en", "zh-Hant-HK", "zh-Hans"}
        assert all(said["name"] and said["about"] for said in item["words"].values())
        assert (item["standard"], item["at_host"], item["runs"]) == (False, False, None)
        # Of what another process goes by too, nobody says that it runs.
        assert item["runs_known"] is not bool(item["readers"]), item["id"]
        assert item["changed_at"] and item["changed_by"] is None  # imported at the host
    told = {item["id"]: item for item in items}
    for name in ("llm.provider", "model_routes.lesson_check.provider"):
        assert told[name]["choices"] == ["second", "keyless", *CATALOG], name
    assert told["llm.model"]["default"] is None and told["llm.model"]["choices"] is None
    assert told["cognition.quiet_seconds"]["least"] == 0
    assert "Asia/Kathmandu" in told["cognition.timezone"]["choices"]
    assert set(told["llm.reasoning_effort"]["words"]["zh-Hant-HK"]["choices"]) == set(
        told["llm.reasoning_effort"]["choices"])
    assert [item["id"] for item in items if item["applies"] == "at_once"] == ["heartbeat.enabled"]
    assert not [word for word in PRIVATE if word in json.dumps(items)]


async def test_a_setting_is_set_and_set_back_and_what_runs_is_told_apart(door):
    said = await door.ask("unitadmin", "llm.model", value="new/model", seen="generated/model")
    assert (said["outcome"], said["payload"]["reason"]) == ("complete", None), said
    item = await door.setting("llm.model")
    assert (item["value"], item["runs"], item["changed_by"]) == (
        "new/model", "generated/model", {"id": "unitadmin", "name": "Unitadmin"})
    back = await door.ask("wsadmin", "search.provider", seen="exa")
    assert back["outcome"] == "complete"
    item = await door.setting("search.provider")
    assert (item["value"], item["standard"], item["runs"], item["changed_by"]) == (
        "tavily", True, "exa", None)

    changes = await door.items(READS[2] + "?limit=2")
    assert [(one["subject"], one["before"], one["after"], one["by"]["id"]) for one in changes] == [
        ("search.provider", "exa", None, "wsadmin"),
        ("llm.model", "generated/model", "new/model", "unitadmin")]
    assert {one["change"] for one in changes} == {"setting"}


async def test_the_changes_are_given_page_by_page(door):
    await door.ask("unitadmin", "llm.model", value="new/model", seen="generated/model")
    seen, path = [], READS[2] + "?limit=4"
    cursor: str | None = ""
    while cursor is not None:
        body = await door.get(path + (f"&cursor={cursor}" if cursor else ""))
        seen += [(one["subject"], one["by"]) for one in body["payload"]["items"]]
        cursor = body["payload"]["next_cursor"]
    assert seen[0] == ("llm.model", {"id": "unitadmin", "name": "Unitadmin"})
    assert sorted(seen[1:]) == sorted((name, None) for name in SETTINGS)
    assert "unitadmin" not in str([one["id"] for one in await door.items(READS[2])])


@pytest.mark.parametrize(("name", "of", "reason", "rule"), [
    ("generated.gone", {"value": "x", "seen": None}, "no_such_setting", None),
    ("llm.api_key_env", {"value": "OTHER", "seen": None}, "no_such_setting", None),
    ("search.provider", {"value": "generated", "seen": "exa"}, "not_allowed", None),
    ("search.enabled", {"value": 1, "seen": True}, "not_allowed", None),
    ("cognition.quiet_seconds", {"value": -1, "seen": 123.25}, "not_allowed", None),
    ("llm.provider", {"value": "keyless", "seen": "second"}, "no_credential", None),
    ("llm.provider", {"value": "nowhere", "seen": "second"}, "clash", "no provider of this name"),
    ("llm.model", {"seen": "generated/model"}, "clash", "needs a main model"),
    ("social.enabled", {"value": False, "seen": True}, "clash", "needs reading social networks"),
    ("llm.model", {"value": "x", "seen": "generated/stale"}, "stale_revision", None),
])
async def test_a_change_that_does_not_hold_is_refused_in_words_of_ours(
    door, name, of, reason, rule,
):
    before = (await door.held())[:2]
    id_ = str(uuid.uuid4())
    said = await door.ask("unitadmin", name, id_=id_, **of)
    payload = said["payload"]
    assert (said["status"], said["outcome"], payload["reason"], payload["names"]) == (
        200, "rejected", reason, [name])
    assert payload["rule"] is None if rule is None else rule in payload["rule"]["en"]
    assert rule is None or set(payload["rule"]) == {"en", "zh-Hant-HK", "zh-Hans"}
    assert payload["current"] == ("generated/model" if reason == "stale_revision" else None)
    told = json.dumps(said).replace(name, "")
    assert not [word for word in PRIVATE if word in told]
    assert (await door.held())[:2] == before
    assert (await door.get(f"{OPERATIONS}/{id_}"))["payload"] == payload


async def test_a_change_made_meanwhile_is_told_to_who_did_not_see_it(door):
    seen = (await door.setting("llm.reasoning_effort"))["value"]
    first, second = await asyncio.gather(
        door.ask("unitadmin", "llm.reasoning_effort", value="low", seen=seen),
        door.ask("wsadmin", "llm.reasoning_effort", value="max", seen=seen))
    kept, lost = (first, second) if first["outcome"] == "complete" else (second, first)
    assert (kept["outcome"], lost["outcome"], lost["payload"]["reason"]) == (
        "complete", "rejected", "stale_revision")
    now = (await door.setting("llm.reasoning_effort"))["value"]
    assert lost["payload"]["current"] == now == ("low" if kept is first else "max")


async def test_without_the_action_there_is_nothing_to_read_and_nothing_to_change(door):
    before = await door.held()
    door.may["fresh"] = False  # nobody is asked for a proof of what is not theirs to do
    answers = []
    for person in ("spaceadmin", "roomadmin", "viewer", "bob"):
        for path in READS:
            told = await door.get(path, person)
            assert (told["outcome"], told["payload"]) == ("nothing_found", None), person
        for of in ({"value": "x", "seen": "generated/model"}, {"seen": "generated/model"}):
            said = await door.ask(person, "llm.model", **of)
            answers.append((said["status"], said["outcome"], said["payload"]))
    assert set(answers) == {(200, "denied", None)}
    assert await door.held() == before


async def test_a_change_needs_fresh_proof_either_way(door):
    before = await door.held()
    door.may["fresh"] = False
    for of in ({"value": "x", "seen": "generated/model"}, {"seen": "generated/model"}):
        said = await door.ask("unitadmin", "llm.model", **of)
        assert (said["status"], said["error"]) == (403, "fresh_proof_required")
    assert await door.held() == before


async def test_who_lost_the_action_before_nora_took_the_change_is_denied(door):
    before = (await door.held())[:2]
    door.may["still"] = False
    said = await door.ask("unitadmin", "llm.model", value="x", seen="generated/model")
    assert (said["outcome"], said["payload"]["outcome"]) == ("denied", "denied")
    assert (await door.held())[:2] == before


async def test_the_same_operation_is_one_and_its_id_is_the_askers_own(door):
    id_ = str(uuid.uuid4())
    first = await door.ask("unitadmin", "llm.model", id_=id_, value="a/b", seen="generated/model")
    await door.ask("unitadmin", "llm.model", value="c/d", seen="a/b")
    again = await door.ask("unitadmin", "llm.model", id_=id_, value="a/b", seen="generated/model")
    assert (again["outcome"], again["payload"]) == ("complete", first["payload"])
    assert (await door.setting("llm.model"))["value"] == "c/d"
    other = await door.ask("unitadmin", "llm.model", id_=id_, value="e/f", seen="c/d")
    assert (other["outcome"], other["payload"]["reason"]) == ("rejected", "operation_conflict")
    assert (await door.get(f"{OPERATIONS}/{id_}", "wsadmin"))["outcome"] == "nothing_found"
    mine = await door.ask("wsadmin", "llm.model", id_=id_, value="e/f", seen="c/d")
    assert mine["outcome"] == "complete"
    actors = [row[0] for row in await _rows(door, sa.select(MANAGED_OPERATION.c.actor).where(
        MANAGED_OPERATION.c.kind == "change_settings"))]
    assert sorted(actors) == ["unitadmin", "unitadmin", "wsadmin"]


async def _until(holds: Callable[[], bool]) -> None:
    async with asyncio.timeout(10):
        while not holds():  # noqa: ASYNC110 — the loop under test tells nobody
            await asyncio.sleep(0.02)


async def _rows(door: Door, query: Any) -> list[Any]:
    async with door.engine.begin() as conn:
        return list(await conn.execute(query))


async def test_while_nora_is_stopped_a_change_waits_and_is_not_carried_out_late(door, monkeypatch):
    await door.stop_nora()
    monkeypatch.setattr("nora.app.settings_operations_api.monotonic", _hurried())
    ids = [str(uuid.uuid4()) for _ in range(2)]
    for id_, name in zip(ids, ("llm.model", "speech.tts.voice"), strict=True):
        said = await door.ask("unitadmin", name, id_=id_, value="new/value", seen=GENERATED[name])
        assert (said["status"], said["outcome"]) == (200, "pending")
    async with door.engine.begin() as conn:
        await conn.execute(sa.update(SETTING_REQUEST).where(
            SETTING_REQUEST.c.id == uuid.UUID(ids[0])).values(
                asked_at=sa.text("clock_timestamp() - interval '31 seconds'")))
    assert (await door.loop.once(), await door.loop.once()) == (True, False)
    late, done = [(await door.get(f"{OPERATIONS}/{id_}"))["payload"] for id_ in ids]
    assert (late["outcome"], late["reason"], done["outcome"]) == (
        "unavailable", "not_carried_out", "complete")
    values = {item["id"]: item["value"] for item in await door.items()}
    assert (values["llm.model"], values["speech.tts.voice"]) == ("generated/model", "new/value")


def _hurried() -> Callable[[], float]:
    now = iter(range(0, 10_000, 100))
    return lambda: float(next(now))


async def test_what_nora_took_before_she_stopped_is_carried_out_once_she_is_back(door):
    await door.stop_nora()
    requests, id_ = SqlSettingRequests(door.engine), uuid.uuid4()
    await requests.ask_setting(id_, person_id="unitadmin", name="llm.model", value="new/model",
                               seen="generated/model")
    assert await requests.take_request() is not None
    await _asked_ago(door, "1 minute")
    assert await door.loop.once()
    assert (await door.get(f"{OPERATIONS}/{id_}"))["payload"]["outcome"] == "complete"
    assert (await door.setting("llm.model"))["value"] == "new/model"


async def _asked_ago(door: Door, ago: str) -> None:
    async with door.engine.begin() as conn:
        await conn.execute(sa.update(SETTING_REQUEST).values(
            asked_at=sa.func.clock_timestamp() - sa.text(f"interval '{ago}'")))


async def _taken(door: Door) -> uuid.UUID:
    """A change that Nora took and has not answered."""
    await door.stop_nora()
    requests, id_ = SqlSettingRequests(door.engine), uuid.uuid4()
    await requests.ask_setting(id_, person_id="unitadmin", name="llm.model", value="new/model",
                               seen="generated/model")
    assert await requests.take_request() is not None
    return id_


async def test_what_nora_could_not_finish_in_time_is_never_carried_out(door):
    id_ = await _taken(door)
    await _asked_ago(door, "121 seconds")
    before = (await door.held())[:2]
    assert (await door.loop.once(), await door.loop.once()) == (True, False)
    said = (await door.get(f"{OPERATIONS}/{id_}"))["payload"]
    assert (said["outcome"], said["reason"]) == ("unavailable", "not_carried_out")
    assert (await door.held())[:2] == before


@pytest.mark.parametrize("ago", ["1 second", "1 hour"])
async def test_what_was_carried_out_is_told_so_whatever_came_between(door, monkeypatch, ago):
    """The answer could not be written, and then the action went or the time was over."""
    id_, answer = await _taken(door), SqlSettingRequests.answer_request

    async def _broken(*_: Any) -> None:
        raise OSError("no database")

    monkeypatch.setattr(SqlSettingRequests, "answer_request", _broken)
    with pytest.raises(OSError, match="no database"):
        await door.loop.once()
    monkeypatch.setattr(SqlSettingRequests, "answer_request", answer)
    door.may["still"] = False
    await _asked_ago(door, ago)
    await door.loop.once()
    assert (await door.get(f"{OPERATIONS}/{id_}"))["payload"]["outcome"] == "complete"
    assert (await door.setting("llm.model"))["value"] == "new/model"


async def test_one_that_is_tried_again_holds_no_other_up(door):
    await _taken(door)
    requests, later = SqlSettingRequests(door.engine), uuid.uuid4()
    await requests.ask_setting(later, person_id="wsadmin", name="speech.tts.voice", value="Other",
                               seen="Generated")
    taken = await requests.take_request()
    assert taken is not None and taken.id == later


async def test_nora_takes_nothing_that_the_door_ends_in_the_same_moment(door):
    await door.stop_nora()
    requests, id_ = SqlSettingRequests(door.engine), uuid.uuid4()
    await requests.ask_setting(id_, person_id="unitadmin", name="llm.model", value="new/model",
                               seen="generated/model")
    async with door.engine.connect() as ending:
        await ending.execute(sa.update(SETTING_REQUEST).values(state="undone"))
        taking = asyncio.create_task(requests.take_request())
        async with door.engine.connect() as watching, asyncio.timeout(10):
            # Another session ends the wait, and only the server can say that it began.
            while not await watching.scalar(sa.text(
                    "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                    "AND datname = current_database()")):
                await watching.rollback()  # the view is one snapshot for each transaction
                await asyncio.sleep(0.02)
        await ending.commit()
        assert await taking is None
    [state] = await _rows(door, sa.select(SETTING_REQUEST.c.state))
    assert state[0] == "undone"


async def test_the_loop_goes_on_after_any_error(door, monkeypatch, caplog):
    take = SqlSettingRequests.take_request
    broken = [ValueError("SECRET"), ValueError("SECRET"), KeyError("SECRET")]

    async def _take(self: Any) -> Any:
        if broken:
            raise broken.pop(0)
        return await take(self)

    monkeypatch.setattr(SqlSettingRequests, "take_request", _take)
    said = await door.ask("unitadmin", "llm.model", value="new/model", seen="generated/model")
    assert (said["outcome"], broken) == ("complete", [])
    assert "SECRET" not in caplog.text
    assert [caplog.text.count(f"kept up ({name})") for name in ("ValueError", "KeyError")] == [1, 1]


async def test_no_cursor_and_no_id_names_who_asked(door):
    for value, seen in (("a/b", "generated/model"), ("c/d", "a/b")):
        await door.ask("unitadmin", "llm.model", value=value, seen=seen)
    cursor = (await door.get(READS[2] + "?limit=1"))["payload"]["next_cursor"]
    assert "unitadmin" not in json.dumps(decode_cursor(cursor))
    held = [row[0] for row in await _rows(door, sa.select(MANAGED_OPERATION.c.operation_id))]
    assert not [id_ for id_ in held if "unitadmin" in id_]


async def test_the_position_collector_asks_what_is_set_where_the_database_holds_it(
    door, monkeypatch,
):
    made: list[Any] = []
    monkeypatch.setattr(composition, "PresenceCollector", lambda **of: made.append(of))
    monkeypatch.setattr(composition, "_file_circles", lambda *_: ((), None, None, None))
    cfg = await asyncio.to_thread(load, door.path)
    cfg = override_config(cfg, {"identity.backend": "file"})
    monkeypatch.setitem(cfg._credentials, cfg.presence.auth_token_env, "generated")
    composition.build_collector(cfg, engine=door.engine)
    still_on = made[0]["still_on"]
    assert await still_on() is True
    item = await door.setting("presence.enabled")
    assert (item["value"], item["runs_known"], item["readers"]) == (
        True, False, ["position_collector", "public_door"])
    await door.ask("unitadmin", "presence.enabled", value=False, seen=True)
    assert await still_on() is False
    await door.ask("unitadmin", "presence.enabled", seen=False)
    assert await still_on() is False  # not set is off
    composition.build_collector(override_config(cfg, {"settings.source": "file"}),
                                engine=door.engine)
    assert made[1]["still_on"] is None


async def test_what_counts_at_once_reaches_the_running_nora_and_the_rest_waits(door):
    assert door.live.value_of("heartbeat.enabled") is True
    await door.ask("unitadmin", "heartbeat.enabled", value=False, seen=True)
    await door.ask("unitadmin", "speech.tts.voice", value="Other", seen="Generated")
    await _until(lambda: not door.live.value_of("heartbeat.enabled"))
    assert (await door.setting("heartbeat.enabled"))["runs"] is None
    assert door.live.value_of("speech.tts.voice") == "Generated"
    assert (await door.setting("speech.tts.voice"))["runs"] == "Generated"
    # A change that did not come through the door is taken up as well.
    await door.stop_nora()
    async with door.engine.begin() as conn:
        await put_setting(conn, "heartbeat.enabled", True, operation_id="generated-import")
    await door.loop.once()
    assert door.live.value_of("heartbeat.enabled") is True


async def test_while_the_settings_cannot_be_read_the_last_read_holds(door, caplog):
    await _until(lambda: door.loop._taken_up is not None)
    async with door.engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE setting RENAME TO setting_away"))
    try:
        assert (await door.get(READS[0]))["outcome"] == "unavailable"
        await asyncio.sleep(0.2)
        assert door.live.value_of("heartbeat.enabled") is True
        assert caplog.text.count("the last read holds") == 1
    finally:
        async with door.engine.begin() as conn:
            await conn.execute(sa.text("ALTER TABLE setting_away RENAME TO setting"))
    await door.ask("unitadmin", "heartbeat.enabled", value=False, seen=True)
    await _until(lambda: not door.live.value_of("heartbeat.enabled"))


async def test_a_value_this_release_does_not_allow_is_told_with_what_holds_instead(door):
    async with door.engine.begin() as conn:
        for name, value in (("presence.enabled", "yes"), ("cognition.quiet_seconds", -5),
                            ("generated.gone", "left")):
            await put_setting(conn, name, value, operation_id="generated-import")
    items = {item["id"]: item for item in await door.items()}
    told = {name: (items[name]["value"], items[name]["ignored"])
            for name in ("presence.enabled", "cognition.quiet_seconds", "llm.model")}
    assert told == {"presence.enabled": (False, "yes"), "cognition.quiet_seconds": (1800.0, -5),
                    "llm.model": ("generated/model", None)}
    assert (await door.ask("unitadmin", "presence.enabled", value=True, seen="yes"))[
        "outcome"] == "complete"
    assert (await door.ask("unitadmin", "generated.gone", seen="left"))["outcome"] == "complete"


async def test_what_runs_is_not_known_until_a_start_recorded_it(door):
    await SqlRevisionStore(door.engine).record_deploy(
        started_at=datetime.now(UTC), manifest_status="absent", version=None, git_sha=None,
        built_at=None, image_id=None, hostname="")
    item = await door.setting("llm.model")
    assert (item["runs"], item["runs_known"]) == (None, False)
    assert (await door.setting("heartbeat.enabled"))["runs_known"] is True


async def test_only_the_version_of_each_layer_of_her_doctrine_is_told(door):
    async def loaded(law: str) -> dict[str, str]:
        await SqlRevisionStore(door.engine).record_instructions(
            corpus="doctrine", loaded_at=datetime.now(UTC), assembled_sha256=None, hostname="",
            files={"core/identity.md": "---\nname: identity\nkind: identity\n---\nSECRET",
                   "core/constraints.md": f"---\nkind: constraint\n---\n{law}",
                   "rooms/conduct.md": "---\nkind: conduct\n---\nSECRET"})
        items = await door.items(READS[1])
        assert "SECRET" not in json.dumps(items)
        return {item["id"]: item["version"] for item in items}

    empty = await door.get(READS[1])
    assert (empty["payload"]["items"], empty["payload"]["complete"]) == ([], False)
    one, other = await loaded("SECRET one"), await loaded("SECRET two")
    assert list(one) == ["character", "law", "practice"]
    assert {name for name in one if one[name] != other[name]} == {"law"}


async def test_where_the_file_holds_them_they_are_read_and_nothing_is_changed(
    clean_pg_url, logins, aiohttp_client, tmp_path, config_path,
):
    door = await _open("file", clean_pg_url, logins, aiohttp_client, tmp_path, config_path)
    before = await door.held()
    items = await door.items()
    assert {item["id"]: item["value"] for item in items} == GENERATED
    assert {(item["at_host"], item["applies"], item["changed_at"]) for item in items} == {
        (True, "next_start", None)}
    for of in ({"value": "x", "seen": "generated/model"}, {"seen": "generated/model"}):
        said = await door.ask("unitadmin", "llm.model", **of)
        assert (said["outcome"], said["payload"]["reason"]) == ("rejected", "at_host")
    assert await door.held() == before
    assert not door.live.changes  # so no Nora on such a host carries anything out
    await door.close()


async def test_a_route_that_is_still_in_the_file_is_told_as_the_hosts_until_it_is_stored(door):
    name = "model_routes.dreamer.model"
    async with door.engine.begin() as conn:
        await conn.execute(sa.delete(SETTING).where(SETTING.c.name == name))
    data = tomllib.loads(door.path.read_text("utf-8"))
    data["model_routes"]["dreamer"] = {"model": "filed/dreams"}
    door.path.write_text(tomlkit.dumps(data), "utf-8")
    cfg = await asyncio.to_thread(load, door.path, require_secrets=False)

    async def told() -> tuple[Any, ...]:
        reads = DoorSettings(cfg, SqlSettingReads(door.engine), SqlSettingRequests(door.engine),
                             person_names(door.world.bindings.person))
        items = {item.id: item for item in (await reads.settings()).items}
        assert not items["model_routes.dreamer.provider"].at_host
        return items[name].value, items[name].at_host, items[name].standard

    assert await told() == ("filed/dreams", True, False)
    said = await door.ask("unitadmin", name, value="other/dreams", seen=None)
    assert (said["outcome"], said["payload"]["reason"]) == ("rejected", "in_file")
    await import_settings(door.engine, door.path, operation_id="brought-in", actor=None)
    assert await told() == ("filed/dreams", False, False)
    back = await door.ask("unitadmin", name, seen="filed/dreams")
    assert (back["outcome"], back["payload"]["reason"]) == ("rejected", "in_file")
    assert await told() == ("filed/dreams", False, False)


async def test_the_door_as_it_is_built_opens_to_manage_settings_and_to_nothing_else(
    door, aiohttp_client, tmp_path,
):
    world = await _seeded(tmp_path)  # everything else somebody may manage, and not this
    await world.add(_allow("members", Action.MANAGE_CREDENTIALS, INSTANCE))
    cfg = await asyncio.to_thread(load, door.path, require_secrets=False)
    settings = DoorSettings(cfg, SqlSettingReads(door.engine), SqlSettingRequests(door.engine),
                            person_names(world.bindings.person))
    client = await aiohttp_client(build_public_door(
        routes=public_routes(bindings=world.bindings, sessions=world.sessions,
                             topology=world.topology, authority=world.authority, settings=settings),
        operations=public_operations(
            bindings=world.bindings, sessions=world.sessions, statements=FakeStatementRecord(),
            fresh_proof_seconds=300, topology=world.topology, authority=world.authority,
            settings=settings,
            documents=SimpleNamespace(),  # type: ignore[arg-type]
            document_readers=SimpleNamespace()),  # type: ignore[arg-type]
        metrics=world.metrics, bindings=world.bindings, sessions=world.sessions))
    before = await door.held()
    for person in (*ADMINS, "members"):
        for path in READS:
            body = await (await client.get(path, headers=_h(person))).json()
            if (person, path) == ("members", READS[2]):  # who manages credentials reads theirs
                assert (body["outcome"], body["payload"]["items"]) == ("ok", [])
                continue
            assert body["outcome"] == "nothing_found", person
        response = await client.post(OPERATIONS, headers=_h(person), json={
            "id": str(uuid.uuid4()), "kind": "set_setting", "subject": "llm.model",
            "value": "x", "seen": "generated/model"})
        assert (await response.json())["outcome"] == "denied", person
    # Nor does the loop as Nora starts it take their word for it.
    loop = door.live.loop(door.engine, SimpleNamespace(
        topology=world.topology, authority=world.authority))
    assert door.live.changes and await door.held() == before
    await door.stop_nora()
    asked = uuid.uuid4()
    await SqlSettingRequests(door.engine).ask_setting(
        asked, person_id="wsadmin", name="llm.model", value="x", seen="generated/model")
    assert await loop.once()
    [state] = await _rows(door, sa.select(SETTING_REQUEST.c.state).where(
        SETTING_REQUEST.c.id == asked))
    assert state[0] == "denied"

    await world.add(_allow("viewer", Action.MANAGE_SETTINGS, INSTANCE))
    for path in READS:
        body = await (await client.get(path, headers=_h("viewer"))).json()
        assert body["outcome"] == "ok", path
    asked = uuid.uuid4()
    await SqlSettingRequests(door.engine).ask_setting(
        asked, person_id="viewer", name="llm.model", value="x", seen="generated/model")
    assert await loop.once()
    [state] = await _rows(door, sa.select(SETTING_REQUEST.c.state).where(
        SETTING_REQUEST.c.id == asked))
    assert state[0] == "complete"
