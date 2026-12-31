"""The model providers a release knows by itself, and the jobs that are sent to one by a setting."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import pytest
import tomlkit

from nora.app.known_services import known_services, tried_model
from nora.app.setup_api import _models, as_started
from nora.config import Config, ConfigError, load
from nora.config.provider_catalog import CATALOG
from nora.config.settings import SETTINGS, build, in_two_places, read_file

MAIN = {"llm.provider": "openai", "llm.model": "talker"}
CHECK, JUDGE, DREAMS = (f"model_routes.{name}" for name in ("lesson_check", "judge", "dreamer"))


@pytest.fixture
def new(example_config_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The file of a new installation: nothing about where a model is, and no key."""
    for preset in CATALOG.values():
        monkeypatch.delenv(preset.api_key_env, raising=False)
    data = tomllib.loads(example_config_path.read_text("utf-8"))
    data["settings"] = {"source": "database"}
    data["llm"].pop("base_url")
    data["media"]["describe"] = {"image": {"enabled": True, "model": "eyes"}}
    data["judge"]["model"], data["dreamer"]["model"] = "judging", ""
    for setting in SETTINGS.values():
        table: Any = data
        for part in setting.path[:-1]:
            table = table.get(part, {})
        table.pop(setting.path[-1], None)
    assert "providers" not in data and "model_routes" not in data
    example_config_path.write_text(tomlkit.dumps(data), "utf-8")
    return example_config_path


def _built(path: Path, stored: dict[str, Any]) -> Config:
    return build(read_file(path), path.parent, {"media.describe.image.model": "eyes", **stored},
                 may_lack_model=True).config


@pytest.mark.parametrize("name", CATALOG)
def test_a_provider_of_the_release_is_used_without_a_table_and_only_its_key_is_asked_for(
    new, monkeypatch, name,
):
    held = {"llm.provider": name, "llm.model": "talker", "media.describe.image.model": "eyes"}
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://generated@db/generated")
    monkeypatch.setattr("nora.infra.sql.settings.read_settings", lambda url: held)
    with pytest.raises(ConfigError, match=CATALOG[name].api_key_env):
        load(new)
    monkeypatch.setenv(CATALOG[name].api_key_env, "generated")
    cfg = load(new)
    assert cfg.endpoint("tag") == (CATALOG[name].base_url, "generated", "talker")
    assert dict(cfg.providers) == {name: CATALOG[name]}


def test_every_provider_of_the_release_can_be_given_a_key_before_a_job_is_sent_there(new):
    cfg = _built(new, {})
    models = [one for one in known_services(cfg) if one.use == "models"]
    assert [one.id for one in models] == [f"models.{name}" for name in CATALOG]
    assert not any(one.enabled for one in models)
    assert {one.id: tried_model(cfg, one.id) for one in models} == {
        f"models.{name}": (preset.base_url, None) for name, preset in CATALOG.items()}


def test_a_file_that_names_its_own_providers_reads_as_it_did(example_config_path):
    data = read_file(example_config_path)
    assert build(data, example_config_path.parent).config.providers == {}
    # One of the same name that says where it is takes nothing over, not even what it leaves open.
    data["providers"] = {"openai": {"base_url": "http://proxy.invalid/v1", "api_key_env": "OWN"}}
    own = build(data, example_config_path.parent).config.known_providers["openai"]
    assert (own.base_url, own.api_key_env, own.accepts) == ("http://proxy.invalid/v1", "OWN", None)


def test_the_file_may_say_what_else_is_sent_to_a_provider_of_the_release(example_config_path):
    data = read_file(example_config_path)
    data["providers"] = {"openrouter": {"headers": {"X-Title": "generated"}, "accepts": ["image"]}}
    cfg = build(data, example_config_path.parent).config
    one = cfg.providers["openrouter"]
    assert (one.base_url, one.headers, one.accepts) == (
        CATALOG["openrouter"].base_url, {"X-Title": "generated"}, ("image",))


def test_a_job_stays_where_it_is_until_its_other_provider_has_a_model(new):
    half = _built(new, {**MAIN, f"{CHECK}.provider": "gemini"})
    assert half.endpoint("lesson_check", half.judge.model)[::2] == (
        CATALOG["openai"].base_url, "judging")
    assert "gemini" not in half.providers
    whole = _built(new, {**MAIN, f"{CHECK}.provider": "gemini", f"{CHECK}.model": "second"})
    assert whole.endpoint("lesson_check", whole.judge.model)[::2] == (
        CATALOG["gemini"].base_url, "second")
    # At the main model's provider there is nothing to wait for.
    assert _built(new, {**MAIN, f"{DREAMS}.provider": "openai"}).model_routes["dreamer"].provider


def test_a_provider_that_nobody_knows_is_refused_though_its_model_is_missing(new):
    with pytest.raises(ConfigError, match="unknown model route provider"):
        _built(new, {**MAIN, f"{DREAMS}.provider": "nowhere"})


def test_the_judge_checks_what_she_learns_where_no_second_model_is_named(new):
    judged = {**MAIN, f"{JUDGE}.provider": "anthropic", f"{JUDGE}.model": "judge"}
    for more, provider, model in (
        ({}, "anthropic", "judge"),
        ({f"{CHECK}.model": "second"}, "anthropic", "second"),
        ({f"{CHECK}.provider": "gemini"}, "anthropic", "judge"),
        ({f"{CHECK}.provider": "openai", f"{CHECK}.model": "second"}, "openai", "second"),
    ):
        cfg = _built(new, {**judged, **more})
        assert cfg.endpoint("lesson_check", cfg.judge.model)[::2] == (
            CATALOG[provider].base_url, model), more


def test_what_does_a_job_while_its_model_is_not_set_is_told(new):
    second = SETTINGS[f"{CHECK}.model"]
    assert second.unset(_built(new, MAIN)) == "judging"
    assert second.unset(_built(new, {**MAIN, f"{JUDGE}.model": "judge"})) == "judge"


def test_a_job_set_beside_one_that_the_file_routes_leaves_that_one_alone(new):
    data = read_file(new)
    data["model_routes"] = {"standing": {"provider": "openai", "model": "stands"}}
    cfg = build(data, new.parent, {
        **MAIN, "media.describe.image.model": "eyes", f"{DREAMS}.model": "dreams"}).config
    assert {name: route.model for name, route in cfg.model_routes.items()} == {
        "standing": "stands", "dreamer": "dreams"}


def test_a_route_in_the_file_is_a_second_place_only_where_it_says_something_else(new):
    data = read_file(new)
    data["model_routes"] = {"dreamer": {"provider": "openai", "model": "dreams"}}
    held = {f"{DREAMS}.provider": "openai", f"{DREAMS}.model": "dreams"}
    assert in_two_places(data, held) == ()
    assert in_two_places(data, {**held, f"{DREAMS}.model": "other"}) == (f"{DREAMS}.model",)
    assert in_two_places(data, {}) == ()


FILED = {"dreamer": {"provider": "house", "model": "dreams"},
         "lesson_check": {"provider": "house", "model": "second"},
         "vision": {"provider": "house", "model": "media"}}


@pytest.fixture
def updated(new, monkeypatch) -> tuple[Path, dict[str, Any]]:
    """A host whose settings are in the database, and whose file routes jobs as it could before
    that was a setting: its path, and what is stored."""
    data = read_file(new)
    data["providers"] = {"house": {"base_url": "http://house.invalid/v1", "api_key_env": "HOUSE"}}
    data["model_routes"] = FILED
    new.write_text(tomlkit.dumps(data), "utf-8")
    held = {"llm.provider": "house", "llm.model": "talker", "media.describe.image.model": "eyes"}
    monkeypatch.setenv("HOUSE", "generated")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://generated@db/generated")
    monkeypatch.setattr("nora.infra.sql.settings.read_settings", lambda url: held)
    return new, held


def test_a_host_that_routes_jobs_in_its_file_starts_after_the_update_and_is_told(updated, caplog):
    path, _ = updated
    cfg = load(path, starting=True)
    assert {name: route.model_dump() for name, route in cfg.model_routes.items()} == FILED
    [told] = [one.getMessage() for one in caplog.records if "settings import" in one.getMessage()]
    assert all(f"model_routes.{name}.{part}" in told for name in FILED for part in FILED[name])
    assert "house" not in told and "dreams" not in told


@pytest.mark.parametrize("name", [f"{name}.{part}" for name in FILED for part in FILED[name]])
def test_once_a_route_is_stored_another_one_in_the_file_stops_the_start(updated, caplog, name):
    path, held = updated
    job, part = name.split(".")
    held[f"model_routes.{name}"] = FILED[job][part]
    assert load(path).model_routes[job].model_dump() == FILED[job]
    assert f"model_routes.{name}" not in caplog.text
    held[f"model_routes.{name}"] = "openai" if part == "provider" else "other"
    with pytest.raises(ConfigError, match=f"model_routes.{name}: take each out of the file"):
        load(path)


def test_a_route_in_the_file_that_was_refused_before_still_is(updated):
    path, held = updated
    data = read_file(path)
    data["model_routes"] = {"dreamer": {"provider": "house"}}
    path.write_text(tomlkit.dumps(data), "utf-8")
    assert load(path, require_secrets=False).model_routes["dreamer"].provider == "house"
    held["llm.provider"] = "openai"
    with pytest.raises(ConfigError, match="a changed provider requires an explicit model"):
        load(path, require_secrets=False)


@pytest.mark.parametrize("table", [
    {"llm": {"base_url": "https://proxy.example/v1", "api_key_env": "OPENAI_API_KEY"}},
    {"providers": {"proxy": {
        "base_url": "https://proxy.example/v1", "api_key_env": "OPENAI_API_KEY"}}},
    {"image_gen": {"openai": {
        "base_url": "https://proxy.example/v1", "api_key_env": "OPENAI_API_KEY"}}},
], ids=["main", "provider", "pictures"])
def test_a_key_the_host_sends_elsewhere_cannot_be_steered_to_the_provider_of_its_name(new, table):
    data = read_file(new)
    for name, more in table.items():
        data[name] = {**data.get(name, {}), **more}
    rows = {**MAIN, "media.describe.image.model": "eyes"}

    def built(**stored: str) -> Config:
        return build(data, new.parent, {**rows, **stored}, may_lack_model=True).config

    with pytest.raises(ConfigError, match="unknown default model provider"):
        built()
    for part in ({}, {f"{DREAMS}.model": "dreams"}):  # with its model and before it
        with pytest.raises(ConfigError, match="unknown model route provider"):
            built(**{"llm.provider": "gemini", f"{DREAMS}.provider": "openai", **part})
    cfg = built(**{"llm.provider": "gemini"})
    assert "openai" not in cfg.known_providers and "openrouter" in cfg.known_providers
    assert "models.openai" not in {one.id for one in known_services(cfg)}


def test_a_key_that_the_file_sends_to_the_same_address_stays_with_its_provider(new):
    data = read_file(new)
    data["image_gen"] = {"openai": {
        "base_url": "https://api.openai.com/v1/", "api_key_env": "OPENAI_API_KEY"}}
    cfg = build(data, new.parent, {**MAIN, "media.describe.image.model": "eyes"}).config
    assert cfg.llm.provider == "openai" and "openai" in cfg.providers


def test_the_lesson_check_is_held_apart_from_the_reflection_by_what_each_really_runs(new):
    data = read_file(new)
    data["lessons"]["enabled"], data["judge"]["model"] = True, "talker"
    rows = {**MAIN, "media.describe.image.model": "eyes"}
    for more, holds in (({}, False), ({f"{CHECK}.model": "second"}, True),
                        ({f"{DREAMS}.model": "dreams"}, True),
                        ({f"{CHECK}.model": "one", f"{DREAMS}.model": "one"}, False),
                        ({f"{CHECK}.provider": "openrouter", f"{CHECK}.model": "openai/talker"},
                         False)):
        try:
            build(data, new.parent, {**rows, **more})
        except ConfigError as exc:
            assert "other than the one writing lessons" in str(exc)
            assert not holds, more
        else:
            assert holds, more


def test_the_models_told_are_those_of_her_last_start(new):
    """The door read the settings before anybody chose one."""
    before = _built(new, {})
    after = _built(new, {**MAIN, f"{DREAMS}.provider": "gemini", f"{DREAMS}.model": "dreams",
                         f"{CHECK}.model": "second", "model_routes.vision.model": "media"})
    started = {name: one.of(after) for name, one in SETTINGS.items()}
    told = as_started(before, started)
    assert set(told.providers) == {"openai", "gemini"}
    for purpose, own in (("dreamer", ""), ("lesson_check", "judging"), ("tag", "")):
        assert told.endpoint(purpose, own)[::2] == after.endpoint(purpose, own)[::2], purpose
    jobs = {one.job: one.name for one in _models(before, started)}
    assert (jobs["talking"], jobs["remembering"], jobs["looking"]) == ("talker", "dreams", "media")
