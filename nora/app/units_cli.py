"""`nora units erase`: remove a unit for good, with everything held of it. It runs beside Nora, at
the host alone: no page, tool or operation of hers can start it."""

from __future__ import annotations

import argparse
import asyncio
import tomllib
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import redis.asyncio as aioredis
from redis.exceptions import RedisError
from sqlalchemy.exc import DBAPIError

from nora.app.bridge_reader import stream_name
from nora.app.file_store import check_bucket, files_client, media_cipher
from nora.app.startup import StartupError
from nora.config import Config
from nora.domain.computer import computer_unit_scope
from nora.domain.ports import BlobStore
from nora.infra.blobs import FilesystemBlobStore, RustfsBlobStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.unit_erasure import Erasing, ErasingElsewhereError, SqlUnitErasure
from nora.platform.bridge.queue import forget_rooms, held_of_rooms
from nora.policy import PolicyError, load_policy

#: A file that somebody sends again just now keeps its bytes.
PUT_GRACE_SECONDS = 3600.0


def add_units_subcommand(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    parent: argparse.ArgumentParser,
    config: Callable[[argparse.Namespace], Config], database_url: Callable[[Config], str],
) -> None:
    """Register `nora units`."""
    async def erase(args: argparse.Namespace) -> int:
        cfg = config(args)
        return await run_erase(cfg, database_url(cfg), Path(args.config), args.key, yes=args.yes)

    commands = subparsers.add_parser(
        "units", parents=[parent], help="remove a unit for good (operator only)",
    ).add_subparsers(dest="units_command", required=True)
    erasing = commands.add_parser(
        "erase", parents=[parent],
        help="erase a unit and everything held of it; without --yes it only counts",
        description="Take the unit's rooms and servers away first, take it out of the settings, "
        "start Nora again and make a backup. A run that was stopped goes on when it is repeated.")
    erasing.add_argument("key", help="the unit's key, as the settings wrote it")
    erasing.add_argument("--yes", action="store_true",
                         help="erase; it asks for the key once more. What is gone is gone")
    erasing.set_defaults(func=erase)


async def run_erase(
    cfg: Config, url: str, config_path: Path, unit: str, *, yes: bool,
    asked: Callable[[str], str] = input,
) -> int:
    engine = create_sql_engine(url)
    try:
        erasure = SqlUnitErasure(engine)
        try:
            blobs, queue = await _blobs(cfg), _queue(cfg)
        except StartupError as exc:
            print(f"refused, nothing erased: {exc}")
            return 1
        try:
            erasing = await erasure.names_of(unit)
            reasons = await _refusals(cfg, config_path, erasure, erasing)
            if not await _tell(erasure, erasing, blobs, queue):
                return 0
            for reason in reasons:
                print(f"refused: {reason}")
            if reasons or not yes:
                print("nothing erased" + ("" if reasons else "; give --yes to erase"))
                return 1 if reasons else 0
            if await asyncio.to_thread(asked, "Type the unit's key once more: ") != unit:
                print("that is another key; nothing erased")
                return 1
            async with erasure.run_alone():
                return await _erase(erasure, erasing, blobs, queue)
        except ErasingElsewhereError:
            print("refused: another run is erasing a unit now")
            return 1
        except DBAPIError as exc:
            print(f"the database stopped a step ({type(exc.orig).__name__}); what went stays "
                  "gone, run it again to go on")
            return 1
        except RedisError as exc:
            print(f"the queue of what arrives does not answer ({type(exc).__name__}); what went "
                  "stays gone, run it again to go on")
            return 1
        finally:
            if queue is not None:
                await queue.client.aclose()
    finally:
        await engine.dispose()


async def _erase(
    erasure: SqlUnitErasure, erasing: Erasing, blobs: BlobStore | None,
    queue: _Queue | None,
) -> int:
    erasing = await erasure.begin(erasing)
    # What waits there would be written as new rows.
    if queue is not None:
        print(f"queue: {await queue.forget(erasing.rooms)} arrivals")
    await erasure.quicken()
    gone: dict[str, int] = {}

    def told(table: str, rows: int) -> None:
        if table not in gone and gone:
            print(f"  {(last := next(reversed(gone)))}: {gone[last]}", flush=True)
        gone[table] = gone.pop(table, 0) + rows

    settled = await erasure.erase_rows(erasing, told)
    await erasure.drop_made(erasing.hashes, erasing)
    kept = await _delete_bytes(erasure, erasing, blobs)
    left = await erasure.count(erasing)
    waiting = 0 if queue is None else await queue.held(erasing.rooms)
    if left or not settled or waiting or kept:
        for table, (rows, versions) in left.items():
            print(f"still there: {table}: {rows} rows, {versions} earlier versions")
        if waiting:
            print(f"still there: {waiting} arrivals in the queue")
        if kept:
            print(f"still there: {kept} files; one that was sent within the hour is kept so long")
        print("not finished: run it again to go on")
        return 1
    await erasure.settle()
    print(f"erased: {await erasure.finish(erasing, f'erase_unit:{uuid4()}')} rows and earlier "
          "versions; nothing of the unit is left in the database")
    return 0


async def _delete_bytes(
    erasure: SqlUnitErasure, erasing: Erasing, blobs: BlobStore | None,
) -> int:
    """Delete the files nobody else's row names, and tell how many of them are still there."""
    alone = sorted(await erasure.alone_in(erasing.hashes))
    if blobs is None:
        return len(alone)
    done = [await blobs.delete(key=key, idle_seconds=PUT_GRACE_SECONDS) for key in alone]
    print(f"files: {done.count('deleted')} deleted, {len(erasing.hashes) - len(alone)} kept "
          "because something else names them")
    return done.count("kept")


async def _tell(
    erasure: SqlUnitErasure, erasing: Erasing, blobs: BlobStore | None,
    queue: _Queue | None,
) -> bool:
    """Say what is held and what stays; False when there is nothing to erase."""
    held = await erasure.count(erasing)
    if not held and not erasing.begun:
        print(f"nothing is held of {erasing.unit}")
        return False
    rows = sum(rows for rows, _ in held.values())
    versions = sum(versions for _, versions in held.values())
    print(f"held of {erasing.unit}: {rows} rows and {versions} earlier versions "
          f"in {len(held)} tables")
    for table, (here, before) in sorted(held.items(), key=lambda one: -sum(one[1])):
        print(f"  {table}: {here}" + (f" (and {before} earlier versions)" if before else ""))
    own, size, shared = await erasure.files_held(erasing)
    where = "" if blobs is not None else ", but no file store is set up here"
    print(f"files: {own} of its own, at least {size} bytes{where}; "
          f"{shared} that others have too, which stay")
    if queue is not None:
        print(f"queue: {await queue.held(erasing.rooms)} arrivals of its rooms")
    if erasing.shared:
        print(f"rooms that another unit has rows of too: {len(erasing.shared)}; there only what "
              "says this unit goes")
    if cited := await erasure.cited_elsewhere(erasing):
        print(f"stays: {cited} things other units know that were also said in its rooms")
    print("stays: what a person is by themselves, that calls were made and what they cost, and "
          "that somebody changed something, without what")
    print(f"not reached: its computer, if it had one (nora-computer-"
          f"{computer_unit_scope(erasing.unit)[:12]}), the bridges' journals, traces, "
          "providers' logs, backups and the chat itself; see the operations guide")
    return True


async def _refusals(
    cfg: Config, config_path: Path, erasure: SqlUnitErasure, erasing: Erasing,
) -> list[str]:
    reasons = []
    if not await erasure.may_erase():
        reasons.append("this database login does not own the tables; use the one that migrates")
    if await erasure.is_primary(erasing.unit):
        reasons.append("it is the primary unit")
    if places := await erasure.places_in(erasing.unit):
        reasons.append(f"{places} rooms or servers are still in it")
    if erasing.taken:
        reasons.append("since a run began, another unit was given a room or server of it")
    reasons += [f"the setting {name} names it"
                for name in await erasure.settings_naming(erasing.unit)]
    if cfg.policy_file.expanduser().exists():
        try:
            policy = load_policy(cfg.policy_file)
        except PolicyError:
            reasons.append("policy.toml is not valid, so nobody can say what it names")
        else:
            if erasing.unit in policy.units():
                reasons.append("policy.toml has the unit, or a room of it")
    wanted = {erasing.unit, *erasing.rooms, *erasing.chats, *erasing.guilds}
    for file in (config_path, cfg.identity_file, cfg.policy_file):
        path = file.expanduser()
        if path.exists():
            reasons += [f"{file.name} names it or a room of it at {where}"
                        for where in _naming(tomllib.loads(path.read_text("utf-8")), wanted)]
    return reasons


def _naming(value: object, wanted: set[str], at: str = "") -> Iterator[str]:
    """Where a settings file has one of these as a value, or as the name of a unit's table."""
    if isinstance(value, Mapping):
        for name, inner in value.items():
            here = f"{at}.{name}" if at else str(name)
            if at == "units" and name in wanted:
                yield here
            yield from _naming(inner, wanted, here)
    elif isinstance(value, list):
        for number, inner in enumerate(value, 1):
            yield from _naming(inner, wanted, f"{at}[{number}]")
    elif isinstance(value, str) and value in wanted:
        yield at


async def _blobs(cfg: Config) -> BlobStore | None:
    """The store in use, or `StartupError`: from another one a file would only seem to be gone."""
    if not cfg.media.enabled:
        return None
    cipher, rustfs = media_cipher(cfg), cfg.media.rustfs
    if not rustfs.enabled:
        return FilesystemBlobStore(cfg.store.data_dir / "media", cipher=cipher)
    s3 = files_client(cfg)
    await asyncio.to_thread(
        check_bucket, s3, bucket=rustfs.bucket, region=rustfs.region or "its store")
    return RustfsBlobStore(s3_client=s3, bucket=rustfs.bucket, cipher=cipher)


@dataclass(frozen=True, slots=True)
class _Queue:
    """Where bridges leave what arrives: the client, and a stream for each platform."""

    client: aioredis.Redis
    streams: tuple[str, ...]

    async def held(self, rooms: Collection[str]) -> int:
        return await held_of_rooms(self.client, self.streams, rooms)

    async def forget(self, rooms: Collection[str]) -> int:
        return await forget_rooms(self.client, self.streams, rooms)


def _queue(cfg: Config) -> _Queue | None:
    """None where bridges hand what arrives to Nora itself."""
    url = cfg.credentials.get(cfg.bridges.redis_url_env, "")
    return _Queue(aioredis.from_url(url), tuple(
        stream_name(platform, getattr(cfg.platforms, platform).account_key)
        for platform in type(cfg.platforms).model_fields)) if url else None
