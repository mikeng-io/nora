"""A Nora whom nobody has given a model yet: she starts, what she thinks with is set one part after
the other, and nothing of it is open to one who has a model or had one."""

from __future__ import annotations

import tomllib
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import openai
import pytest
import sqlalchemy as sa
import tomlkit

from nora.agent.factory import connect
from nora.agent.no_model import ADDRESS
from nora.app.live_settings import LiveSettings, SettingsLoop
from nora.app.settings import Change, SettingRefusedError, change_settings
from nora.app.settings_api import DoorSettings
from nora.config import ConfigError, load
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema_managed import SETTING
from nora.infra.sql.setting_reads import SqlSettingReads
from nora.infra.sql.setting_requests import SqlSettingRequests
from nora.infra.sql.settings import stored_settings

MODEL, PROVIDER = "llm.model", "llm.provider"


@pytest.fixture
async def engine(clean_pg_url: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Any]:
    monkeypatch.setenv("DATABASE_URL", clean_pg_url)
    made = create_sql_engine(clean_pg_url)
    yield made
    await made.dispose()


@pytest.fixture
def path(example_config_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The file of a new installation: two providers, no address of its own and no key yet."""
    monkeypatch.delenv("OMNIROUTE_API_KEY", raising=False)
    monkeypatch.delenv("GENERATED_KEY", raising=False)
    data = tomllib.loads(example_config_path.read_text("utf-8"))
    data["settings"] = {"source": "database"}
    for name in ("base_url", "provider", "model"):
        data["llm"].pop(name, None)
    data["providers"] = {
        name: {"base_url": f"http://{name}.invalid/v1", "api_key_env": "GENERATED_KEY"}
        for name in ("one", "other")}
    _take_out_the_settings(data)
    example_config_path.write_text(tomlkit.dumps(data), "utf-8")
    return example_config_path


def _take_out_the_settings(data: dict[str, Any]) -> None:
    from nora.config.settings import SETTINGS

    for setting in SETTINGS.values():
        table: Any = data
        for part in setting.path[:-1]:
            table = table.get(part) if isinstance(table, dict) else None
        if isinstance(table, dict):
            table.pop(setting.path[-1], None)


_asked = iter(range(10_000))


async def _set(engine: Any, path: Path, name: str, value: Any, seen: Any = None) -> None:
    await change_settings(engine, path, [Change(name, value, seen)],
                          operation_id=f"asked-{next(_asked)}", actor="first")


async def _started(engine: Any, settings: str | None) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "INSERT INTO deploy_revision (started_at, manifest_status, settings) "
            "VALUES (now(), 'absent', CAST(:held AS jsonb))"), {"held": settings})


async def test_a_new_nora_starts_without_a_model_or_its_key_and_says_so(engine, path, caplog):
    cfg = load(path, starting=True)
    assert (cfg.llm.model, cfg.llm.provider) == ("", "")
    assert "no model is set" in caplog.text
    # Every job that has no provider of its own reaches nobody, one that names a model too.
    assert cfg.endpoint("tag")[0] == cfg.endpoint("dreamer", "dreams")[0] == ADDRESS


@pytest.mark.parametrize("first, second", [(PROVIDER, MODEL), (MODEL, PROVIDER)])
async def test_provider_and_model_are_set_one_after_the_other(
    engine, path, monkeypatch, first, second,
):
    values = {PROVIDER: "other", MODEL: "talker"}
    await _set(engine, path, first, values[first])
    half = load(path, starting=True)
    assert (half.llm.model, half.endpoint("tag")[0]) == ("", ADDRESS)
    # The second makes it whole, so it is held to all that a start demands.
    with pytest.raises(SettingRefusedError) as refused:
        await _set(engine, path, second, values[second])
    assert refused.value.why == "credential"
    monkeypatch.setenv("GENERATED_KEY", "generated")
    await _set(engine, path, second, values[second])
    whole = load(path, starting=True)
    assert whole.endpoint("tag") == ("http://other.invalid/v1", "generated", "talker")


async def test_a_provider_that_is_not_one_is_refused_at_once(engine, path):
    with pytest.raises(SettingRefusedError) as refused:
        await _set(engine, path, PROVIDER, "stranger")
    assert refused.value.why == "clash"
    async with engine.connect() as conn:
        assert await stored_settings(conn) == {}


async def test_who_has_a_model_cannot_be_left_without_one(engine, path, monkeypatch):
    monkeypatch.setenv("GENERATED_KEY", "generated")
    await _set(engine, path, PROVIDER, "one")
    await _set(engine, path, PROVIDER, None, seen="one")  # nobody thinks with it yet
    await _set(engine, path, PROVIDER, "one")
    await _set(engine, path, MODEL, "talker")
    for name, seen in ((PROVIDER, "one"), (MODEL, "talker")):
        with pytest.raises(SettingRefusedError) as refused:
            await _set(engine, path, name, None, seen=seen)
        assert refused.value.why == "clash", name


@pytest.mark.parametrize("held", ['{"llm.model": "talker"}', None])
async def test_one_that_ran_with_a_model_does_not_start_without(engine, path, held):
    """Her settings are gone, or were never brought in: she says so and does not fall silent."""
    await _started(engine, '{"llm.model": ""}')
    assert load(path, starting=True).llm.model == ""
    await _started(engine, held)
    with pytest.raises(ConfigError, match="model"):
        load(path, starting=True)


async def test_where_the_file_holds_the_settings_a_model_is_demanded_as_before(path):
    data = tomllib.loads(path.read_text("utf-8"))
    data["settings"] = {"source": "file"}
    path.write_text(tomlkit.dumps(data), "utf-8")
    with pytest.raises(ConfigError, match="model"):
        load(path, starting=True)


async def test_with_nothing_of_models_in_the_file_both_models_are_set_one_part_at_a_time(
    engine, path, monkeypatch,
):
    data = tomllib.loads(path.read_text("utf-8"))
    del data["providers"]
    data["media"]["describe"] = {"image": {"enabled": True}}
    path.write_text(tomlkit.dumps(data), "utf-8")
    monkeypatch.setenv("OPENAI_API_KEY", "generated")
    monkeypatch.setenv("OPENROUTER_API_KEY", "generated-too")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    second = "model_routes.lesson_check"
    for name, value in ((PROVIDER, "openai"), ("media.describe.image.model", "eyes"),
                        (MODEL, "talker"), (f"{second}.provider", "openrouter"),
                        (f"{second}.model", "checker")):
        await _set(engine, path, name, value)
    cfg = load(path, starting=True)
    assert cfg.endpoint("tag") == ("https://api.openai.com/v1", "generated", "talker")
    assert cfg.endpoint("lesson_check", cfg.judge.model) == (
        "https://openrouter.ai/api/v1", "generated-too", "checker")
    # The one she reflects with may not check it, and that is said in words of ours.
    with pytest.raises(SettingRefusedError) as refused:
        await _set(engine, path, f"{second}.model", cfg.model_name("dreamer", cfg.dreamer_model()),
                   seen="checker")
    assert refused.value.why == "clash" and refused.value.rule is not None
    assert refused.value.rule["en"] == "A model may not check what it wrote itself."


async def _nobody(_caller: Any, _read: Any) -> Any:
    raise AssertionError("nobody asks at the door here")


async def test_the_running_nora_starts_again_once_her_first_model_is_whole_and_for_no_other(
    engine, path, monkeypatch,
):
    monkeypatch.setenv("GENERATED_KEY", "generated")

    def running() -> tuple[LiveSettings, SettingsLoop]:
        live = LiveSettings(load(path, starting=True), path)
        return live, SettingsLoop(engine, path, live, by_management=None)

    live, loop = running()
    for name, value, again in ((PROVIDER, "one", False), (MODEL, "talker", True)):
        await _set(engine, path, name, value)
        await loop.once()
        assert live.start_again.is_set() is again, name
    live, loop = running()
    await _set(engine, path, MODEL, "another", seen="talker")
    await loop.once()
    assert not live.start_again.is_set(), "one who thinks waits for the next start"


async def test_it_is_told_that_the_first_model_counts_at_once(engine, path, monkeypatch):
    monkeypatch.setenv("GENERATED_KEY", "generated")

    async def told() -> dict[str, Any]:
        door = DoorSettings(load(path, require_secrets=False), SqlSettingReads(engine),
                            SqlSettingRequests(engine), _names, clock=lambda: datetime.now(UTC))
        page = await door.settings()
        return {one.id: (one.applies, one.value, one.runs) for one in page.items
                if one.id in (PROVIDER, MODEL)}

    await _started(engine, '{"llm.model": "", "llm.provider": ""}')
    await _set(engine, path, PROVIDER, "one")
    assert await told() == {PROVIDER: ("at_once", "one", None), MODEL: ("at_once", None, None)}
    await _set(engine, path, MODEL, "talker")
    await _started(engine, '{"llm.model": "talker", "llm.provider": "one"}')
    await _set(engine, path, MODEL, "another", seen="talker")
    assert (await told())[MODEL] == ("next_start", "another", "talker")


async def _names(_ids: Any) -> dict[str, str]:
    return {}


async def test_a_call_without_a_model_fails_as_one_to_a_provider_that_is_away():
    client: Any = connect(address=ADDRESS, api_key="none", timeout_seconds=5)
    with pytest.raises(openai.APIConnectionError) as failed:
        await client.chat.completions.create(
            model="", messages=[{"role": "user", "content": "generated"}])
    assert str(failed.value.__cause__) == "no model is set", "it went out to look for somebody"


async def test_a_model_alone_is_enough_where_the_file_gives_the_address(engine, path, monkeypatch):
    data = tomllib.loads(path.read_text("utf-8"))
    data["llm"]["base_url"] = "http://own.invalid/v1"
    path.write_text(tomlkit.dumps(data), "utf-8")
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated")
    await _set(engine, path, MODEL, "talker")
    assert load(path, starting=True).endpoint("tag") == (
        "http://own.invalid/v1", "generated", "talker")
    async with engine.connect() as conn:
        assert list(await conn.scalars(sa.select(SETTING.c.name))) == [MODEL]
