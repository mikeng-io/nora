"""`nora access compare`: whether Nora's record and the published grants answer every access
question alike (docs/operations/ory.md, «The record and the grants compared»). It reads, changes
nothing and prints numbers alone."""

from __future__ import annotations

import argparse
import functools
import time
from collections.abc import Callable

from aiohttp import ClientSession
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.config import Config
from nora.domain.resource_registry import DiscoveredRooms, PolicyRegistry
from nora.infra.ory import KetoClient, OrySignInError
from nora.infra.sql.engine import create_readonly_sql_engine
from nora.infra.sql.resource_registry import StoredChannelDirectory
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.people import (
    Comparison,
    KetoGrantStore,
    RecordGrantStore,
    compare_access,
    ory_session,
    suspended_on_record,
)
from nora.policy import PolicyError, load_policy

#: What it answers: all alike, something differs, or not everything could be asked.
ALIKE, DIFFERS, NOT_WHOLE = 0, 1, 2


class _UnreadError(Exception):
    """Why nothing was compared. It names nobody and no room."""


def add_access_subcommand(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    parent: argparse.ArgumentParser,
    config: Callable[[argparse.Namespace], Config], database_url: Callable[[Config], str],
) -> None:
    """Register `nora access`."""
    async def compare(args: argparse.Namespace) -> int:
        cfg = config(args)
        return await run_comparison(cfg, database_url(cfg))

    access = subparsers.add_parser("access", parents=[parent], help="who may do what")
    commands = access.add_subparsers(dest="access_command", required=True)
    commands.add_parser(
        "compare", parents=[parent],
        help="ask Nora's record and the published grants everything; print numbers, change nothing",
    ).set_defaults(func=compare)


async def run_comparison(cfg: Config, url: str) -> int:
    """`nora access compare`."""
    engine, began = create_readonly_sql_engine(url), time.monotonic()
    try:
        found, blocks, whole = await _compared(cfg, engine)
    except _UnreadError as exc:
        print(f"nothing compared: {exc}")
        return NOT_WHOLE
    except (SQLAlchemyError, OSError, TimeoutError, OrySignInError) as exc:
        # The reason itself may hold an address or a row.
        print(f"nothing compared: a service did not answer ({type(exc).__name__})")
        return NOT_WHOLE
    finally:
        await engine.dispose()
    print("\n".join(_table(found)))
    print(f"{found.people} people, nobody and somebody unknown; {found.resources} resources; "
          f"{time.monotonic() - began:.0f} s")
    if blocks:
        print(f"{blocks} people whose access was narrowed and is not published yet: "
              "what differs may be theirs")
    if not whole:
        print("not every server's rooms are listed now, so some rooms were not asked about")
    if found.unread:
        print(f"{found.unread} questions got no answer")
    if found.differing:
        print(f"{found.differing} differences")
        return DIFFERS
    if found.unread or not whole:
        print("what was answered is alike, but not everything was")
        return NOT_WHOLE
    print("no difference")
    return ALIKE


async def _compared(cfg: Config, engine: AsyncEngine) -> tuple[Comparison, int, bool]:
    """What was found, how many blocks stand, and whether every room was asked about."""
    managed = cfg.identity.managed
    if cfg.identity.backend != "managed":
        raise _UnreadError("people come from identity.toml here, and no grants are published")
    key = cfg.credentials.get(managed.keto_key_env) if managed.keto_key_env else None
    if managed.keto_key_env and not key:
        raise _UnreadError("the key that [identity.managed] keto_key_env names is not set")
    rooms = DiscoveredRooms(live_only=True)
    channels = StoredChannelDirectory(engine, rooms)
    try:
        policy = load_policy(cfg.policy_file, channels=channels, discovery=rooms)
    except PolicyError:  # its text names rooms and people
        raise _UnreadError("policy.toml is not valid, so Nora would refuse it too") from None
    registry = policy.registry
    await channels.refresh({guild_id for _, guild_id, _ in registry.spaces()})
    registry.refresh()
    whole = not isinstance(registry, PolicyRegistry) or registry.discovery_complete
    async with ClientSession() as http:
        published = KetoGrantStore(KetoClient(
            session=await ory_session(managed, http), read_url=managed.keto_read_url,
            write_url="", timeout_seconds=managed.timeout_seconds, api_key=key))
        found = await compare_access(
            RecordGrantStore(engine), published, registry,
            functools.partial(suspended_on_record, engine))
    return found, len(await SqlStatementRecord(engine).blocked_subjects()), whole


def _table(found: Comparison) -> list[str]:
    heads = ("action", "resource", "both allow", "both deny", "only record", "only grants",
             "no answer")
    rows = [(action.value, kind.value, *map(str, (
                tally.allowed, tally.denied, tally.only_record_allows,
                tally.only_published_allows, tally.unread)))
            for (action, kind), tally in sorted(
                found.by.items(), key=lambda item: tuple(part.value for part in item[0]))]
    return [f"{one[0]:<19}{one[1]:<13}" + "".join(f"{cell:>13}" for cell in one[2:])
            for one in (heads, *rows)]
