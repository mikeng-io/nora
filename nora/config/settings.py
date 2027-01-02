"""The settings that may be held in the database: each one's declaration, and how the stored values
and config.toml become the one `Config`.

A setting's name is its key in config.toml, and its type, bounds and default are read off the
config model. Every other key is the file's alone.
"""

from __future__ import annotations

import copy
import logging
import math
import tomllib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import cache, cached_property
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Annotated, Any, Literal, get_args, get_origin
from zoneinfo import available_timezones

from pydantic import BaseModel, TypeAdapter, ValidationError

from nora import secret
from nora.config.common import (
    _CONTEXT,
    _NO_MODEL,
    ConfigError,
    SettingsConfig,
    drop_removed_keys,
    no_model,
    settings_unread,
)
from nora.config.models import BEDROCK, REASONING_EFFORTS, SETTABLE_ROUTES, ProviderConfig
from nora.config.provider_catalog import offered
from nora.config.root import Config
from nora.config.runtime import StoreConfig as _StoreConfig
from nora.config.settings_words import WORDS, Language, Words

if TYPE_CHECKING:
    from pydantic.fields import FieldInfo

    from nora.infra.sql.settings import Stored, Value

log = logging.getLogger("nora.config.settings")

#: Her model's name where it is in the database and the process does not read it. No provider knows
#: it. It is the one stand-in: every other declared setting has a default, and the rules across
#: keys that ask for one are left out there (`settings_unread`).
UNREAD = "held in the database"


def lacks_model(data: Mapping[str, Any], stored: Stored) -> bool:
    """Whether the database does not say yet what she thinks with: no model, or no provider where
    the file gives no address of its own."""
    llm = data.get("llm")
    own = isinstance(llm, dict) and bool(llm.get("base_url"))
    return not stored.get("llm.model") or not (own or stored.get("llm.provider"))


def same(one: Value | None, other: Value | None) -> bool:
    """Whether two values are one; `None` is not set. Python alone would take True for 1."""
    return isinstance(one, bool) is isinstance(other, bool) and one == other


#: A process of its own that reads the settings at its start.
Reader = Literal["position_collector", "public_door"]
#: Longer than any name of a model, a voice or a zone.
LONGEST_TEXT = 200


def _at(cfg: Config, path: tuple[str, ...]) -> Value | None:
    found: Any = cfg
    for part in path:
        if found is not None:
            found = found.get(part) if isinstance(found, dict) else getattr(found, part)
    value: Value | None = found
    return value


def _below(model: Any, part: str) -> tuple[Any, Any]:
    """The type and default of what stands under a key of a table; None where it has no default."""
    if get_origin(model) is dict:  # keyed by names, as `[model_routes]` is, with one type for all
        kind = get_args(model)[1]
        return kind, kind()
    field = model.model_fields[part]
    return field.annotation, (
        None if field.is_required() else field.get_default(call_default_factory=True))


@cache
def _time_zones() -> tuple[str, ...]:
    return tuple(sorted(available_timezones()))


@dataclass(frozen=True)
class Setting:
    """One declared setting; what people are told of it is in `settings_words`. `shut` is
    given where it guards something: the value that keeps that shut, which holds while the stored
    one is not allowed. Else the default holds then."""

    name: str
    #: The short name that the address of its page holds. It stays: links are kept in chats.
    slug: str
    owner: str
    #: The question it stands under: how she thinks, what she may do, when she speaks unasked.
    area: Literal["thinks", "does", "speaks", "keeps"]
    #: `at_once` only where the running Nora asks `LiveSettings` for it each time.
    applies: Literal["at_once", "next_start"] = "next_start"
    shut: Value | None = None
    #: For a text whose closed set the config model does not hold.
    one_of: Callable[[], tuple[str, ...]] | None = None
    #: What there is more of the further up its value is.
    more: Literal["costs", "reaches", "keeps"] | None = None
    #: The other processes whose work goes by it, each from its own start. One that only shows it,
    #: as the public door shows her models, is not named.
    readers: tuple[Reader, ...] = ()
    #: The key of the file, or the other setting, that does its work while it is empty.
    falls_to: str = ""
    #: Whether hosts had it in their file before it was declared. What the file says then holds
    #: until a value is stored, or they would not start after an update that nobody looked at.
    adopted: bool = False

    @property
    def words(self) -> Mapping[Language, Words]:
        return WORDS[self.name]

    @property
    def path(self) -> tuple[str, ...]:
        return tuple(self.name.split("."))

    @cached_property
    def _found(self) -> tuple[FieldInfo, Any]:
        """The config model's field and its default."""
        model: Any = Config
        default: Any = None
        for part in self.path[:-1]:
            held = getattr(default, part, None)
            model, default = _below(model, part)
            default = default if held is None else held
        field: FieldInfo = model.model_fields[self.path[-1]]
        if default is not None:
            return field, getattr(default, self.path[-1])
        return field, _below(model, self.path[-1])[1]

    @property
    def default(self) -> Value | None:
        """None where there is none: such a setting must be set, and cannot be set back."""
        found: Value | None = self._found[1]
        return found

    @property
    def choices(self) -> tuple[str, ...]:
        kind = self._found[0].annotation
        if get_origin(kind) is Literal:
            return get_args(kind)
        return () if self.one_of is None else self.one_of()

    @property
    def kind(self) -> Literal["text", "number", "flag"]:
        annotation = self._found[0].annotation
        if annotation is bool:
            return "flag"
        return "number" if annotation in (int, float) else "text"

    @property
    def bounds(self) -> dict[str, float]:
        """The numbers it lies between, by `ge`, `gt`, `le` and `lt`."""
        return {name: getattr(limit, name) for limit in self._found[0].metadata
                for name in ("ge", "gt", "le", "lt") if hasattr(limit, name)}

    @property
    def whole(self) -> bool:
        """Whether a number has to be a whole one."""
        return self._found[0].annotation is int

    def of(self, cfg: Config) -> Value | None:
        """What holds in a configuration that was built."""
        found = _at(cfg, self.path)
        return self.unset(cfg) if found is None or (found == "" and self.falls_to) else found

    def unset(self, cfg: Config) -> Value | None:
        """What holds while it is not set."""
        other = SETTINGS.get(self.falls_to)
        found = other.of(cfg) if other is not None else (
            _at(cfg, tuple(self.falls_to.split("."))) if self.falls_to else None)
        return found or self.default

    def allows(self, value: Value) -> bool:
        """Whether this release takes the value by itself, its bounds included."""
        field = self._found[0]
        kind: Any = field.annotation
        if field.metadata:
            kind = Annotated[(kind, *field.metadata)]
        try:
            TypeAdapter(kind).validate_python(value)
        except ValidationError:
            return False
        return self.takes(value)

    def takes(self, value: Value) -> bool:
        """Whether the value is of its kind and choices. `build` checks the rest."""
        if self.kind == "flag":
            return isinstance(value, bool)
        if self.kind == "number":
            return (isinstance(value, int | float) and not isinstance(value, bool)
                    and math.isfinite(value))
        return (isinstance(value, str) and value.isprintable()
                and value == value.strip() and len(value) <= LONGEST_TEXT
                and (not self.choices or value in self.choices)
                and (bool(value) or (self.default is not None and not self.falls_to)))

    def in_file(self, data: Mapping[str, Any]) -> Any:
        """What the file says, read as the config model reads it; None where it says nothing."""
        found: Any = data
        for part in self.path:
            if not isinstance(found, dict) or part not in found:
                return None
            found = found[part]
        if found == "" and self.falls_to:
            return None
        try:
            kind: Any = self._found[0].annotation
            return TypeAdapter(kind).validate_python(found)
        except ValidationError:
            return found


_DECLARED = (
    Setting("llm.provider", "model-provider", "agent", "thinks"),
    Setting("llm.model", "main-model", "agent", "thinks", more="costs"),
    Setting("llm.reasoning_effort", "reasoning-effort", "agent", "thinks",
            one_of=lambda: REASONING_EFFORTS, more="costs"),
    Setting("model_routes.lesson_check.provider", "second-model-provider", "cognition", "thinks",
            falls_to="model_routes.judge.provider", adopted=True),
    Setting("model_routes.lesson_check.model", "second-model", "cognition", "thinks", more="costs",
            falls_to="model_routes.judge.model", adopted=True),
    Setting("model_routes.judge.provider", "judge-provider", "cognition", "thinks", adopted=True),
    Setting("model_routes.judge.model", "judge-model", "cognition", "thinks", more="costs",
            falls_to="judge.model", adopted=True),
    Setting("model_routes.dreamer.provider", "reflection-provider", "cognition", "thinks",
            adopted=True),
    Setting("model_routes.dreamer.model", "reflection-model", "cognition", "thinks", more="costs",
            falls_to="dreamer.model", adopted=True),
    Setting("model_routes.vision.provider", "media-provider", "media", "thinks", adopted=True),
    Setting("model_routes.vision.model", "media-model", "media", "thinks", more="costs",
            adopted=True),
    Setting("media.describe.image.model", "picture-model", "media", "thinks", more="costs",
            falls_to="media.vision_model"),
    Setting("cognition.quiet_seconds", "quiet-before-reflection", "cognition", "thinks"),
    Setting("cognition.timezone", "time-zone", "cognition", "thinks", one_of=_time_zones,
            readers=("position_collector", "public_door")),
    Setting("search.enabled", "web-search", "agent", "does", more="costs"),
    Setting("search.provider", "search-service", "agent", "does"),
    Setting("image_gen.enabled", "picture-making", "media", "does", more="costs"),
    Setting("social.enabled", "social-networks", "social", "does", more="keeps"),
    Setting("presence.enabled", "member-locations", "presence", "does", shut=False, more="keeps",
            readers=("position_collector", "public_door")),
    Setting("speech.stt.enabled", "voice-notes", "voice", "does", more="costs"),
    Setting("speech.tts.enabled", "voice-channels", "voice", "does", more="costs"),
    Setting("speech.tts.voice", "voice", "voice", "does"),
    Setting("heartbeat.enabled", "speaking-unasked", "agent", "speaks", applies="at_once",
            more="reaches"),
)
#: Every declared setting, by name.
SETTINGS: Mapping[str, Setting] = MappingProxyType({one.name: one for one in _DECLARED})


def read_file(path: Path, source: bytes | None = None) -> dict[str, Any]:
    """The tables of config.toml; `source` is its bytes where they were read already."""
    if source is None and not path.exists():
        raise ConfigError(f"config file not found: {path}")
    try:  # `source`: what is parsed is what is recorded
        data = tomllib.loads((path.read_bytes() if source is None else source).decode())
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {path}: {exc}") from exc
    if dropped := drop_removed_keys(data):  # names only: a value could be private
        logging.getLogger("nora.config").warning(
            "%s holds keys nothing reads any more, ignored: %s", path.name, ", ".join(dropped))
    return data


def held_in_database(data: Mapping[str, Any]) -> bool:
    """Whether the file names the database. The config model refuses any other word."""
    settings = data.get("settings")
    return isinstance(settings, dict) and settings.get("source") == "database"


def _put(data: dict[str, Any], path: tuple[str, ...], value: Value) -> None:
    """Set one key, making the tables on its way."""
    # A new table begins as its owner's default has it, because its own class may differ: the
    # picture model named alone would switch picture reading off.
    model: Any = Config
    for part in path[:-1]:
        model, default = _below(model, part)
        if part not in data:
            data[part] = (default.model_dump(include=default.model_fields_set)
                          if isinstance(default, BaseModel) else {})
        data = data[part]
        if not isinstance(data, dict):  # the config model says what is wrong with it
            return
    data[path[-1]] = value


def _merged(data: Mapping[str, Any], values: Mapping[str, Value | None]) -> dict[str, Any]:
    """The file's tables with every declared setting taken from `values`, never from the file."""
    whole: dict[str, Any] = copy.deepcopy(dict(data))
    for name, setting in SETTINGS.items():
        table: Any = whole
        for part in setting.path[:-1]:
            table = table.get(part) if isinstance(table, dict) else None
        if isinstance(table, dict):
            table.pop(setting.path[-1], None)
        if (value := values.get(name)) is not None:
            _put(whole, setting.path, value)
    return whole


def still_in_file(data: Mapping[str, Any]) -> dict[str, Any]:
    """What the file says of each setting that holds from there until it is stored."""
    return {name: here for name, setting in SETTINGS.items()
            if setting.adopted and (here := setting.in_file(data)) is not None}


def _without_half_routes(
    values: Mapping[str, Value | None], data: Mapping[str, Any], stored: Stored,
) -> dict[str, Value | None]:
    """The values without each stored provider of a job that would go elsewhere without a model."""
    # One is set after the other. A provider that nobody knows is left in, and refused.
    whole, declared = dict(values), data.get("providers")
    known = offered(data).keys() | (declared.keys() if isinstance(declared, dict) else set())
    main = whole.get("llm.provider") or ""
    for purpose in SETTABLE_ROUTES:  # the judge first, where the check of lessons goes without
        name = f"model_routes.{purpose}.provider"
        goes = (whole.get("model_routes.judge.provider") if purpose == "lesson_check" else "")
        if (name in stored and whole.get(name) in known and whole[name] != (goes or main)
                and not whole.get(f"model_routes.{purpose}.model")):
            whole[name] = None
    return whole


@dataclass(frozen=True)
class Built:
    """The settings as they hold, and the names whose stored value this release does not allow."""

    config: Config
    refused: frozenset[str] = frozenset()


def build(
    data: Mapping[str, Any], base: Path, stored: Stored | None = None, *, unread: bool = False,
    may_lack_model: bool = False,
) -> Built:
    """Validate the whole configuration: the file, with the declared settings of `stored` where it
    is given. A stored value that is not allowed is left out and named; what else is wrong raises
    `ConfigError`. `unread` leaves out the rules that ask for a declared setting."""
    held = {name: value for name, value in (stored or {}).items() if name in SETTINGS}
    refused = {name for name, value in held.items() if not SETTINGS[name].takes(value)}
    # Two values make a model: while one of them is missing she has none, not half of one.
    none = may_lack_model and stored is not None and lacks_model(data, held)
    context = {"base": base, _CONTEXT: unread, _NO_MODEL: none}
    filed = {} if stored is None else still_in_file(data)
    while True:
        whole = data if stored is None else _merged(data, _without_half_routes({**filed, **{
            name: SETTINGS[name].shut if name in refused else value
            for name, value in held.items()}}, data, held) | ({"llm.model": ""} if none else {}))
        try:
            built = Config.model_validate(whole, context=context)
            built._still_in_file = filed
            return Built(built, frozenset(refused))
        except ValidationError as exc:
            wrong = {".".join(map(str, error["loc"])) for error in exc.errors()}
            wrong &= held.keys() - refused
            if not wrong:
                raise ConfigError(str(exc)) from exc
            refused |= wrong


def in_two_places(data: Mapping[str, Any], stored: Stored) -> tuple[str, ...]:
    """The settings the file still gives another value than the one that holds without it."""
    return tuple(
        name for name, setting in SETTINGS.items()
        if (name in stored or not setting.adopted)
        and (here := setting.in_file(data)) is not None
        and not same(here, stored.get(name, setting.default)))


def two_places(names: Iterable[str]) -> str:
    """Why nothing is chosen between the file and the database, naming the keys and no value."""
    return ("the settings are held in the database, and config.toml still gives another value to "
            f"{', '.join(names)}: take each out of the file, or bring the file's value in with "
            "`nora settings import`")


def database_url(data: Mapping[str, Any], base: Path) -> str:
    """The address of the database that holds the settings, by the name the file gives it."""
    store = data.get("store")
    name = (store if isinstance(store, dict) else {}).get(
        "database_url_env", _StoreConfig.model_fields["database_url_env"].default)
    try:
        url = secret.resolve(base / "secret.toml").get(str(name), "")
    except secret.SecretError as exc:
        raise ConfigError(str(exc)) from None
    if not url:
        raise ConfigError("the settings are held in the database, and the variable that [store] "
                          "database_url_env names is not set")
    return url


def _read_stored(data: Mapping[str, Any], base: Path) -> tuple[Stored, bool]:
    """What is stored, and whether she may go without a model: none is, and none ever was."""
    from sqlalchemy.exc import SQLAlchemyError

    from nora.infra.sql.engine import DatabaseRefusedError
    from nora.infra.sql.settings import had_model, read_settings

    url = database_url(data, base)
    try:
        stored = read_settings(url)
        return stored, lacks_model(data, stored) and not had_model(url)
    except DatabaseRefusedError as exc:
        raise ConfigError(str(exc)) from None
    except SQLAlchemyError as exc:  # its own words may quote the address
        raise ConfigError("the settings cannot be read from the database "
                          f"({type(exc).__name__})") from None


def read_config(path: Path, source: bytes | None, *, reads_settings: bool) -> Config:
    """The configuration from where `[settings] source` says. `reads_settings` is False for a
    process without the database, which may read none of the declared settings."""
    data, base = read_file(path, source), path.parent
    if not held_in_database(data):
        return build(data, base).config
    if not reads_settings:
        if SETTINGS["llm.model"].in_file(data) is None:
            data = copy.deepcopy(data)
            _put(data, SETTINGS["llm.model"].path, UNREAD)
        return build(data, base, unread=True).config
    stored, new = _read_stored(data, base)
    if names := in_two_places(data, stored):
        raise ConfigError(two_places(names))
    built = build(data, base, stored, may_lack_model=new)
    if filed := sorted(built.config.still_in_file.keys() - stored.keys()):
        log.warning("config.toml still holds %s, which can be held in the database: the file's "
                    "value holds until `nora settings import` stores it", ", ".join(filed))
    if not built.config.llm.model:
        log.warning("no model is set: she answers nobody until a provider and a model are")
    for name in sorted(built.refused):
        holds = SETTINGS[name].default if SETTINGS[name].shut is None else SETTINGS[name].shut
        log.warning("this release does not allow the stored value of %s: %r holds", name, holds)
    for name in sorted(stored.keys() - SETTINGS.keys()):
        log.warning("this release knows no setting %s: the stored value is not used", name)
    return built.config


def with_credentials(
    cfg: Config, base: Path, *, require_secrets: bool = True, starting: bool = False,
    reads_settings: bool = True,
) -> Config:
    """The settings with their credentials at hand, those a start needs demanded. The key of the
    main model is not where the database says who answers it, and says nobody or was not read."""
    known = cfg.settings.source == "file" or bool(
        cfg.llm.model and (reads_settings or cfg.llm.provider))

    if cfg.llm.provider:
        if cfg.llm.provider not in cfg.providers:  # unchecked where the settings are not read
            raise ConfigError("llm.provider names none of the [providers]")
        provider = cfg.providers[cfg.llm.provider]
        cfg = cfg.model_copy(update={"llm": cfg.llm.model_copy(update={
            "base_url": provider.address, "api_key_env": provider.api_key_env,
        })})
    cfg._secret_path = base / "secret.toml"
    try:
        cfg._credentials = secret.read(cfg._secret_path) if require_secrets else None
        if require_secrets:
            default = cfg.providers[cfg.llm.provider] if cfg.llm.provider else cfg.llm
            routed = [cfg.providers[r.provider] for r in cfg.model_routes.values() if r.provider]
            for endpoint in (*([default] if known else []), *routed):
                # Where keys can be given here, one that is missing is given while she runs.
                if not (cfg.custody.on or (
                        isinstance(endpoint, ProviderConfig) and endpoint.api == BEDROCK)):
                    secret.require(cfg.credentials, endpoint.api_key_env)
            if cfg.social.accounts.enabled:
                secret.require(cfg.credentials, cfg.social.accounts.credential_env)
            cfg.api.check_secrets(
                cfg.credentials,
                starting=starting,
                extra_registrations=cfg.bridge_intake_registrations(cfg.credentials),
            )
    except ValueError as exc:  # `SecretError` is one, and what `check_secrets` refuses
        raise ConfigError(str(exc)) from None
    return cfg


def load(
    path: Path, *, require_secrets: bool = True, source: bytes | None = None,
    starting: bool = False, reads_settings: bool = True,
) -> Config:
    """Validate settings; runtime loading also resolves required credentials. Schema-only callers
    pass require_secrets=False, Nora's own start `starting`, and a process without the database
    `reads_settings=False`. More: docs/operations/configuration.md."""
    path = Path(path).expanduser().resolve()
    cfg = read_config(path, source, reads_settings=reads_settings)
    return with_credentials(cfg, path.parent, require_secrets=require_secrets, starting=starting,
                            reads_settings=reads_settings)


__all__ = [
    "LONGEST_TEXT",
    "SETTINGS",
    "UNREAD",
    "Built",
    "Reader",
    "Setting",
    "SettingsConfig",
    "build",
    "database_url",
    "held_in_database",
    "in_two_places",
    "lacks_model",
    "load",
    "no_model",
    "read_config",
    "read_file",
    "same",
    "settings_unread",
    "still_in_file",
    "two_places",
    "with_credentials",
]
