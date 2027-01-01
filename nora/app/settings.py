"""The one way a setting is changed, and the import and comparison of a config.toml.

Who may change one is asked before this: it checks the change and not the asker."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncEngine

from nora.agent.bedrock_models import ModelChoiceError
from nora.app.model_start import check_models, check_sign_in
from nora.app.startup import StartupError
from nora.config import Config, ConfigError
from nora.config.models import ModelRoute, same_model_ignoring_maker_prefix
from nora.config.settings import (
    SETTINGS,
    build,
    held_in_database,
    in_two_places,
    lacks_model,
    read_file,
    same,
    still_in_file,
    two_places,
    with_credentials,
)
from nora.config.settings_words import RULES, Language
from nora.domain.managed import OperationJournalState, OperationRecord
from nora.infra.sql.managed_operations import record_once
from nora.infra.sql.settings import Stored, Value, lock_settings, put_setting, stored_settings

Why = Literal["undeclared", "not_allowed", "changed_since", "clash", "in_file", "credential"]
_WORDS: MappingProxyType[Why, str] = MappingProxyType({
    "undeclared": "no such setting",
    "not_allowed": "not a value this setting takes",
    "changed_since": "changed since it was read",
    "clash": "the configuration does not hold with it",
    "in_file": "config.toml still gives it another value",
    "credential": "a start with it would lack a credential that it demands",
})


class SettingRefusedError(ValueError):
    """Nothing was stored. `why` says what is wrong with the settings `names`, `current` what is
    set now of those that moved. `detail` is the broken rule's own words, which may quote the file;
    `rule` is ours, by language, or None."""

    def __init__(
        self, why: Why, names: Sequence[str], detail: str = "", *,
        rule: Mapping[Language, str] | None = None,
        current: Stored = MappingProxyType({}),
    ) -> None:
        super().__init__(f"{', '.join(names)}: {_WORDS[why]}")
        self.why, self.names, self.detail = why, tuple(names), detail
        self.rule, self.current = rule, current


@dataclass(frozen=True)
class Change:
    """One setting to its new value; None sets it back. `seen` is the value the asker saw, None
    where it was not set."""

    name: str
    value: Value | None
    seen: Value | None


async def change_settings(
    engine: AsyncEngine, config_path: Path, changes: Sequence[Change], *, operation_id: str,
    actor: str | None, kind: str = "change_settings",
) -> None:
    """Store every change as one operation, or refuse all of them with `SettingRefusedError`. The
    same operation asked for again changes nothing more; its id with other changes raises
    `OperationConflictError`."""
    asked = {change.name: change for change in changes}
    if not asked or len(asked) != len(changes):
        raise ValueError("an operation changes at least one setting, and each once")
    # One that an earlier release declared may still be stored, and is only set back.
    unknown = [one for one in changes if one.name not in SETTINGS]
    if named := [one.name for one in unknown if one.value is not None or one.seen is None]:
        raise SettingRefusedError("undeclared", named)
    if wrong := [one.name for one in changes
                 if one.value is not None and not SETTINGS[one.name].takes(one.value)]:
        raise SettingRefusedError("not_allowed", wrong)
    record = OperationRecord(
        operation_id, kind, OperationJournalState.COMPLETE, MappingProxyType({}), actor=actor,
        snapshot=MappingProxyType({"changes": {
            one.name: {"from": one.seen, "to": one.value} for one in changes}}))
    async with engine.begin() as conn:
        await lock_settings(conn)
        if not await record_once(conn, record):
            return
        stored = await stored_settings(conn)
        if stale := [one.name for one in changes if not same(stored.get(one.name), one.seen)]:
            raise SettingRefusedError("changed_since", stale, current={
                name: stored[name] for name in stale if name in stored})
        after = {**stored, **{one.name: one.value for one in changes if one.value is not None}}
        for one in changes:
            if one.value is None:
                after.pop(one.name, None)
        # What an import brings in is how the host runs already, and no choice made now.
        await asyncio.to_thread(_check, config_path, stored, after, asked,
                                chosen=kind != "import_settings")
        for one in changes:
            await put_setting(conn, one.name, one.value, operation_id=operation_id)


def _told(words: str) -> Mapping[Language, str] | None:
    return next((told for mark, told in RULES if mark in words), None)


def _learning(cfg: Config) -> tuple[tuple[str, str], tuple[str, str]]:
    """What checks what she learns and what she reflects with, each with its route's provider."""
    def done_by(job: str, own: str) -> tuple[str, str]:
        return cfg.model_name(job, own), cfg.model_routes.get(job, ModelRoute()).provider

    return done_by("lesson_check", cfg.judge.model), done_by("dreamer", cfg.dreamer_model())


def _chooses_one_model_for_both(
    data: Mapping[str, Any], base: Path, before: Stored, cfg: Config,
) -> bool:
    """Whether a change has the model she reflects with check what she learns, by any name of it."""
    # A host that runs so already is left to change everything else.
    checks, reflects = _learning(cfg)
    if not checks[0] or not same_model_ignoring_maker_prefix(checks[0], reflects[0]):
        return False
    try:
        was = build(data, base, before, may_lack_model=True).config
    except ConfigError:
        return True
    return _learning(was) != (checks, reflects)


def _check(
    config_path: Path, before: Stored, after: Stored, asked: dict[str, Change], *, chosen: bool,
) -> None:
    """Refuse what Nora's next start would refuse, as far as that is known without a provider."""
    data = read_file(config_path)
    if held_in_database(data):
        # One set back would go on as the file has it, though it was said to be gone.
        filed = still_in_file(data)
        names = tuple(dict.fromkeys((*in_two_places(data, after), *(
            one.name for one in asked.values() if one.value is None and one.name in filed))))
        if names:
            raise SettingRefusedError("in_file", names, two_places(names))
    try:
        built = build(data, config_path.parent, after, may_lack_model=lacks_model(data, before))
    except ConfigError as exc:
        raise SettingRefusedError(
            "clash", list(asked), str(exc), rule=_told(str(exc))) from None
    if wrong := sorted(built.refused & {name for name in asked if name in after}):
        raise SettingRefusedError("not_allowed", wrong)
    if chosen and _chooses_one_model_for_both(data, config_path.parent, before, built.config):
        why = "the lesson check requires an independent model from the wake, whoever provides it"
        raise SettingRefusedError("clash", list(asked), why, rule=_told(why))
    try:
        cfg = with_credentials(built.config, config_path.parent, starting=True)
    except ConfigError:  # its words name the variable
        raise SettingRefusedError("credential", list(asked)) from None
    if not cfg.llm.model:
        return
    try:
        check_models(cfg)
    except (ModelChoiceError, StartupError) as exc:
        raise SettingRefusedError(
            "clash", list(asked), str(exc), rule=_told(str(exc))) from None
    try:
        check_sign_in(cfg)
    except ModelChoiceError as exc:
        raise SettingRefusedError("credential", list(asked), str(exc)) from None


async def _stored(engine: AsyncEngine) -> Stored:
    async with engine.connect() as conn:
        return await stored_settings(conn)


async def import_settings(
    engine: AsyncEngine, config_path: Path, *, operation_id: str, actor: str | None,
) -> tuple[str, ...]:
    """Store what the file says of each declared setting, as one operation, and name those that
    changed. A setting the file does not name stays as it is, so a second import does nothing."""
    data, stored = await asyncio.to_thread(read_file, config_path), await _stored(engine)
    changes = [
        Change(name, value, stored.get(name)) for name, setting in SETTINGS.items()
        if (value := setting.in_file(data)) is not None and not same(value, stored.get(name))]
    if changes:
        await change_settings(engine, config_path, changes, operation_id=operation_id,
                              actor=actor, kind="import_settings")
    return tuple(change.name for change in changes)


@dataclass(frozen=True)
class Difference:
    """A setting the file and the database hold differently; None is not set."""

    name: str
    in_file: Any
    in_database: Value | None


async def compare_settings(
    engine: AsyncEngine, config_path: Path,
) -> tuple[tuple[Difference, ...], tuple[str, ...]]:
    """The settings whose value differs, the default counting where one is not set, and the stored
    names that this release does not declare."""
    data, stored = await asyncio.to_thread(read_file, config_path), await _stored(engine)
    differ = []
    for name, setting in SETTINGS.items():
        here, there = setting.in_file(data), stored.get(name)
        if not same(setting.default if here is None else here,
                    setting.default if there is None else there):
            differ.append(Difference(name, here, there))
    return tuple(differ), tuple(sorted(stored.keys() - SETTINGS.keys()))
