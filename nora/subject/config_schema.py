"""Validate subject inputs through the application's schemas without credentials."""

from __future__ import annotations

import re
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from pydantic import ValidationError

from nora.app.composition_lesson_check import independent_judge_model
from nora.app.startup import StartupError as StartupError
from nora.config import Config, drop_removed_keys
from nora.config import ConfigError as ConfigError
from nora.persons import PersonsError as PersonsError
from nora.persons import load_persons

_SECTION = re.compile(r"^Value error, \[([a-z_.]+)\](?: ([a-z_]+))?")
_ROOT_PATHS = {
    "unknown default model provider": "llm.provider",
    "llm requires provider or base_url": "llm.base_url",
    "unknown model route provider": "model_routes",
    "a changed provider requires an explicit model": "model_routes",
    "a media provider requires an explicit model": "media.describe",
}


class _SchemaConfig(Config):
    @property
    def credentials(self) -> dict[str, str]:
        return {}


def _path(location: tuple[str | int, ...]) -> str:
    return ".".join(str(part).encode("unicode_escape").decode("ascii") for part in location)


def _unknown_routes(tree: dict[str, Any], base: Path) -> list[str]:
    # Isolate the unnamed route error for diagnostics only. The original tree
    # already failed validation and remains rejected.
    paths = []
    for purpose, route in tree["model_routes"].items():
        try:
            Config.model_validate(
                {**tree, "model_routes": {purpose: route}}, context={"base": base})
        except ValidationError as exc:
            if any(error["msg"] == "Value error, unknown model route purpose"
                   for error in exc.errors(include_input=False)):
                paths.append(_path(("model_routes", purpose)))
    return paths or ["model_routes"]


def _config_paths(exc: ValidationError, tree: dict[str, Any], base: Path) -> list[str]:
    paths = []
    for error in exc.errors(include_input=False):
        if error["loc"]:
            paths.append(_path(error["loc"]))
            continue
        message = error["msg"]
        if message == "Value error, unknown model route purpose":
            paths.extend(_unknown_routes(tree, base))
            continue
        match = _SECTION.match(message)
        if match:
            section, field = match.groups()
            table: Any = tree
            for key in section.split("."):
                table = table.get(key) if isinstance(table, dict) else None
            paths.append(f"{section}.{field}" if isinstance(table, dict) and field in table
                         else section)
        else:
            stripped = message.removeprefix("Value error, ")
            if stripped.startswith((
                "unknown media model provider",
                "media provider ",
                "enabled image describer requires ",
            )):
                paths.append("media.describe")
            else:
                paths.append(_ROOT_PATHS.get(stripped, "config.toml"))
    return paths


def validate_config(tree: dict[str, Any], *, base: Path) -> _SchemaConfig:
    """Run the schema and path resolution used by the production config loader."""
    tree = deepcopy(tree)
    drop_removed_keys(tree)
    try:
        return _SchemaConfig.model_validate(tree, context={"base": base})
    except ValidationError as exc:
        raise ConfigError(", ".join(sorted(set(_config_paths(exc, tree, base))))) from None


def validate_identity(text: str) -> None:
    """Run the full production persons loader, including account uniqueness."""
    with TemporaryDirectory(prefix="nora-subject-identity-") as directory:
        path = Path(directory) / "identity.toml"
        path.write_text(text, encoding="utf-8")
        try:
            load_persons(path)
        except PersonsError as exc:
            error = exc.__cause__
            if isinstance(error, ValidationError):
                paths = {_path(item["loc"]) for item in error.errors(include_input=False)}
                raise PersonsError(", ".join(sorted(paths))) from None
            raise PersonsError("persons (account identifier check)") from None


def validate_lesson_judge(cfg: _SchemaConfig, *, subject_model: str | None) -> None:
    """Run the startup independence check on effective routes without a secret file."""
    cfg = cfg.model_copy(update={"llm": cfg.llm.model_copy(update={"model": subject_model})}
                         if subject_model is not None else {})
    try:
        independent_judge_model(cfg)
    except StartupError:
        raise StartupError("model_routes.lesson_check (lesson-check independence)") from None
