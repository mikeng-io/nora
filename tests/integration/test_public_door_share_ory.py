"""Integration tests: what the public door inside a running Nora reaches of hers, and her file
reads through it, over her own composition, real Postgres and the pinned Ory stack. Generated
placeholders throughout."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import functools
import logging
import threading
import types
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import aiohttp
import boto3
import pytest
import sqlalchemy as sa
from botocore.client import BaseClient
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.app import door_share
from nora.app.door_share import FILE_READS
from nora.app.public_door_nora import NoraDoor, open_public_door
from nora.config_reload import LivePolicy
from nora.documents.app.media import encode_blob_key
from nora.infra.blobs.cipher import BlobCipher
from nora.infra.blobs.rustfs import RustfsBlobStore
from nora.infra.sql.documents import SqlDocumentStore
from nora.policy import Policy
from tests.integration.nora_door_world import GROUP, until
from tests.integration.public_door_world import ory, titled
from tests.integration.test_public_door_in_nora_ory import Nora, Opened, nora, sign_in

pytestmark = pytest.mark.integration

__all__ = ["nora", "ory"]


#: What a walk of the door's own objects never enters: values, what owns no pool or session, and
#: her policy, which the door reads with calls none of which is a coroutine (nor any of its
#: registry's), so none can wait on a connection: her own loops reload it and list Discord.
_OPAQUE = (str, bytes, int, float, bool, type(None), type, types.ModuleType,
           asyncio.AbstractEventLoop, logging.Logger, Policy, LivePolicy)


def _ungated(root: object, own: set[int]) -> list[str]:
    """Each path from `root` to a pool or session not the door's own that passes no gate."""
    found: list[str] = []
    seen: set[int] = set()
    stack: list[tuple[object, str]] = [(root, "door")]
    while stack:
        held, path = stack.pop()
        if id(held) in seen or id(held) in own or isinstance(held, _OPAQUE):
            continue
        seen.add(id(held))
        if isinstance(held, (AsyncEngine, sa.Engine, aiohttp.ClientSession, BaseClient,
                             RustfsBlobStore)):
            found.append(path)
        elif not _a_gate(held):
            stack.extend(_parts_of(held, path))
    return found


def _a_gate(held: object) -> bool:
    """One of the share's gates, which ends a path: a part it wraps, or a call it holds."""
    code = getattr(held, "__code__", None)
    return (type(held).__module__ == door_share.__name__
            or (code is not None and code.co_filename == door_share.__file__))


def _parts_of(held: object, path: str) -> list[tuple[object, str]]:
    if isinstance(held, dict):
        return [(value, f"{path}[{key!r}]") for key, value in held.items()]
    if isinstance(held, (list, tuple, set, frozenset)):
        return [(value, f"{path}[{n}]") for n, value in enumerate(held)]
    if isinstance(held, functools.partial):
        return [(held.func, path), *((arg, f"{path}()") for arg in held.args),
                *((value, f"{path}({key}=)") for key, value in held.keywords.items())]
    if isinstance(held, types.MethodType):
        return [(held.__self__, path), (held.__func__, path)]
    if isinstance(held, types.FunctionType):
        cells = []
        for name, cell in zip(held.__code__.co_freevars, held.__closure__ or (), strict=True):
            with contextlib.suppress(ValueError):  # a cell not yet filled
                cells.append((cell.cell_contents, f"{path}<{name}>"))
        return [*cells, *((value, f"{path}<default>") for value in held.__defaults__ or ()),
                *((value, f"{path}<{key}>") for key, value in (held.__kwdefaults__ or {}).items()),
                (getattr(held, "__wrapped__", None), path)]
    attributes = dict(vars(held)) if hasattr(held, "__dict__") else {}
    for kind in type(held).__mro__:
        for name in getattr(kind, "__slots__", ()):
            if hasattr(held, name):
                attributes[name] = getattr(held, name)
    return [(value, f"{path}.{name}") for name, value in attributes.items()]


async def test_every_route_operation_and_blob_reaches_her_through_the_share(
    nora: Opened,
) -> None:
    # Her media store over an S3 client that is never dialled.
    s3 = boto3.client("s3", endpoint_url="http://127.0.0.1:9", region_name="us-east-1",
                      aws_access_key_id="generated", aws_secret_access_key="generated")  # noqa: S106
    media = RustfsBlobStore(s3_client=s3, bucket="generated",
                            cipher=BlobCipher.from_base64("A" * 43 + "="))
    async with nora() as world, _door_over(world, media) as door:
        own = {id(door.engine), id(door.engine.sync_engine), id(door.parts.kratos_public.session)}
        ungated = _ungated(door.runner.app, own)
        # The walk found her, which a gate ends: the census is not empty by construction.
        reached = _ungated(door.parts.shared.managed, own), _ungated(media, own)
    assert ungated == [], "\n".join(ungated)
    assert all(reached)


@asynccontextmanager
async def _door_over(world: Nora, blobs: Any) -> AsyncIterator[NoraDoor]:
    """A second door of hers, on a port of its own, reading files from `blobs`."""
    deps = dataclasses.replace(world.app.deps, blobs=blobs)
    opened = await open_public_door(world.app.cfg, deps, driven=False)
    assert opened is not None
    try:
        yield opened
    finally:
        await opened.aclose()


PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


class _HeldFiles:
    """Her media store, whose reads each wait in a thread until released; it counts how many
    are in it at once. `FREE` is read at once, as her own reads are."""

    FREE = "f" * 64

    def __init__(self) -> None:
        self.release, self._lock = threading.Event(), threading.Lock()
        self.inside = self.most = 0

    async def get(self, *, key: str) -> bytes:
        return await asyncio.to_thread(self._read, key)

    def _read(self, key: str) -> bytes:
        if key == self.FREE:
            return PNG
        with self._lock:
            self.inside += 1
            self.most = max(self.most, self.inside)
        try:
            self.release.wait()
            return PNG
        finally:
            with self._lock:
                self.inside -= 1


@pytest.mark.parametrize("cancelled", [False, True])
async def test_file_reads_beyond_the_doors_permits_wait_then_are_unavailable(
    nora: Opened, cancelled: bool,
) -> None:
    files = _HeldFiles()
    async with nora() as world, _door_over(world, files) as door:
        token = await sign_in(world)
        sha = "b" * 64
        document = uuid.uuid4()
        await SqlDocumentStore(world.app.deps.audit._engine).create(
            document_id=document, platform=GROUP[0], conversation_id=GROUP[1],
            created_by=world.person.person_id,
            revision=dataclasses.replace(titled("Fixture"), media=(sha,)))
        path = f"http://127.0.0.1:{door.port}/v1/files/blobs/{encode_blob_key(document, sha)}"

        async def _read(n: int) -> int:
            ranged = {"Range": "bytes=0-1"} if n % 2 else {}
            async with world.http.get(path, headers={"Authorization": f"Bearer {token}",
                                                     **ranged}) as resp:
                await resp.read()
                return resp.status

        try:
            first = [asyncio.ensure_future(_read(n)) for n in range(FILE_READS)]

            async def _in_the_store() -> bool:
                return files.inside == FILE_READS

            await until(_in_the_store)
            if cancelled:
                for read in first:
                    read.cancel()
                await asyncio.gather(*first, return_exceptions=True)
            # Her own read goes on meanwhile.
            assert await files.get(key=files.FREE) == PNG
            rest = await asyncio.gather(*(_read(n) for n in range(4)))
            held = files.inside
        finally:
            files.release.set()
        done = [] if cancelled else await asyncio.gather(*first)
    assert (files.most, held) == (FILE_READS, FILE_READS)
    assert rest == [503] * 4
    assert sorted(done) == ([] if cancelled else [200, 206])

