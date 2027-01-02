"""How a declared setting is described, and how stored values and the file become one `Config`."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import get_args

import pytest
import tomlkit

from nora.config import ConfigError, load
from nora.config import settings as config_settings
from nora.config.settings import SETTINGS, Setting, build, in_two_places, read_file
from nora.config.settings_words import RULES, WORDS, Language


def _held_in_database(path: Path, *taken_out: str) -> None:
    """The file switched to the database, without the declared settings and these keys."""
    data = tomllib.loads(path.read_text("utf-8"))
    data["settings"] = {"source": "database"}
    for name in (*SETTINGS, *taken_out):
        *tables, key = name.split(".")
        table = data
        for part in tables:
            table = table.get(part, {})
        table.pop(key, None)
    path.write_text(tomlkit.dumps(data), "utf-8")


@pytest.fixture
def rows(monkeypatch):
    """What the database is taken to hold; the reading itself has a test against PostgreSQL."""
    held: dict[str, object] = {
        "llm.model": "stored/model", "media.describe.image.model": "stored/eyes"}
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://generated@db/generated")
    monkeypatch.setattr("nora.infra.sql.settings.read_settings", lambda url: held)
    return held


def test_every_declaration_takes_its_type_and_default_from_the_config_model(monkeypatch):
    monkeypatch.delenv("TZ", raising=False)
    assert {name: (one.kind, one.default) for name, one in SETTINGS.items()} == {
        "llm.provider": ("text", ""), "llm.model": ("text", None),
        "llm.reasoning_effort": ("text", "low"),
        **{f"model_routes.{purpose}.{part}": ("text", "") for part in ("provider", "model")
           for purpose in ("lesson_check", "judge", "dreamer", "vision")},
        "cognition.timezone": ("text", "Asia/Hong_Kong"),
        "cognition.quiet_seconds": ("number", 1800.0),
        "heartbeat.enabled": ("flag", False), "search.enabled": ("flag", False),
        "search.provider": ("text", "tavily"), "social.enabled": ("flag", False),
        "presence.enabled": ("flag", False), "media.describe.image.model": ("text", ""),
        "image_gen.enabled": ("flag", False), "speech.stt.enabled": ("flag", False),
        "speech.tts.enabled": ("flag", False), "speech.tts.voice": ("text", ""),
    }
    assert SETTINGS["search.provider"].choices == ("tavily", "exa")
    assert "high" in SETTINGS["llm.reasoning_effort"].choices
    assert SETTINGS["cognition.quiet_seconds"].bounds == {"ge": 0, "le": 604_800}


def test_every_setting_has_a_short_name_of_its_own_that_an_address_holds_as_it_is():
    slugs = [setting.slug for setting in SETTINGS.values()]
    assert [slug for slug in slugs if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", slug)] == []
    assert len(set(slugs)) == len(slugs)
    # The address of a setting's page named it by its whole name before; that one leads on.
    assert set(slugs).isdisjoint(SETTINGS)


def test_every_setting_and_each_of_its_choices_has_its_words_in_every_language():
    """A choice that is a name, as a provider or a time zone is, is shown as it is."""
    assert set(WORDS) == set(SETTINGS)
    for one in SETTINGS.values():
        assert set(one.words) == set(get_args(Language)), one.name
        for said in one.words.values():
            assert said.name and said.about
            assert set(said.choices) in (set(), set(one.choices)), one.name
            assert bool(said.unit) is (one.kind == "number")
        assert len({bool(said.choices) for said in one.words.values()}) == 1


@pytest.mark.parametrize(("name", "value", "allowed"), [
    ("cognition.quiet_seconds", 0, True), ("cognition.quiet_seconds", -1, False),
    ("cognition.timezone", "Asia/Tokyo", True), ("cognition.timezone", "Nowhere/Else", False),
    ("cognition.quiet_seconds", 604_800, True), ("cognition.quiet_seconds", 604_801, False),
    ("speech.tts.voice", "x" * 200, True), ("speech.tts.voice", "x" * 201, False),
    ("media.describe.image.model", " eyes", False), ("media.describe.image.model", "", False),
    ("search.enabled", True, True),
    ("search.enabled", 1, False), ("llm.model", " ", False),
])
def test_a_value_is_held_to_its_kind_its_choices_and_its_bounds(name, value, allowed):
    assert SETTINGS[name].allows(value) is allowed


def test_no_setting_is_an_address_a_credential_or_a_guard_on_trust():
    kept_out = ("_env", "url", "endpoint", "header", "headers", "arn", "socket", "path", "dir")
    assert not [name for name in SETTINGS if name.split(".")[-1].endswith(kept_out)]
    assert not {name.split(".")[0] for name in SETTINGS} & {
        "providers", "identity", "api", "doctrine", "content_checks", "computer", "store"}


def test_with_the_file_as_source_the_database_is_never_asked(example_config_path, monkeypatch):
    def asked(url: str):
        raise AssertionError("the database was asked")

    monkeypatch.setattr("nora.infra.sql.settings.read_settings", asked)
    with_key = load(example_config_path, require_secrets=False)
    text = example_config_path.read_text("utf-8")
    example_config_path.write_text(text.replace('[settings]\nsource = "file"\n', "", 1), "utf-8")
    assert load(example_config_path, require_secrets=False) == with_key
    _held_in_database(example_config_path)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://generated@db/generated")
    with pytest.raises(AssertionError, match="was asked"):
        load(example_config_path, require_secrets=False)


def test_another_word_for_the_source_stops_the_start(example_config_path):
    text = example_config_path.read_text("utf-8")
    example_config_path.write_text(text.replace('source = "file"', 'source = "databse"'), "utf-8")
    with pytest.raises(ConfigError, match=r"settings\.source"):
        load(example_config_path, require_secrets=False)


def test_stored_values_take_the_place_of_the_defaults(example_config_path, rows):
    _held_in_database(example_config_path)
    rows["cognition.quiet_seconds"] = 900
    cfg = load(example_config_path, require_secrets=False)
    assert (cfg.llm.model, cfg.cognition.quiet_seconds) == ("stored/model", 900.0)
    assert cfg.llm.reasoning_effort == "low"


def test_location_summaries_are_in_the_stored_zone_and_else_in_the_processs(
    example_config_path, rows, monkeypatch,
):
    _held_in_database(example_config_path)
    monkeypatch.setenv("TZ", "Europe/Berlin")
    for stored in (None, "Asia/Tokyo", "Nowhere/Else"):  # the last is refused, and named in the log
        rows |= {} if stored is None else {"cognition.timezone": stored}
        cfg = load(example_config_path, require_secrets=False)
        lives = "Asia/Tokyo" if stored == "Asia/Tokyo" else "Europe/Berlin"
        assert (cfg.cognition.timezone, cfg.analytics.tz_name) == (lives, lives)
    assert SETTINGS["cognition.timezone"].default == "Europe/Berlin"
    unread = load(example_config_path, require_secrets=False, reads_settings=False)
    assert unread.analytics.tz_name == "", "who did not read her zone names none"


def test_a_setting_that_stands_in_both_places_stops_the_start_by_its_name(
    example_config_path, rows,
):
    data = tomllib.loads(example_config_path.read_text("utf-8"))
    data["settings"] = {"source": "database"}
    rows |= {name: value for name, setting in SETTINGS.items()
             if (value := setting.in_file(data)) is not None}
    example_config_path.write_text(tomlkit.dumps(data), "utf-8")
    assert load(example_config_path, require_secrets=False).llm.model == rows["llm.model"]
    rows["llm.model"] = "stored/other"
    del rows["search.enabled"]
    data["search"]["enabled"] = True
    example_config_path.write_text(tomlkit.dumps(data), "utf-8")
    with pytest.raises(ConfigError) as stopped:
        load(example_config_path, require_secrets=False)
    said = str(stopped.value)
    assert "llm.model, search.enabled" in said
    assert "stored/other" not in said and str(data["llm"]["model"]) not in said


@pytest.mark.parametrize(("name", "stored"), [
    ("cognition.quiet_seconds", -1), ("cognition.quiet_seconds", "900"),
    ("cognition.timezone", "Nowhere/Generated"), ("search.provider", "generated"),
    ("search.enabled", 1), ("llm.reasoning_effort", "very"),
])
def test_a_stored_value_the_release_does_not_allow_is_reported_and_the_default_holds(
    example_config_path, rows, caplog, name, stored,
):
    _held_in_database(example_config_path)
    rows[name] = stored
    whole = load(example_config_path, require_secrets=False)
    for part in SETTINGS[name].path:
        whole = getattr(whole, part)
    assert whole == SETTINGS[name].default
    assert name in caplog.text


def test_what_a_setting_guards_stays_shut_while_its_stored_value_is_not_allowed(
    example_config_path, monkeypatch,
):
    # Its default is open, so that shut and default can be told apart.
    guard = Setting(
        "engagement.reactions.enabled", "generated", "generated", "generated", shut=False)
    monkeypatch.setattr(config_settings, "SETTINGS", {guard.name: guard})
    data, base = read_file(example_config_path), example_config_path.parent
    assert guard.default is True
    assert build(data, base, {}).config.engagement.reactions.enabled is True
    built = build(data, base, {guard.name: "yes"})
    assert built.refused == {guard.name}
    assert built.config.engagement.reactions.enabled is False


def test_a_stored_name_the_release_does_not_know_is_reported_and_not_used(
    example_config_path, rows, caplog,
):
    _held_in_database(example_config_path)
    rows["llm.base_url"] = "https://generated.invalid"
    cfg = load(example_config_path, require_secrets=False)
    assert "generated.invalid" not in cfg.llm.base_url
    assert "llm.base_url" in caplog.text and "generated.invalid" not in caplog.text


def test_a_model_named_alone_does_not_switch_picture_reading_off(example_config_path):
    data = read_file(example_config_path)
    del data["media"]["describe"]
    built = build(data, example_config_path.parent, {
        "llm.model": "stored/model", "media.describe.image.model": "stored/eyes"})
    image = built.config.media.describe.image
    assert (image.model, image.enabled) == ("stored/eyes", True)


def test_a_required_setting_that_is_nowhere_stops_the_start(
    example_config_path, rows, monkeypatch,
):
    """Only one who never had a model may start without."""
    monkeypatch.setattr("nora.infra.sql.settings.had_model", lambda url: True)
    _held_in_database(example_config_path)
    del rows["llm.model"]
    with pytest.raises(ConfigError, match=r"llm\.model"):
        load(example_config_path, require_secrets=False)


def test_a_database_that_cannot_be_read_stops_the_start_and_quotes_no_address(
    example_config_path, monkeypatch,
):
    from sqlalchemy.exc import OperationalError

    def broken(url: str):
        raise OperationalError(f"connect {url}", None, Exception(url))

    _held_in_database(example_config_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ConfigError, match=r"\[store\] database_url_env names is not set"):
        load(example_config_path, require_secrets=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://generated:hidden@db/generated")
    monkeypatch.setattr("nora.infra.sql.settings.read_settings", broken)
    with pytest.raises(ConfigError) as stopped:
        load(example_config_path, require_secrets=False)
    assert "cannot be read" in str(stopped.value) and "hidden" not in str(stopped.value)


def test_an_address_written_where_a_variables_name_belongs_is_not_printed(
    example_config_path, rows,
):
    _held_in_database(example_config_path)
    data = tomllib.loads(example_config_path.read_text("utf-8"))
    data.setdefault("store", {})["database_url_env"] = "postgresql://generated:hidden@db/generated"
    example_config_path.write_text(tomlkit.dumps(data), "utf-8")
    with pytest.raises(ConfigError, match="database_url_env") as stopped:
        load(example_config_path, require_secrets=False)
    assert "hidden" not in str(stopped.value)


def test_a_key_at_its_default_in_the_file_is_no_second_place(example_config_path):
    data = read_file(example_config_path)
    data["search"]["enabled"] = False
    assert "search.enabled" not in in_two_places(data, {})
    data["search"]["enabled"] = True
    assert "search.enabled" in in_two_places(data, {})


def test_each_rule_told_in_our_words_is_one_that_the_code_still_has():
    """By the words the rule itself uses: one that was reworded would be told to nobody."""
    root = Path(config_settings.__file__).parents[1]
    source = "".join(path.read_text("utf-8") for path in (
        *(p for p in sorted((root / "config").glob("*.py")) if p.name != "settings_words.py"),
        root / "agent/bedrock_models.py", root / "app/composition_lesson_check.py",
    ))
    for _, told in RULES:
        assert set(told) == set(get_args(Language)) and all(told.values())
        assert len(set(told.values())) == len(told)  # each in its own language
    source += "llm.model\n  Field required"  # pydantic's own
    assert not [mark for mark, _ in RULES if mark not in source]


def test_every_number_has_a_most_that_a_person_could_mean():
    assert not [name for name, one in SETTINGS.items() if one.kind == "number"
                and not {"ge", "le"} <= one.bounds.keys()]


def test_each_setting_names_the_other_processes_whose_work_goes_by_it():
    """By where the collectors' own code reads one. What the public door serves by one is named by
    hand: it reads most of them only to show what she has."""
    root = Path(config_settings.__file__).parents[1]
    for area, reader in (("presence", "position_collector"), ("analytics", None)):
        code = "".join(path.read_text("utf-8") for path in (root / area).glob("*.py"))
        found = {name for name in SETTINGS
                 if re.search(rf"\b{re.escape('.'.join(name.split('.')[-2:]))}\b(?! is| =)", code)}
        assert found == {name for name, one in SETTINGS.items() if reader in one.readers}, area
    assert {name for name, one in SETTINGS.items() if "public_door" in one.readers} == {
        "cognition.timezone", "presence.enabled"}


def test_the_picture_model_that_works_while_none_is_named_is_told(example_config_path):
    cfg = load(example_config_path, require_secrets=False)
    one = SETTINGS["media.describe.image.model"]
    named = cfg.model_copy(update={"media": cfg.media.model_copy(update={
        "vision_model": "generated/older"})})
    bare = named.model_copy(update={"media": named.media.model_copy(update={
        "describe": named.media.describe.model_copy(update={"image": None})})})
    assert (one.of(bare), one.unset(bare)) == ("generated/older", "generated/older")
    # Empty is not named: an import of such a file leaves it unset.
    assert one.in_file({"media": {"describe": {"image": {"model": ""}}}}) is None
