"""Settings in the database, against PostgreSQL: the one way to change them, the import of a
config.toml, the comparison with it, and a start that takes them from there."""

from __future__ import annotations

import asyncio
import tomllib
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
import tomlkit
from sqlalchemy.exc import IntegrityError

from nora.__main__ import build_parser
from nora.app import cli
from nora.app.settings import (
    Change,
    SettingRefusedError,
    change_settings,
    compare_settings,
    import_settings,
)
from nora.app.settings_cli import DIFFERENT
from nora.config import load
from nora.config.settings import SETTINGS
from nora.domain.managed import OperationConflictError
from nora.infra.sql import create_sql_engine
from nora.infra.sql.settings import lock_settings, put_setting, read_settings
from tests.unit.bedrock_wire import ERGO, NOVA, REGION, made_up_sign_in

#: A value for every declared setting that is not its default.
GENERATED: dict[str, Any] = {
    "llm.provider": "second", "llm.model": "generated/model", "llm.reasoning_effort": "high",
    "cognition.timezone": "Asia/Kathmandu", "cognition.quiet_seconds": 123.25,
    "heartbeat.enabled": True, "search.enabled": True, "search.provider": "exa",
    "social.enabled": True, "presence.enabled": True,
    **{f"model_routes.{purpose}.provider": "second"
       for purpose in ("lesson_check", "judge", "dreamer", "vision")},
    "model_routes.lesson_check.model": "generated/checks",
    "model_routes.judge.model": "generated/judges",
    "model_routes.dreamer.model": "generated/dreams",
    "model_routes.vision.model": "generated/media",
    "media.describe.image.model": "generated/eyes", "image_gen.enabled": True,
    "speech.stt.enabled": True, "speech.tts.enabled": True, "speech.tts.voice": "Generated",
}


@pytest.fixture
async def engine(clean_pg_url: str) -> AsyncIterator[Any]:
    eng = create_sql_engine(clean_pg_url)
    try:
        yield eng
    finally:
        await eng.dispose()


def _write(path: Path, values: dict[str, Any], *, source: str = "file") -> None:
    """The file with each of these set, or taken out where the value is None."""
    data = tomllib.loads(path.read_text("utf-8"))
    data["settings"] = {"source": source}
    data["providers"] = {"second": {"base_url": "http://generated.invalid/v1",
                                    "api_key_env": "GENERATED_KEY"}}
    for name, value in values.items():
        *tables, key = name.split(".")
        table = data
        for part in tables:
            table = table.setdefault(part, {})
        if value is None:
            table.pop(key, None)
        else:
            table[key] = value
    path.write_text(tomlkit.dumps(data), "utf-8")


@pytest.fixture
def config_path(example_config_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("GENERATED_KEY", "generated")
    _write(example_config_path, GENERATED)
    return example_config_path


async def _import(engine: Any, path: Path, id_: str = "generated-import") -> tuple[str, ...]:
    return await import_settings(engine, path, operation_id=id_, actor="generated-person")


async def _change(engine: Any, path: Path, *changes: Change, id_: str = "generated-change"):
    await change_settings(engine, path, changes, operation_id=id_, actor="generated-person")


async def _counts(engine: Any) -> tuple[int, int, int]:
    async with engine.connect() as conn:
        row = (await conn.execute(sa.text(
            "SELECT (SELECT count(*) FROM setting), (SELECT count(*) FROM managed_operation), "
            "(SELECT count(*) FROM row_history WHERE table_name = 'setting')"))).one()
    return row[0], row[1], row[2]


async def test_the_config_from_imported_rows_is_the_one_the_file_gives(
    engine, config_path, clean_pg_url,
):
    from_file = load(config_path, require_secrets=False)
    assert set(await _import(engine, config_path)) == set(SETTINGS)
    assert read_settings(clean_pg_url) == GENERATED
    assert await compare_settings(engine, config_path) == ((), ())
    _write(config_path, dict.fromkeys(SETTINGS), source="database")
    from_rows = load(config_path, require_secrets=False)
    one, other = from_file.model_dump(), from_rows.model_dump()
    assert (one.pop("settings"), other.pop("settings")) == (
        {"source": "file"}, {"source": "database"})
    assert one == other
    assert from_rows.media.describe.image.model_fields_set == (
        from_file.media.describe.image.model_fields_set)


async def test_an_import_is_one_operation_and_a_second_one_changes_nothing(engine, config_path):
    await _import(engine, config_path)
    count = len(SETTINGS)
    assert await _counts(engine) == (count, 1, count)
    assert await _import(engine, config_path, "generated-second") == ()
    assert await _counts(engine) == (count, 1, count)
    async with engine.connect() as conn:
        by = (await conn.execute(sa.text(
            "SELECT kind, state, actor, snapshot #>> '{changes,llm.model,to}' "
            "FROM managed_operation"))).one()
    assert tuple(by) == ("import_settings", "complete", "generated-person", "generated/model")


async def test_an_import_stores_all_or_nothing(engine, config_path):
    _write(config_path, {"cognition.quiet_seconds": -1})
    with pytest.raises(SettingRefusedError) as refused:
        await _import(engine, config_path)
    assert (refused.value.why, refused.value.names) == (
        "not_allowed", ("cognition.quiet_seconds",))
    assert await _counts(engine) == (0, 0, 0)


async def test_a_comparison_names_each_planted_difference_and_no_other(engine, config_path):
    await _import(engine, config_path)
    _write(config_path, {"llm.model": "planted/model", "search.enabled": False,
                         "speech.tts.voice": None})
    differ, unknown = await compare_settings(engine, config_path)
    assert {(one.name, one.in_file, one.in_database) for one in differ} == {
        ("llm.model", "planted/model", "generated/model"), ("search.enabled", False, True),
        ("speech.tts.voice", None, "Generated")}
    assert unknown == ()


async def test_a_change_is_recorded_with_what_it_was_and_who_made_it(engine, config_path):
    await _import(engine, config_path)
    await _change(engine, config_path, Change("cognition.quiet_seconds", 60, 123.25),
                  Change("speech.tts.voice", None, "Generated"))
    async with engine.connect() as conn:
        recorded = (await conn.execute(sa.text(
            "SELECT actor, snapshot FROM managed_operation WHERE kind = 'change_settings'"))).one()
        kept = (await conn.execute(sa.text(
            "SELECT op, image ->> 'number_value' FROM row_history WHERE table_name = 'setting' "
            "AND row_key ->> 'name' = 'cognition.quiet_seconds' ORDER BY id"))).all()
    assert tuple(recorded) == ("generated-person", {"changes": {
        "cognition.quiet_seconds": {"from": 123.25, "to": 60},
        "speech.tts.voice": {"from": "Generated", "to": None}}})
    assert [tuple(row) for row in kept] == [("insert", "123.25"), ("update", "60")]
    differ, _ = await compare_settings(engine, config_path)
    assert {one.name: one.in_database for one in differ} == {
        "cognition.quiet_seconds": 60, "speech.tts.voice": None}


@pytest.mark.parametrize(("change", "why"), [
    (Change("llm.base_url", "http://generated.invalid", None), "undeclared"),
    (Change("search.enabled", "yes", True), "not_allowed"),
    (Change("search.enabled", 0, True), "not_allowed"),
    (Change("cognition.quiet_seconds", True, 123.25), "not_allowed"),
    (Change("cognition.quiet_seconds", float("nan"), 123.25), "not_allowed"),
    (Change("cognition.quiet_seconds", -1, 123.25), "not_allowed"),
    (Change("cognition.timezone", "Nowhere/Generated", "Asia/Kathmandu"), "not_allowed"),
    (Change("search.provider", "generated", "exa"), "not_allowed"),
    (Change("llm.model", " ", "generated/model"), "not_allowed"),
    (Change("llm.model", "other/model", "generated/stale"), "changed_since"),
    (Change("heartbeat.enabled", False, 1), "changed_since"),
    # Rules across keys: the file names no such provider, and she cannot be without a model.
    (Change("llm.provider", "generated", "second"), "clash"),
    (Change("llm.model", None, "generated/model"), "clash"),
])
async def test_a_change_that_does_not_hold_is_refused_and_nothing_is_stored(
    engine, config_path, change, why,
):
    await _import(engine, config_path)
    before = await _counts(engine)
    beside = Change("speech.tts.voice", "Other", "Generated")
    with pytest.raises(SettingRefusedError) as refused:
        await _change(engine, config_path, beside, change)
    assert refused.value.why == why and change.name in refused.value.names
    assert await _counts(engine) == before


async def test_a_provider_whose_key_is_not_set_is_not_stored(engine, config_path, monkeypatch):
    data = tomllib.loads(config_path.read_text("utf-8"))
    data["providers"]["keyless"] = {"base_url": "http://generated.invalid/v1",
                                    "api_key_env": "GENERATED_ABSENT"}
    config_path.write_text(tomlkit.dumps(data), "utf-8")
    await _import(engine, config_path)
    before = await _counts(engine)
    change = Change("llm.provider", "keyless", "second")
    monkeypatch.delenv("GENERATED_ABSENT", raising=False)
    with pytest.raises(SettingRefusedError) as refused:
        await _change(engine, config_path, change)
    assert refused.value.why == "credential"
    assert "GENERATED_ABSENT" not in str(refused.value) + refused.value.detail
    assert await _counts(engine) == before
    monkeypatch.setenv("GENERATED_ABSENT", "generated")
    await _change(engine, config_path, change)


async def test_a_bedrock_provider_is_not_stored_where_there_is_no_aws_sign_in(
    engine, config_path, monkeypatch, tmp_path,
):
    data = tomllib.loads(config_path.read_text("utf-8"))
    data["providers"]["aws"] = {"api": "bedrock-converse", "region": REGION}
    data["media"]["comprehension"] = False
    data["speech"]["tts"]["format"] = {"mode": "normalise"}
    data["proactive"]["reasoning_effort"] = "low"
    data["dreamer"] |= {"model": ERGO, "reasoning_effort": "low", "max_tokens": 16_000}
    data["judge"]["model"] = NOVA
    config_path.write_text(tomlkit.dumps(data), "utf-8")
    await _import(engine, config_path)
    before = await _counts(engine)
    changes = (Change("llm.provider", "aws", "second"),
               Change("llm.model", NOVA, GENERATED["llm.model"]),
               Change("llm.reasoning_effort", "none", "high"))
    made_up_sign_in(monkeypatch, tmp_path)
    monkeypatch.delenv("AWS_ACCESS_KEY_ID")
    monkeypatch.delenv("AWS_SECRET_ACCESS_KEY")
    with pytest.raises(SettingRefusedError) as refused:
        await _change(engine, config_path, *changes)
    assert refused.value.why == "credential" and "AWS sign-in" in refused.value.detail
    assert await _counts(engine) == before
    made_up_sign_in(monkeypatch, tmp_path)
    await _change(engine, config_path, *changes)


async def test_a_model_that_would_judge_its_own_lessons_is_not_stored(engine, config_path):
    routes = [name for name in SETTINGS if name.startswith("model_routes.")]
    _write(config_path, {"judge.model": "generated/judge", "dreamer.model": None,
                         **dict.fromkeys(routes)})
    await _import(engine, config_path)
    with pytest.raises(SettingRefusedError) as refused:
        await _change(engine, config_path, Change("llm.model", "generated/judge", GENERATED[
            "llm.model"]))
    assert refused.value.why == "clash"


CHECK, DREAMS = "model_routes.lesson_check.model", "model_routes.dreamer.model"


@pytest.mark.parametrize(("name", "value", "other"), [
    (CHECK, "openai/gpt-x", DREAMS), (CHECK, "models/gpt-x", DREAMS),
    (DREAMS, "openai/gpt-x", CHECK), (DREAMS, "models/gpt-x", CHECK)])
async def test_a_choice_of_one_model_for_both_is_refused_under_another_makers_prefix(
    engine, config_path, name, value, other,
):
    await _import(engine, config_path)
    await _change(engine, config_path, Change(other, "gpt-x", GENERATED[other]), id_="first")
    before = await _counts(engine)
    with pytest.raises(SettingRefusedError) as refused:
        await _change(engine, config_path, Change(name, value, GENERATED[name]))
    assert refused.value.why == "clash" and refused.value.rule is not None
    assert refused.value.rule["en"] == "A model may not check what it wrote itself."
    assert await _counts(engine) == before
    await _change(engine, config_path, Change(name, "openai/gpt-y", GENERATED[name]))


async def test_a_host_that_runs_with_such_a_pair_brings_it_in_and_changes_everything_else(
    engine, config_path,
):
    _write(config_path, {CHECK: "check/default", DREAMS: "reflect/default"})
    await _import(engine, config_path)
    _write(config_path, dict.fromkeys(SETTINGS), source="database")
    assert load(config_path, starting=True).model_routes["dreamer"].model == "reflect/default"
    await _change(engine, config_path, Change("cognition.quiet_seconds", 60, 123.25), id_="one")
    await _change(engine, config_path, Change("llm.model", "other/model", "generated/model"))
    with pytest.raises(SettingRefusedError) as refused:
        await _change(engine, config_path, Change(DREAMS, "third/default", "reflect/default"),
                      id_="two")
    assert refused.value.why == "clash"


async def test_an_import_takes_a_main_model_that_the_judge_has_under_its_makers_prefix(
    engine, config_path,
):
    """She reflects with her main model here, which is a setting, and the judge is the file's."""
    routes = [name for name in SETTINGS if name.startswith("model_routes.")]
    _write(config_path, {"judge.model": "maker/talker", "llm.model": "talker",
                         "dreamer.model": None, **dict.fromkeys(routes)})
    assert "llm.model" in await _import(engine, config_path)
    _write(config_path, dict.fromkeys(SETTINGS), source="database")
    assert load(config_path, starting=True).llm.model == "talker"


async def test_a_route_is_not_set_back_while_the_file_still_has_it(engine, config_path):
    await _import(engine, config_path)
    _write(config_path, {name: None for name in SETTINGS if name != DREAMS}, source="database")
    before = await _counts(engine)
    with pytest.raises(SettingRefusedError) as refused:
        await _change(engine, config_path, Change(DREAMS, None, GENERATED[DREAMS]))
    assert (refused.value.why, refused.value.names) == ("in_file", (DREAMS,))
    assert await _counts(engine) == before
    _write(config_path, {DREAMS: None}, source="database")
    await _change(engine, config_path, Change(DREAMS, None, GENERATED[DREAMS]))
    assert DREAMS not in read_settings(engine.url.render_as_string(hide_password=False))


async def test_a_stored_name_this_release_does_not_declare_can_be_set_back(engine, config_path):
    await _import(engine, config_path)
    async with engine.begin() as conn:
        await put_setting(conn, "generated.gone", "left", operation_id="generated-import")
    with pytest.raises(SettingRefusedError) as refused:
        await _change(engine, config_path, Change("generated.gone", "other", "left"))
    assert refused.value.why == "undeclared"
    await _change(engine, config_path, Change("generated.gone", None, "left"))
    assert (await compare_settings(engine, config_path)) == ((), ())


async def test_a_change_is_refused_while_the_file_still_sets_it_too(engine, config_path):
    await _import(engine, config_path)
    _write(config_path, {}, source="database")
    change = Change("llm.model", "other/model", "generated/model")
    with pytest.raises(SettingRefusedError) as refused:
        await _change(engine, config_path, change)
    assert (refused.value.why, refused.value.names) == ("in_file", ("llm.model",))
    _write(config_path, {"llm.model": None}, source="database")
    await _change(engine, config_path, change)
    assert load(config_path, require_secrets=False).llm.model == "other/model"


async def _waits(engine: Any) -> bool:
    async with engine.connect() as conn:
        return bool(await conn.scalar(sa.text(
            "SELECT count(*) FROM pg_locks WHERE NOT granted AND relation = 'setting'::regclass "
            "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())")))


async def test_a_change_waits_for_the_one_under_way_and_is_checked_against_it(
    engine, config_path,
):
    # A Bedrock provider and a spoken reply worded by a model hold alone and not together.
    data = tomllib.loads(config_path.read_text("utf-8"))
    data["providers"]["aws"] = {"api": "bedrock-converse", "region": "us-east-1"}
    data["model_routes"] = {"vision": {"provider": "second", "model": "generated/eyes"}}
    data["reaction"] = {**data.get("reaction", {}), "enabled": False}
    data["speech"]["tts"]["format"] = {"mode": "model"}
    data["speech"]["tts"]["enabled"] = False
    config_path.write_text(tomlkit.dumps(data), "utf-8")
    await _import(engine, config_path)
    async with engine.begin() as conn:  # another writer, who has not finished
        await lock_settings(conn)
        await put_setting(conn, "speech.tts.enabled", True, operation_id="generated-import")
        waiting = asyncio.create_task(
            _change(engine, config_path, Change("llm.provider", "aws", "second")))
        while not (waiting.done() or await _waits(engine)):
            pass
    with pytest.raises(SettingRefusedError) as refused:
        await waiting
    assert refused.value.why == "clash"
    assert "speech_format cannot run" in refused.value.detail


async def test_the_same_operation_twice_is_one_and_its_id_serves_no_other(engine, config_path):
    await _import(engine, config_path)
    change = Change("llm.model", "other/model", "generated/model")
    await _change(engine, config_path, change)
    before = await _counts(engine)
    await _change(engine, config_path, change)
    assert await _counts(engine) == before
    with pytest.raises(OperationConflictError):
        await _change(engine, config_path, Change("llm.model", "third/model", "other/model"))
    assert await _counts(engine) == before


@pytest.mark.parametrize("columns", [
    {"text_value": "generated", "flag_value": True}, {"text_value": "generated", "number_value": 1},
    {},
])
async def test_the_table_takes_exactly_one_value_in_a_row(engine, columns):
    async with engine.begin() as conn:
        await conn.execute(sa.text("INSERT INTO managed_operation (operation_id, kind, state) "
                                   "VALUES ('generated', 'generated', 'complete')"))
    row = {"name": "generated", "operation_id": "generated", **columns}
    names = ", ".join(row)
    with pytest.raises(IntegrityError, match="ck_setting_one_value"):
        async with engine.begin() as conn:
            await conn.execute(sa.text(f"INSERT INTO setting ({names}) VALUES "  # noqa: S608
                                       f"({', '.join(f':{name}' for name in row)})"), row)


def test_a_database_without_the_table_holds_no_setting(empty_pg_url):
    assert read_settings(empty_pg_url) == {}


def _run(*argv: str) -> int:
    return cli.run(build_parser().parse_args(list(argv)))


def test_the_commands_say_what_they_did_and_quote_no_address(config_path, clean_pg_url, capsys):
    where = ("--config", str(config_path))
    assert _run("settings", "import", *where) == 0
    assert "stored llm.model" in capsys.readouterr().out
    assert _run("settings", "import", *where) == 0
    assert "nothing to store" in capsys.readouterr().out
    assert _run("settings", "compare", *where) == 0
    assert capsys.readouterr().out.strip() == "no difference"
    _write(config_path, {"llm.model": "planted/model"})
    assert _run("settings", "compare", *where) == DIFFERENT
    said = capsys.readouterr().out
    assert said.strip() == "llm.model: config.toml 'planted/model'; database 'generated/model'"
    _write(config_path, {"llm.provider": "generated"})
    assert _run("settings", "import", *where) == 1
    refused = capsys.readouterr().err
    assert "nothing was stored" in refused and "unknown default model provider" in refused
    assert not [word for word in ("generated.invalid", "GENERATED_KEY", clean_pg_url)
                if word in said + refused]


@pytest.mark.parametrize("command", ["import", "compare"])
def test_an_address_that_cannot_be_used_is_told_without_quoting_it(
    config_path, monkeypatch, capsys, command,
):
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://nora:planted@db.invalid:99999/nora")
    assert _run("settings", command, "--config", str(config_path)) == 1
    said = capsys.readouterr()
    assert "a port out of range" in said.err
    assert not [word for word in ("planted", "db.invalid") if word in said.out + said.err]
