"""Validate changes before atomic replacement so a crash leaves a valid file. Preserve comments for
operators. Keep secrets in environment variables and leave restarts to the operator."""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import tempfile
from pathlib import Path

import tomlkit
from tomlkit.exceptions import TOMLKitError

from nora.config import Config, ConfigError, DreamerConfig, load
from nora.config.settings import SETTINGS, held_in_database

#: The tree the running service resolves its config file's relative folders in.
_INSTALLED = Path(__file__).resolve().parents[2]

# ── deferred imports (circular-import break) ───────────────────────────────

def _cli_error(message: str) -> Exception:
    """Resolve the error lazily to avoid a circular CLI import."""
    from nora.app.cli import CliError
    return CliError(message)


def _load_config(args: argparse.Namespace) -> Config:
    """Load the file alone: these commands look at config.toml, never at the database."""
    try:
        return load(Path(args.config), require_secrets=False, reads_settings=False)
    except ConfigError as exc:
        raise _cli_error(str(exc)) from exc


# ── dot-path navigation ──────────────────────────────────────────────────

def _navigate(
    doc: tomlkit.container.Container, dotted: str
) -> tuple[tomlkit.container.Container | dict[object, object], str]:
    """Find the leaf container and reject missing intermediate sections."""
    parts = dotted.split(".")
    if not parts or not all(parts):
        raise _cli_error(f"bad dotted key: {dotted!r}")
    current = doc
    for part in parts[:-1]:
        if part not in current:
            path_so_far = ".".join(parts[: parts.index(part) + 1])
            raise _cli_error(f"no [{path_so_far}] section in {dotted!r}")
        current = current[part]
        if not isinstance(current, dict | tomlkit.container.Container):
            raise _cli_error(
                f"{'.'.join(parts[: parts.index(part) + 1])} is a scalar, not a table"
            )
    return current, parts[-1]


def _get_value(doc: tomlkit.container.Container, dotted: str) -> object:
    container, key = _navigate(doc, dotted)
    if key not in container:
        raise _cli_error(f"key {dotted!r} is not set")
    return container[key]


def _render_value(value: object) -> str:
    """Print strings raw so operators can use unquoted values."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    if isinstance(value, (dict, tomlkit.container.Container)):
        return tomlkit.dumps(value).strip()
    if isinstance(value, (list, tomlkit.items.Array)):
        return str(value)
    return str(value)


def _parse_value_expression(expression: str, current: object | None = None) -> object:
    """Preserve existing types so phones stay strings. Parse new keys when possible."""
    try:
        parsed = tomlkit.parse(f"x = {expression}\n")
        value = parsed["x"]
    except (TOMLKitError, ValueError):
        return expression

    if current is None:
        return value
    if type(value) is type(current):
        return value
    # Explicit type mismatch: the operator typed a bare word for a string
    # key (e.g. a phone number) — keep it a string.
    return expression


# ── sync core (runs under asyncio.to_thread — same pattern as cli._rewrite_env) ──

def _read_doc(path: Path) -> tuple[str, tomlkit.container.Container]:
    """Keep the exact original text for rollback."""
    text = path.read_text(encoding="utf-8")
    return text, tomlkit.parse(text)


def _atomic_write(path: Path, text: str) -> None:
    """Replace atomically with the original mode so a crash preserves the old file."""
    mode = path.stat().st_mode & 0o777
    # An exclusive random name prevents a planted symlink from capturing the write.
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent, prefix=path.name + ".", suffix=".tmp"
    )
    try:
        # Set permissions before writing so private configuration is never briefly readable.
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def _cmd_get(args: argparse.Namespace) -> int:
    _load_config(args)  # fail fast if the file is already broken
    path = Path(args.config)
    _text, doc = _read_doc(path)
    value = _get_value(doc, args.key)
    print(_render_value(value))
    return 0


def _validate_candidate(path: Path, doc: tomlkit.container.Container) -> None:
    """Validate a temporary sibling first so a crash cannot leave an invalid live file."""
    mode = path.stat().st_mode & 0o777
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent, prefix=path.name + ".", suffix=".candidate"
    )
    tmp = Path(tmp_name)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(tomlkit.dumps(doc))
        load(tmp, require_secrets=False, reads_settings=False)
    except ConfigError as exc:
        raise _cli_error(f"change rejected: {exc}") from exc
    except OSError as exc:
        raise _cli_error(f"could not validate candidate config: {exc}") from exc
    finally:
        tmp.unlink(missing_ok=True)


# Field names that reference `.env` variables by name — secrets live in
# .env, never in the config file, and the CLI must not let the operator
# paste a secret value into them or echo one back.
_SECRET_ENV_SUFFIXES = ("_env",)


def _is_secret_env_key(dotted: str) -> bool:
    return dotted.lower().endswith(_SECRET_ENV_SUFFIXES)


def _render_display(value: object, secret: bool = False) -> str:
    """Redact environment references, which must name a variable rather than hold a secret."""
    if secret:
        return "<redacted — set in .env, not via config CLI>"
    return _render_value(value)


def _cmd_set(args: argparse.Namespace) -> int:
    _load_config(args)
    path = Path(args.config)
    old_text, doc = _read_doc(path)
    if args.key in SETTINGS and held_in_database(doc):
        raise _cli_error(f"{args.key} is held in the database, and a second value here would stop "
                         "the next start. `nora settings import` with a config.toml that names it "
                         "stores the value")

    container, key = _navigate(doc, args.key)
    old = container.get(key)
    secret = _is_secret_env_key(args.key)
    value = _parse_value_expression(args.value, current=old)
    if secret and (
        not isinstance(value, str)
        or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value)
    ):
        # Require environment variable names so credentials cannot be stored directly.
        raise _cli_error(
            f"{args.key} is an env-var NAME field — value must be a valid "
            "environment variable name, e.g. OMNIROUTE_API_KEY (the secret "
            "itself lives in .env)"
        )
    container[key] = value

    _validate_candidate(path, doc)

    _atomic_write(path, tomlkit.dumps(doc))
    try:
        load(path, require_secrets=False, reads_settings=False)
    except ConfigError as exc:
        # The file is invalid — restore the old bytes so a failed edit
        # never leaves the operator with a config the daemon refuses.
        _atomic_write(path, old_text)
        raise _cli_error(f"change rejected: invalid resulting config: {exc}") from exc

    if old is None:
        print(f"set {args.key} = {_render_display(value, secret=secret)}")
    else:
        print(
            f"{args.key}: {_render_display(old, secret=secret)} -> "
            f"{_render_display(value, secret=secret)}"
        )
    if args.key == "settings.source" and held_in_database(doc):
        print("before the restart: `nora settings compare` must print no difference. A setting "
              "stored earlier and no longer in this file would count")
    print("restart to apply: docker compose up -d --force-recreate nora")
    return 0


def _cmd_unset(args: argparse.Namespace) -> int:
    _load_config(args)
    path = Path(args.config)
    old_text, doc = _read_doc(path)

    container, key = _navigate(doc, args.key)
    if key not in container:
        raise _cli_error(f"key {args.key!r} is not set")
    old = container.pop(key)

    _validate_candidate(path, doc)

    _atomic_write(path, tomlkit.dumps(doc))
    try:
        load(path, require_secrets=False, reads_settings=False)
    except ConfigError as exc:
        _atomic_write(path, old_text)
        raise _cli_error(f"change rejected: invalid resulting config: {exc}") from exc

    print(
        f"unset {args.key} "
        f"(was {_render_display(old, secret=_is_secret_env_key(args.key))})"
    )
    if args.key in SETTINGS and held_in_database(doc):
        print("taken out of the file alone: it is held in the database, and that value stays")
        return 0
    print("restart to apply: docker compose up -d --force-recreate nora")
    return 0


def _check_instruction_folders(path: Path, cfg: Config) -> None:
    """Refuse an instruction folder that startup would not find."""
    # A deploy validates a copy of the file outside the installed tree, so a folder also counts
    # where it would be with the file in its installed place.
    source = path.expanduser().read_bytes()
    installed = load(_INSTALLED / path.name, require_secrets=False, source=source,
                     reads_settings=False)
    for key, default, here, there in (
        ("[doctrine] dir", "nora/doctrine", cfg.doctrine.dir, installed.doctrine.dir),
        ("[dreamer] dir", DreamerConfig.model_fields["dir"].default,
         cfg.dreamer.dir, installed.dreamer.dir),
    ):
        if not here.is_dir() and not there.is_dir():
            raise _cli_error(
                f"{key}: this version has no folder {there} (the default is \"{default}\")"
            )


def _cmd_validate(args: argparse.Namespace) -> int:
    path = Path(args.config)
    _check_instruction_folders(path, _load_config(args))
    print(f"ok — {path} is valid")
    return 0


def _cmd_path(args: argparse.Namespace) -> int:
    print(str(Path(args.config).resolve()))
    return 0


# ── async wrappers (the CLI dispatcher awaits args.func; file I/O stays in
#    to_thread so the event loop never blocks — mirror of cli._rewrite_env) ──

async def cmd_config_get(args: argparse.Namespace) -> int:
    return await asyncio.to_thread(_cmd_get, args)


async def cmd_config_set(args: argparse.Namespace) -> int:
    return await asyncio.to_thread(_cmd_set, args)


async def cmd_config_unset(args: argparse.Namespace) -> int:
    return await asyncio.to_thread(_cmd_unset, args)


async def cmd_config_validate(args: argparse.Namespace) -> int:
    return await asyncio.to_thread(_cmd_validate, args)


async def cmd_config_path(args: argparse.Namespace) -> int:
    return await asyncio.to_thread(_cmd_path, args)


# ── parser wiring ────────────────────────────────────────────────────────

def add_config_subcommands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    parent: argparse.ArgumentParser,
) -> None:
    """Register `config` on the top-level parser (called from cli.add_subcommands)."""
    config = subparsers.add_parser(
        "config", parents=[parent], help="read and mutate config.toml safely",
    )
    config_sub = config.add_subparsers(dest="config_command", required=True)

    get = config_sub.add_parser("get", parents=[parent], help="print one setting")
    get.add_argument("key", help="dotted key, e.g. llm.budgets.web_fetch")
    get.set_defaults(func=cmd_config_get)

    set_ = config_sub.add_parser(
        "set", parents=[parent], help="set one setting atomically",
    )
    set_.add_argument("key", help="dotted key, e.g. llm.budgets.web_fetch")
    set_.add_argument("value", help="TOML literal or plain string")
    set_.set_defaults(func=cmd_config_set)

    unset = config_sub.add_parser(
        "unset", parents=[parent], help="remove one key",
    )
    unset.add_argument("key", help="dotted key to remove")
    unset.set_defaults(func=cmd_config_unset)

    validate = config_sub.add_parser(
        "validate", parents=[parent],
        help="check the file parses and passes the schema",
    )
    validate.set_defaults(func=cmd_config_validate)

    path = config_sub.add_parser(
        "path", parents=[parent], help="print the resolved config path",
    )
    path.set_defaults(func=cmd_config_path)
