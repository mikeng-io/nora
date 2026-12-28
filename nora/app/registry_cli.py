"""`nora registry`: bring the groups, servers and rooms of `policy.toml` into the database, and tell
where the two differ. They follow the file by themselves, for entries of the audit log to point at,
and nothing is answered from them yet, so neither changes what Nora does.

An install whose people still come from files is handed over first (`managed_identity_handoff`):
that asks for a target no other operation has touched."""

from __future__ import annotations

import argparse
from collections.abc import Callable

from nora.config import Config
from nora.domain.registry_rows import RegistryRefusedError
from nora.domain.resource_registry import ChannelObservation, DiscoveredRooms
from nora.infra.sql.engine import create_readonly_sql_engine, create_sql_engine
from nora.infra.sql.registry_rows import SqlRegistryRecord
from nora.people import import_registry, registry_differences
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import Policy, PolicyError, load_policy


def add_registry_subcommand(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    parent: argparse.ArgumentParser,
    config: Callable[[argparse.Namespace], Config], database_url: Callable[[Config], str],
) -> None:
    """Register `nora registry`."""
    async def bring(args: argparse.Namespace) -> int:
        cfg = config(args)
        return await run_import(cfg, database_url(cfg), apply=args.apply)

    async def compare(args: argparse.Namespace) -> int:
        cfg = config(args)
        return await run_compare(cfg, database_url(cfg))

    registry = subparsers.add_parser(
        "registry", parents=[parent], help="groups, servers and rooms in the database")
    commands = registry.add_subparsers(dest="registry_command", required=True)
    importing = commands.add_parser(
        "import", parents=[parent],
        help="hand policy.toml's groups, servers and rooms over to the database, once")
    importing.add_argument("--apply", action="store_true", help="write; without it only check")
    importing.set_defaults(func=bring)
    commands.add_parser(
        "compare", parents=[parent],
        help="every difference between policy.toml and the database, by id; changes nothing",
    ).set_defaults(func=compare)


async def _sources(
    cfg: Config, record: SqlRegistryRecord,
) -> tuple[Policy, tuple[ChannelObservation, ...], StaticChannelDirectory]:
    """The file as Nora reads it, over the channels she last saw."""
    observed, listed = await record.channels_seen()
    channels: dict[str, dict[str, str]] = {guild: {} for guild in listed}
    for row in observed:
        held = channels.setdefault(row.guild_id, {})
        if not row.retired:
            held[row.channel_id] = row.name
    directory = StaticChannelDirectory(channels)
    discovery = DiscoveredRooms()
    discovery.restore(observed)
    try:
        policy = load_policy(cfg.policy_file, channels=directory, discovery=discovery)
    except PolicyError as exc:
        if not cfg.policy_file.expanduser().exists():
            raise RegistryRefusedError("there is no policy.toml at `policy_file`") from exc
        # The reason itself names rooms and people.
        raise RegistryRefusedError("policy.toml is not valid, so Nora would refuse it too") from exc
    return policy, observed, directory


async def run_import(cfg: Config, url: str, *, apply: bool) -> int:
    engine = create_sql_engine(url)
    record = SqlRegistryRecord(engine)
    try:
        policy, observed, channels = await _sources(cfg, record)
        written = await import_registry(record, policy, observed, channels, apply=apply)
    except RegistryRefusedError as exc:
        print("refused, nothing written:")
        for reason in exc.reasons:
            print(f"  {reason}")
        return 1
    finally:
        await engine.dispose()
    if any(entry.ignore or entry.ambient_channels for entry in policy.conversations):
        print("the names under `ignore` and `ambient` keep the ids of today's channels: "
              "one that is called so later is not among them")
    if not written:
        print("the file's registry was handed over already; nothing written")
    else:
        print("imported" if apply else "it can be imported; nothing written, give --apply to write")
    return 0


async def run_compare(cfg: Config, url: str) -> int:
    engine = create_readonly_sql_engine(url)
    record = SqlRegistryRecord(engine)
    try:
        policy, observed, channels = await _sources(cfg, record)
        found = registry_differences(policy, await record.read(), observed, channels)
    except RegistryRefusedError as exc:
        found = list(exc.reasons)
    finally:
        await engine.dispose()
    for difference in found:
        print(difference)
    print(f"{len(found)} differences" if found else "no difference")
    return 1 if found else 0
