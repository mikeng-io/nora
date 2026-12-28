"""`nora bridges only-copies`: before a bridge clears for the first time, count by age what only its
folder holds. It names nothing, shows no words and changes nothing."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import time
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any

from nora.app.file_store import files_client, media_cipher
from nora.config import Config
from nora.domain.media import HANDLE_CHARS, handles_at_the_end, sniff_media_type
from nora.infra.blobs.filesystem import FilesystemBlobStore
from nora.infra.blobs.rustfs import RustfsBlobStore
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.engine import create_readonly_sql_engine
from nora.ingest.exif import strip_exif
from nora.platform.bridge.envelope import canonical_digest
from nora.platform.bridged import bridge_platforms

_DAY = 24 * 3600.0
#: What is younger than the first of these stays with the bridge whatever happens.
_AGES = ((7.0, "under 7 days"), (30.0, "7 to 30 days"), (90.0, "30 to 90 days"))
_OLDEST = "over 90 days"

#: Where each bridge keeps files, under the state directory. Telegram's keeps none.
_FOLDERS: Mapping[str, tuple[str, ...]] = MappingProxyType({
    "signal": ("bridge/signal/attachments", "signal-cli/attachments"),
    "discord": ("bridge/discord/attachments",),
    "whatsapp": ("bridge/whatsapp/journal/attachments",),
    "instagram": ("bridge/instagram/journal/attachments",),
    "telegram": (),
})

#: Whether Nora's store holds the file with this digest. It raises when that cannot be told.
Has = Callable[[str], Awaitable[bool]]


#: How many, with their bytes, by age.
Ages = dict[str, list[int]]


def _add(ages: Ages, at: float, now: float, size: int) -> None:
    days = (now - at) / _DAY
    held = ages.setdefault(
        next((name for most, name in _AGES if days < most), _OLDEST), [0, 0])
    held[0] += 1
    held[1] += size


@dataclass
class Files:
    """Of the files in one bridge's folders: which Nora has, and which only the bridge."""

    hers: int = 0
    # Nora has it in other bytes, as the message it came with says.
    changed: int = 0
    # Only here: an arrival names it, or nothing does.
    lost: Ages = field(default_factory=dict)
    unplaced: Ages = field(default_factory=dict)
    # Arrived, and neither here nor with her.
    nowhere: int = 0
    unread: int = 0


@dataclass
class Messages:
    hers: int = 0
    lost: Ages = field(default_factory=dict)
    unread: int = 0


@dataclass
class _File:
    at: float
    size: int
    names: set[str]
    # Nora takes a picture's metadata off before she stores it.
    stripped: str


@dataclass(frozen=True)
class Slot:
    """An attachment of an arrival: every name its bridge gave it, and the beginning of the digest
    Nora stored it under, empty where she did not."""

    names: frozenset[str]
    handle: str


def slots_of(
    media: list[dict[str, Any]], beside: list[dict[str, Any]], words: str,
) -> Iterable[Slot]:
    """The attachments of one arrival. A bridge named its own file in the message, beside it or in
    both, and Instagram's once under another name than the one Nora asked for."""
    together = len(beside) == len(media)
    handles = handles_at_the_end(words, len(media)) or ("",) * len(media)
    for at, one in enumerate(media):
        yield Slot(_names(one, *(beside[at:at + 1] if together else ())), handles[at])
    if not together:
        yield from (Slot(_names(one), "") for one in beside)


def _names(*said: dict[str, Any]) -> frozenset[str]:
    return frozenset(
        str(one[name]) for one in said for name in ("platform_id", "attachment_key", "key")
        if one.get(name))


def _files_in(folders: Iterable[Path]) -> tuple[dict[str, _File], int]:
    """The files by their digest, and how many could not be read."""
    found: dict[str, _File] = {}
    unread = 0
    for path in (path for folder in folders for path in folder.iterdir()):
        # Instagram's bridge keeps a note beside each file.
        noted = path.suffix == ".json" and path.with_suffix(".bin").exists()
        if noted or path.is_symlink() or not path.is_file():
            continue
        try:
            at, data = path.stat().st_mtime, path.read_bytes()
        except FileNotFoundError:
            continue
        except OSError:
            unread += 1
            continue
        digest = stripped = hashlib.sha256(data).hexdigest()
        if (kind := sniff_media_type(data)).startswith("image/"):
            stripped = hashlib.sha256(strip_exif(data, kind)).hexdigest()
        held = found.setdefault(digest, _File(at, len(data), set(), stripped))
        held.at = max(held.at, at)
        held.names.add(path.name.removesuffix(".bin"))
    return found, unread


async def count_files(
    folders: Iterable[Path], *, slots: Collection[Slot], noted: Collection[str], has: Has,
    now: float,
) -> Files:
    """Every file is looked for in Nora's store by its bytes, and only then by what an arrival says
    of it; one that nothing tells of is counted as such, never left out."""
    held, unread = await asyncio.to_thread(_files_in, folders)
    handles: dict[str, set[str]] = {}
    for slot in slots:
        for name in slot.names:
            handles.setdefault(name, set()).add(slot.handle)
    digests: dict[str, list[str]] = {}
    for digest in noted:
        digests.setdefault(digest[:HANDLE_CHARS], []).append(digest)

    async def stored(names: Iterable[str]) -> bool:
        for handle in {one for name in names for one in handles.get(name, ()) if one}:
            for digest in digests.get(handle, ()):
                if await has(digest):
                    return True
        return False

    found = Files(unread=unread)
    for digest, one in held.items():
        if await has(digest) or (one.stripped != digest and await has(one.stripped)):
            found.hers += 1
        elif await stored(one.names):
            found.changed += 1
        else:
            _add(found.lost if one.names & handles.keys() else found.unplaced,
                 one.at, now, one.size)
    here = {name for one in held.values() for name in one.names}
    for names in {slot.names for slot in slots if not slot.handle}:
        found.nowhere += not names & here and not await stored(names)
    return found


def count_messages(journal: Path, *, known: Collection[str], now: float) -> Messages:
    """The journal's arrivals, and which of them Nora has no record of. All bridges write one line
    for each record, its length and its checksum before it."""
    found, seen = Messages(), set[str]()
    for line in journal.read_bytes().split(b"\n")[:-1]:
        try:
            envelope = json.loads(line.split(b" ", 2)[2]).get("envelope")
            if envelope is None:
                continue
            digest = canonical_digest(str(envelope["source_key"]))
            at = float(envelope["received_ms"]) / 1000
        except (ValueError, IndexError, KeyError, TypeError, AttributeError):
            found.unread += 1
            continue
        if digest in seen:
            continue
        seen.add(digest)
        if digest in known:
            found.hers += 1
        else:
            _add(found.lost, at, now, len(line))
    return found


def _by_age(ages: Ages) -> str:
    if not ages:
        return "0"
    names = [*(name for _, name in _AGES), _OLDEST]
    return f"{sum(count for count, _ in ages.values())} (" + ", ".join(
        f"{name}: {ages[name][0]}, {ages[name][1] / 1e6:.1f} MB"
        for name in names if name in ages) + ")"


async def tell(cfg: Config, url: str, state: Path) -> int:
    engine = create_readonly_sql_engine(url)
    whole, now = True, time.time()
    async with AsyncExitStack() as opened:
        opened.push_async_callback(engine.dispose)
        has = _her_store(cfg, opened)
        store = SqlBridgeStore(engine)
        arrivals, noted = await store.arrivals_with_files(), await store.stored_files()
        known, enabled = await store.arrivals(), bridge_platforms(cfg.platforms)
        for platform, places in _FOLDERS.items():
            journal = state / "bridge" / platform / "journal" / f"{platform}.jsonl"
            folders = [state / place for place in places]
            missing = [path for path in (journal, *folders) if not path.exists()]
            if missing and platform in enabled:
                whole = False
                print(f"{platform}: NOT COUNTED WHOLE, {len(missing)} of its places are not there")
            if any(folder.exists() for folder in folders):
                files = await count_files(
                    [folder for folder in folders if folder.exists()], noted=noted, has=has,
                    now=now, slots=[
                        slot for name, media, beside, words in arrivals if name == platform
                        for slot in slots_of(media, beside, words)])
                print(f"{platform}, files only its bridge has:\n"
                      f"  arrived, and Nora could not store them: {_by_age(files.lost)}\n"
                      f"  can't be placed: {_by_age(files.unplaced)}\n"
                      f"  Nora has {files.hers} others, and {files.changed} in other bytes; "
                      f"{files.nowhere} that arrived are nowhere")
                whole = whole and not files.unread
                if files.unread:
                    print(f"  {files.unread} COULD NOT BE READ")
            if journal.exists():
                messages = await asyncio.to_thread(
                    count_messages, journal, now=now,
                    known={digest for name, digest in known if name == platform})
                print(f"{platform}, messages only its bridge has: {_by_age(messages.lost)}\n"
                      f"  Nora has a record of {messages.hers} others")
                whole = whole and not messages.unread
                if messages.unread:
                    print(f"  {messages.unread} lines COULD NOT BE READ")
    return 0 if whole else 1


def _her_store(cfg: Config, opened: AsyncExitStack[bool | None]) -> Has:
    """Files lie in the object store and, from before it or while it was away, in her folder."""
    cipher, rustfs = media_cipher(cfg), cfg.media.rustfs
    stores: list[FilesystemBlobStore | RustfsBlobStore] = [
        FilesystemBlobStore(cfg.store.data_dir / "media", cipher=cipher)]
    if rustfs.enabled:
        client = files_client(cfg)
        opened.callback(client.close)
        stores.append(RustfsBlobStore(s3_client=client, bucket=rustfs.bucket, cipher=cipher))

    async def has(sha256: str) -> bool:
        for store in stores:
            if await store.has(key=sha256):
                return True
        return False
    return has


def add_bridges_subcommand(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
    parent: argparse.ArgumentParser,
    config: Callable[[argparse.Namespace], Config], database_url: Callable[[Config], str],
) -> None:
    async def run(args: argparse.Namespace) -> int:
        cfg = config(args)
        return await tell(cfg, database_url(cfg), Path(args.state))

    verbs = commands.add_parser(
        "bridges", help="what the platforms' bridges hold (operator only)",
    ).add_subparsers(dest="bridges_command", required=True)
    counting = verbs.add_parser(
        "only-copies", parents=[parent],
        help="count by platform and age what only a bridge's folder still holds, before you "
             "allow its first clearing; reads only")
    counting.add_argument("--state", default="/app/state", help="the state directory")
    counting.set_defaults(func=run)
