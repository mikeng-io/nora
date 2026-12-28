"""A client that stops reading a file is let go; one that is slow but moves gets it whole."""

from __future__ import annotations

import asyncio
import hashlib
import socket
import sys
from datetime import UTC, datetime

import pytest
from aiohttp import web

from nora.domain.api import (
    Caller,
    CallerKind,
    ContractName,
    Read,
    ReadOutcome,
    Scope,
    ScopeKind,
)
from nora.domain.blobs import HeldBlob
from nora.web.v1 import BlobPayload, BlobRoute, blobs, build_door

SONG = hashlib.shake_256(b"song").digest(24_000_000)


async def _song(_caller: Caller, _key: str) -> Read[BlobPayload]:
    return Read(outcome=ReadOutcome.OK, payload=BlobPayload("audio/mp4", HeldBlob(SONG, "0" * 64)),
                observed_at=datetime.now(UTC), source="test", scope=Scope(kind=ScopeKind.SELF))


async def _asking(port: int) -> socket.socket:
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 64 * 1024)
    sock.setblocking(False)
    loop = asyncio.get_running_loop()
    await loop.sock_connect(sock, ("127.0.0.1", port))
    await loop.sock_sendall(sock, b"GET /v1/music/blobs/song HTTP/1.1\r\nHost: door\r\n\r\n")
    return sock


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux ends a connection nobody reads")
async def test_a_client_that_stops_is_let_go_and_a_slow_one_is_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(blobs, "STALLED_SECONDS", 8.0)  # this process may stand still too
    route = BlobRoute(contract=ContractName.MUSIC, stable_name="songs",
                      callers=frozenset({CallerKind.PERSON}), media_types=("audio/mp4",),
                      handler=_song)
    runner = web.AppRunner(build_door(
        routes=(), blobs=(route,), record=lambda *_: None, trace_id=lambda: None,
        identify=lambda _auth: Caller(kind=CallerKind.PERSON, person_id="mei")))
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    loop, port = asyncio.get_running_loop(), runner.addresses[0][1]
    stops, moves = await _asking(port), await _asking(port)
    got, turns, let_go = bytearray(), 0, 0
    try:
        async with asyncio.timeout(120):  # a guard against a hang, not a bar
            while not let_go or turns < 2 * let_go:
                got += await loop.sock_recv(moves, 16 * 1024)
                turns += 1
                await asyncio.sleep(0.05)
                if not let_go and turns > 1 and len(runner.server.connections) == 1:
                    let_go = turns
            assert len(got) < len(SONG), "the slow client was still taking it"
            while len(got.partition(b"\r\n\r\n")[2]) < len(SONG):
                part = await loop.sock_recv(moves, 1 << 20)
                assert part, "the slow client was cut off"
                got += part
    finally:
        stops.close()
        moves.close()
        await runner.cleanup()

    assert got.partition(b"\r\n\r\n")[2] == SONG
