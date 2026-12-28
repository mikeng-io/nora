"""`nora units erase`: remove a unit for good, with everything held of it. It runs beside Nora, at
the host alone: no page, tool or operation of hers can start it."""

from __future__ import annotations

import argparse
import asyncio
import os
import signal
import tomllib
from collections.abc import Callable, Collection, Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import redis.asyncio as aioredis
from redis.exceptions import AuthenticationError, RedisError
from sqlalchemy.exc import DBAPIError

from nora.app.file_store import check_bucket, files_client, media_cipher
from nora.app.startup import StartupError
from nora.config import Config
from nora.domain.computer import computer_unit_scope
from nora.domain.ports import BlobStore
from nora.infra.blobs import FilesystemBlobStore, RustfsBlobStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.unit_erasure import ErasingElsewhereError, SqlUnitErasure
from nora.infra.sql.unit_places import Erasing, arrivals_of, naming
from nora.infra.sql.unit_tables import MADE
from nora.platform.bridge.queue import forget_unit, held_of_unit, may_forget, stream_name
from nora.policy import PolicyError, bound_in, load_policy

#: A file that somebody sends again just now keeps its bytes.
PUT_GRACE_SECONDS = 3600.0
#: The password of the one Redis user that may delete arrivals. No process of hers is given it.
ERASER_ENV = "NORA_REDIS_ERASER_PASSWORD"
_ERASER = "nq-eraser"
_GO_ON = "what went stays gone, run it again to go on"
_NOTHING_WENT = "this run erased nothing"


class _RefusedError(Exception):
    """Why nothing may be erased, a sentence for each reason."""

    def __init__(self, *reasons: str) -> None:
        super().__init__(*reasons)
        self.reasons = reasons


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
        "start Nora again, make a backup and try it on a restored copy. A run that was stopped "
        "goes on when it is repeated.")
    erasing.add_argument("key", help="the unit's key, as the settings wrote it")
    erasing.add_argument("--yes", action="store_true",
                         help="erase; it asks for the key once more. What is gone is gone")
    erasing.set_defaults(func=erase)


async def run_erase(
    cfg: Config, url: str, config_path: Path, unit: str, *, yes: bool,
    asked: Callable[[str], str] = input,
) -> int:
    engine = create_sql_engine(url)
    begun = False
    queue: _Queue | None = None
    try:
        erasure = SqlUnitErasure(engine, bound_in, _text_of(cfg.policy_file))
        blobs, queue = await _blobs(cfg), _queue(cfg)
        if queue is not None:
            await queue.sign_in()
        erasing = await erasure.names_of(unit)
        if not await _tell(erasure, erasing, blobs, queue):
            return 0
        if reasons := await _refusals(cfg, config_path, erasure, erasing, queue):
            raise _RefusedError(*reasons)
        if not yes:
            print("nothing erased; give --yes to erase")
            return 0
        if _typed(asked) != unit:
            print("that is another key; nothing erased")
            return 1
        async with erasure.run_alone():
            # Another run may have finished while the key was typed, and a room may have come back.
            erasing = await erasure.names_of(unit)
            if not erasing.begun and not await erasure.count(erasing):
                print(f"nothing is held of {unit} any more")
                return 0
            if reasons := await _refusals(cfg, config_path, erasure, erasing, queue):
                raise _RefusedError(*reasons)
            begun = True
            return await _erase(erasure, erasing, blobs, queue)
    except _RefusedError as exc:
        for reason in exc.reasons:
            print(f"refused: {reason}")
        print("nothing erased")
    except StartupError as exc:
        print(f"refused, nothing erased: {exc}")
    except ErasingElsewhereError:
        print("refused: another run is erasing a unit now")
    except DBAPIError as exc:
        print(f"the database stopped a step ({type(exc.orig).__name__}); "
              f"{_GO_ON if begun else _NOTHING_WENT}")
    except RedisError as exc:
        print(f"the queue of what arrives does not answer ({type(exc).__name__}); "
              f"{_GO_ON if begun else _NOTHING_WENT}")
    except asyncio.CancelledError:
        print(f"\nstopped; {_GO_ON}" if begun else "\nstopped; nothing erased")
        return 130
    finally:
        if queue is not None:
            await queue.client.aclose()
        await engine.dispose()
    return 1


def _typed(asked: Callable[[str], str]) -> str:
    # The loop's own way to take Ctrl+C would wait for the answer first.
    before = signal.getsignal(signal.SIGINT)
    with suppress(ValueError):  # not the main thread
        signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        return asked("Type the unit's key once more: ")
    except (KeyboardInterrupt, EOFError):
        print()
        return ""
    finally:
        with suppress(ValueError):
            signal.signal(signal.SIGINT, before)


async def _erase(
    erasure: SqlUnitErasure, erasing: Erasing, blobs: BlobStore | None,
    queue: _Queue | None,
) -> int:
    erasing = await erasure.begin(erasing)
    gone: dict[str, int] = {}

    def told(table: str, rows: int) -> None:
        if table not in gone and gone:
            print(f"  {(last := next(reversed(gone)))}: {gone[last]}", flush=True)
        gone[table] = gone.pop(table, 0) + rows

    await erasure.loosen(erasing, told)
    # What waits there would be written as new rows.
    if queue is not None:
        print(f"queue: {await queue.forget(erasing)} arrivals")
    await erasure.quicken()
    settled = await erasure.erase_rows(erasing, told)
    alone = await erasure.files_alone(erasing)
    await erasure.drop_made(alone, erasing)
    kept = await _delete_bytes(alone, len(erasing.hashes) - len(alone), blobs)
    left = await erasure.count(erasing)
    waiting, unsure_waiting = (0, 0) if queue is None else await queue.held(erasing)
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
    unsure = await erasure.unclear(erasing)
    if unsure_waiting:
        unsure["the queue"] = unsure_waiting
    rows = await erasure.finish(erasing, f"erase_unit:{uuid4()}", _untold(unsure, erasing.echoes))
    print(f"erased: {rows} rows and earlier versions, and what the database kept with them")
    if unsure or erasing.echoes:
        _tell_what_stays(unsure, erasing.echoes)
        print("all that is certain to be the unit's is gone; the above is not")
    else:
        print("nothing of the unit is left in the database")
    return 0


async def _delete_bytes(alone: Collection[str], others: int, blobs: BlobStore | None) -> int:
    """Delete the files nobody else's row names, and tell how many of them are still there."""
    done: list[str] = []
    if blobs is None:
        if alone:
            print("no file store is set up here, so the unit's files stay")
        return len(alone)
    try:
        for key in sorted(alone):
            done.append(await blobs.delete(key=key, idle_seconds=PUT_GRACE_SECONDS))
    except Exception as exc:  # noqa: BLE001 — each store fails in its own words, which may name one
        print(f"the file store stopped at one of them ({type(exc).__name__})")
    print(f"files: {done.count('deleted')} deleted, {others} kept because something else names "
          "them")
    return len(alone) - len(done) + done.count("kept")


def _untold(unsure: Mapping[str, int], echoes: Mapping[str, int]) -> dict[str, int]:
    return {name: unsure.get(name, 0) + echoes.get(name, 0) for name in {**unsure, **echoes}}


def _tell_what_stays(unsure: Mapping[str, int], echoes: Mapping[str, int]) -> None:
    """Name what an erasing leaves although it may hold something of the unit."""
    if unsure:
        print("stays, because nobody can tell whether it is the unit's or another's:")
        for table, rows in sorted(unsure.items()):
            print(f"  {table}: {rows}")
    if echoes:
        print("stays, for it is another unit's or everybody's, and may repeat what was said here:")
        for table, rows in sorted(echoes.items()):
            print(f"  {table}: {rows}")


async def _tell(
    erasure: SqlUnitErasure, erasing: Erasing, blobs: BlobStore | None,
    queue: _Queue | None,
) -> bool:
    """Say what is held and what stays; False when there is nothing to erase."""
    held = await erasure.count(erasing)
    if not held and not erasing.begun:
        print(f"nothing is held of {erasing.unit}")
        if stayed := await erasure.erased_before(erasing.unit):
            print("when it was erased, this stayed: nobody could tell it from others', or it was "
                  "another's and may repeat what was said here:")
            for table, rows in sorted(stayed.items()):
                print(f"  {table}: {rows}")
        return False
    rows = sum(rows for table, (rows, _) in held.items() if table not in MADE)
    versions = sum(versions for _, versions in held.values())
    if erasing.begun:
        print("an erasing of it was begun and has not ended; this is what is left:")
    print(f"held of {erasing.unit}: {rows} rows and {versions} earlier versions "
          f"in {len(held)} tables, and what the database keeps with them")
    for table, (here, before) in sorted(held.items(), key=lambda one: -sum(one[1])):
        print(f"  {table}: {here}" + (f" (and {before} earlier versions)" if before else ""))
    own, size, shared = await erasure.files_held(erasing)
    where = "" if blobs is not None else ", but no file store is set up here"
    print(f"files: {own} of its own, at least {size} bytes{where}; "
          f"{shared} that others have too, which stay")
    unsure = await erasure.unclear(erasing)
    if queue is not None:
        arrivals, unsure_waiting = await queue.held(erasing)
        print(f"queue: {arrivals} arrivals of its rooms")
        if unsure_waiting:
            unsure["the queue"] = unsure_waiting
    if places := len(erasing.shared):
        print(f"rooms and servers that another unit had too: {places}; there a row goes only when "
              "it says this unit or was written while this unit had the place")
    _tell_what_stays(unsure, (await erasure.with_echoes(erasing)).echoes)
    if cited := await erasure.cited_elsewhere(erasing):
        print(f"stays: {cited} things other units know that were also said in its rooms")
    print("stays: what a person is by themselves, that calls were made and what they cost, and "
          "that somebody changed something, without what")
    scope = computer_unit_scope(erasing.unit)
    print(f"not reached: its computer, if it had one (nora-computer-{scope[:12]}, scope {scope}), "
          "the bridges' journals, traces, providers' logs, backups and the chat itself; see the "
          "operations guide")
    return True


async def _refusals(
    cfg: Config, config_path: Path, erasure: SqlUnitErasure, erasing: Erasing,
    queue: _Queue | None,
) -> list[str]:
    reasons = []
    if not await erasure.may_erase():
        reasons.append("this database login does not own the tables; use the one that migrates")
    if await erasure.is_primary(erasing.unit):
        reasons.append("it is the primary unit")
    if queue is not None and not await queue.may_forget():
        reasons.append(
            "this login may not delete arrivals from the queue. `nora instance eraser on` makes "
            f"one that may; give its password to this command as {ERASER_ENV}")
    if erasing.split:
        reasons.append(
            f"another unit has or had a room in the same Discord server ({', '.join(erasing.split)}"
            "). What belongs to a server says no unit, so nobody can tell whose it is, and this "
            "command erases neither of the two")
    if places := await erasure.places_in(erasing.unit):
        # Imported once, the registry goes on having a room that only the file has lost.
        reasons.append(f"{places} rooms or servers are still in it in the database. Where "
                       "policy.toml has the groups, start Nora again after taking them out "
                       "there. After an import remove them in the web app: Manage, the group, "
                       "each room and server")
    if erasing.taken:
        reasons.append("since a run began, another unit was given a room or server of it")
    if erasing.in_force:
        reasons.append("Nora still runs with a policy.toml that has it; start her again first")
    if cfg.policy_file.expanduser().exists():
        try:
            policy = load_policy(cfg.policy_file)
        except PolicyError:
            reasons.append("policy.toml is not valid, so nobody can say which units it has")
        else:
            if erasing.unit in policy.units():
                reasons.append("policy.toml has the unit, or a room of it")
    wanted = {erasing.unit, *erasing.rooms, *erasing.chats, *erasing.guilds}
    for file in (config_path, cfg.identity_file, cfg.policy_file):
        path = file.expanduser()
        if path.exists():
            try:
                said = tomllib.loads(path.read_text("utf-8"))
            except ValueError:
                reasons.append(f"{file.name} cannot be read, so nobody can say what it names")
                continue
            reasons += [f"{file.name} names it or a room of it at {where}"
                        for where in naming(said, wanted)]
    return reasons


def _text_of(file: Path) -> str:
    path = file.expanduser()
    return path.read_text("utf-8") if path.exists() else ""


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

    async def sign_in(self) -> None:
        """Raise `_RefusedError` with the reason when the queue takes this login not at all."""
        try:
            await self.client.ping()
        except AuthenticationError:
            raise _RefusedError(
                f"the queue does not take the password in {ERASER_ENV}; `nora instance eraser on` "
                "gives a new one"
                if os.environ.get(ERASER_ENV) else
                "the queue does not take the login of Nora's own settings") from None

    async def may_forget(self) -> bool:
        return await may_forget(self.client, self.streams)

    async def held(self, erasing: Erasing) -> tuple[int, int]:
        return await held_of_unit(self.client, self.streams, arrivals_of(erasing))

    async def forget(self, erasing: Erasing) -> int:
        return await forget_unit(self.client, self.streams, arrivals_of(erasing))


def _queue(cfg: Config) -> _Queue | None:
    """None where bridges hand what arrives to Nora itself."""
    url, password = cfg.credentials.get(cfg.bridges.redis_url_env, ""), os.environ.get(
        ERASER_ENV)
    if url and password:
        server = urlsplit(url)
        url = server._replace(
            netloc=f"{_ERASER}:{password}@{server.netloc.rpartition('@')[2]}").geturl()
    return _Queue(aioredis.from_url(url), tuple(
        stream_name(platform, getattr(cfg.platforms, platform).account_key)
        for platform in type(cfg.platforms).model_fields)) if url else None
