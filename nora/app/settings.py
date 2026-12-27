"""The one way a setting is changed, and the import and comparison of a config.toml.

Who may change one is asked before this: it checks the change and not the asker."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncEngine

from nora.agent.bedrock_models import ModelChoiceError
from nora.app.model_start import check_models, check_sign_in
from nora.app.startup import StartupError
from nora.config import ConfigError
from nora.config_settings import (
    SETTINGS,
    build,
    held_in_database,
    in_two_places,
    read_file,
    same,
    two_places,
    with_credentials,
)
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
    `rule` is ours, for whoever can't read it, or None."""

    def __init__(
        self, why: Why, names: Sequence[str], detail: str = "", *, rule: str | None = None,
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
        await asyncio.to_thread(_check, config_path, after, asked)
        for one in changes:
            await put_setting(conn, one.name, one.value, operation_id=operation_id)


#: What each rule that a change can break is told as, by words the rule itself uses. Those words may
#: quote the file, so they are never told: a rule that is not here is one that nobody names.
_RULES: tuple[tuple[str, str], ...] = (
    ("unknown default model provider", "The host's file has no provider of this name."),
    ("llm requires provider or base_url", "She needs a model provider."),
    ("llm.model\n  Field required", "She needs a main model."),
    ("a changed provider requires an explicit model",
     "The host's file sends one of her jobs to a provider without saying which model."),
    ("a media provider requires an explicit model",
     "Looking at pictures is switched on and needs a model."),
    ("enabled image describer requires", "Looking at pictures is switched on and needs a model."),
    ("does not accept", "The provider does not take the pictures, sound or videos it would get."),
    ("cannot run on a bedrock-converse provider",
     "Something that is switched on does not run at this kind of provider."),
    ("enabled needs [social] enabled",
     "The host's file switches on a network that needs reading social networks."),
    ("other than the one writing lessons", "A model may not check what it wrote itself."),
    ("is not a Bedrock model", "The provider has no model of this name."),
    ("is called through an inference profile", "The provider knows this model by a longer name."),
    ("cannot be called from the Region", "The provider does not offer this model in its Region."),
    ("does not run at reasoning_effort", "The model does not think this much or this little."),
    ("does not document a required tool", "The model cannot think this much and use her tools."),
    ("takes max_tokens from", "The model does not take answers as long as the host's file allows."),
    ("takes a temperature from", "The model does not take the temperature in the host's file."),
)


def _told(words: str) -> str | None:
    return next((told for mark, told in _RULES if mark in words), None)


def _check(config_path: Path, after: Stored, asked: dict[str, Change]) -> None:
    """Refuse what Nora's next start would refuse, as far as that is known without a provider."""
    data = read_file(config_path)
    if held_in_database(data) and (names := in_two_places(data, after)):
        raise SettingRefusedError("in_file", names, two_places(names))
    try:
        built = build(data, config_path.parent, after)
    except ConfigError as exc:
        raise SettingRefusedError(
            "clash", list(asked), str(exc), rule=_told(str(exc))) from None
    if wrong := sorted(built.refused & {name for name in asked if name in after}):
        raise SettingRefusedError("not_allowed", wrong)
    try:
        cfg = with_credentials(built.config, config_path.parent, starting=True)
    except ConfigError:  # its words name the variable
        raise SettingRefusedError("credential", list(asked)) from None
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
