"""`nora settings import` and `nora settings compare`: a config.toml against the database.

They print the names and values of declared settings alone, none of which is a credential, an
address or a credential's name."""

from __future__ import annotations

import argparse
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.app.cli import CliError
from nora.app.settings import SettingRefusedError, compare_settings, import_settings
from nora.config import ConfigError
from nora.config_settings import SETTINGS, database_url, read_file
from nora.infra.sql.engine import create_sql_engine

#: What `compare` ends with when it found a difference; 1 says that it could not compare.
DIFFERENT = 3


def add_settings_subcommands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    parent: argparse.ArgumentParser,
) -> None:
    """Register `nora settings`."""
    group = subparsers.add_parser(
        "settings", parents=[parent],
        help="bring the declared settings of config.toml into the database, or compare the two",
    )
    commands = group.add_subparsers(dest="settings_command", required=True)
    commands.add_parser(
        "import", parents=[parent],
        help="store what config.toml says of each declared setting, all or none",
    ).set_defaults(func=cmd_import)
    commands.add_parser(
        "compare", parents=[parent],
        help="print each declared setting that config.toml and the database hold differently",
    ).set_defaults(func=cmd_compare)


@asynccontextmanager
async def _database(path: Path) -> AsyncIterator[AsyncEngine]:
    """The database the file names; every failure becomes words that quote no address."""
    try:
        engine = create_sql_engine(database_url(read_file(path), path.parent))
        try:
            yield engine
        finally:
            await engine.dispose()
    except SettingRefusedError as exc:
        raise CliError(f"nothing was stored. {exc}\n{exc.detail}".rstrip()) from None
    except ConfigError as exc:
        raise CliError(str(exc)) from None
    except (OSError, SQLAlchemyError) as exc:
        raise CliError(f"the database cannot be used ({type(exc).__name__})") from None


def _shown(name: str, value: Any) -> str:
    if value is not None:
        return repr(value) if isinstance(value, str | int | float) else "not one value"
    default = SETTINGS[name].default
    return "not set" if default is None else f"not set, so {default!r}"


async def cmd_import(args: argparse.Namespace) -> int:
    path = Path(args.config)
    async with _database(path) as engine:
        names = await import_settings(
            engine, path, operation_id=f"settings-import-{uuid.uuid4()}", actor=None)
    print("\n".join(f"stored {name}" for name in names) or "nothing to store: they are the same")
    return 0


async def cmd_compare(args: argparse.Namespace) -> int:
    path = Path(args.config)
    async with _database(path) as engine:
        differ, unknown = await compare_settings(engine, path)
    for one in differ:
        print(f"{one.name}: config.toml {_shown(one.name, one.in_file)}; "
              f"database {_shown(one.name, one.in_database)}")
    for name in unknown:
        print(f"{name}: in the database, and no setting of this release")
    if not differ and not unknown:
        print("no difference")
    return DIFFERENT if differ or unknown else 0
