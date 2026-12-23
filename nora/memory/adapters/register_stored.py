"""Command: python -m nora.memory.adapters.register_stored --config PATH."""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora import config
from nora.access import EmptyPersons
from nora.app.composition_stores import managed_identity
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.graph_exchanges import SqlExchanges
from nora.infra.sql.item_registration import RegistrationScope
from nora.infra.sql.media_items import derive_media_items
from nora.memory.adapters.graph_search import rebuild_graph_search
from nora.memory.adapters.stored_row_registration import Progress, SqlStoredRows
from nora.memory.app.register_stored_rows import RegisterStoredRows, TableRegistration
from nora.persons import Persons, load_persons
from nora.policy import Policy, load_policy

if TYPE_CHECKING:
    from nora.platform.discord.channels import StaticChannelDirectory


def _directory(path: Path | None) -> StaticChannelDirectory:
    # Only this command reads a snapshot, and the module brings the Discord client with it.
    from nora.platform.discord.channels import StaticChannelDirectory

    if path is None:
        return StaticChannelDirectory()
    try:
        snapshot = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit("unavailable: could not read channel-directory JSON") from exc
    if not isinstance(snapshot, dict) or not all(
        guild and isinstance(channels, dict)
        and all(channel and isinstance(name, str) for channel, name in channels.items())
        for guild, channels in snapshot.items()
    ):
        raise SystemExit(
            "unavailable: channel-directory must map guild IDs to channel ID/name maps",
        )
    return StaticChannelDirectory(channels=snapshot)


class MissingRegistrationGuildError(ValueError):
    """A guild named by policy is absent from the offline channel directory."""


def load_registration_policy(policy_path: Path, directory: StaticChannelDirectory) -> Policy:
    policy = load_policy(policy_path, channels=directory)
    missing = sorted({
        conversation.guild
        for conversation in policy.conversations
        if conversation.guild and directory.guild_channels(guild_id=conversation.guild) is None
    })
    if missing:
        names = ", ".join(missing)
        raise MissingRegistrationGuildError(
            f"unavailable: Discord channel-directory missing guilds {names}")
    return policy


def _registration_policy(policy_path: Path, channel_directory: Path | None) -> Policy:
    try:
        return load_registration_policy(policy_path, _directory(channel_directory))
    except MissingRegistrationGuildError as exc:
        raise SystemExit(str(exc)) from None


async def _rebuild_graph_projection(
    engine: AsyncEngine, counts: dict[str, TableRegistration],
    before_batch: Callable[[], Awaitable[None]] | None,
    *, rebuild_search: bool = True,
) -> dict[str, TableRegistration]:
    async with engine.begin() as conn:
        counts["media_item"] = TableRegistration(await derive_media_items(conn), 0)
        fold = SqlExchanges()
        exchanges = await fold.rebuild_exchanges(
            conn, before_room=before_batch, historical=True,
        )
        counts["graph_exchange"] = TableRegistration(exchanges, 0)
        if rebuild_search:
            units = sorted(await conn.scalars(sa.select(REGISTRY.c.unit).distinct()))
            for unit in units:
                await rebuild_graph_search(conn, unit)
    return counts


async def register_rows(
    engine: AsyncEngine, *, policy: Policy, persons: Persons, progress: Progress | None = None,
    batch_size: int = 2000, before_batch: Callable[[], Awaitable[None]] | None = None,
    rebuild_search: bool = True,
) -> dict[str, TableRegistration]:
    store = SqlStoredRows(
        engine, RegistrationScope(policy, persons), progress=progress, before_batch=before_batch,
    )
    counts = await RegisterStoredRows(store, batch_size=batch_size).run()
    return await _rebuild_graph_projection(
        engine, counts, before_batch, rebuild_search=rebuild_search,
    )


async def register_with_policy(
    engine: AsyncEngine, *, policy_path: Path, persons: Persons,
    channel_directory: Path | None, rebuild_search: bool = True,
) -> dict[str, TableRegistration]:
    policy = _registration_policy(policy_path, channel_directory)
    return await register_rows(
        engine, policy=policy, persons=persons, rebuild_search=rebuild_search,
    )


async def _register(
    path: Path, channel_directory: Path | None, *, rebuild_search: bool = True,
) -> None:
    cfg = config.load(path, require_secrets=False)
    url = cfg.credentials.get(cfg.store.database_url_env)
    if not url:
        raise SystemExit(f"Postgres URL is missing ({cfg.store.database_url_env})")
    engine = create_sql_engine(url)
    try:
        if cfg.identity.backend == "managed":
            policy = _registration_policy(cfg.policy_file, channel_directory)
            managed = await managed_identity(cfg, EmptyPersons(), policy, engine)
            try:
                scope = RegistrationScope(policy, None, access=managed.services.access)
                counts = await RegisterStoredRows(SqlStoredRows(engine, scope)).run()
                counts = await _rebuild_graph_projection(
                    engine, counts, None, rebuild_search=rebuild_search,
                )
            finally:
                if managed.session is not None:
                    await managed.session.close()
        else:
            counts = await register_with_policy(
                engine, policy_path=cfg.policy_file, persons=load_persons(cfg.identity_file),
                channel_directory=channel_directory, rebuild_search=rebuild_search,
            )
    finally:
        await engine.dispose()
    for family, report in counts.items():
        print(
            f"{family} registered={report.registered} unscoped={report.unscoped} "
            f"covered={report.covered}"
        )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Register existing rows after the graph migration")
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    parser.add_argument(
        "--channel-directory", type=Path, metavar="JSON",
        help='Offline Discord room-channel snapshot, {"guild_id": {"channel_id": "name"}}. '
             'Required for every guild in policy.',
    )
    parser.add_argument(
        "--no-search-rebuild", action="store_true",
        help="Skip the final graph search rebuild (still derives media items and exchanges).",
    )
    args = parser.parse_args(argv)
    asyncio.run(_register(
        args.config, args.channel_directory, rebuild_search=not args.no_search_rebuild,
    ))


if __name__ == "__main__":
    main()
