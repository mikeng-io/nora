"""A port number to hand to something that binds it later: a container, a child process, a URL.

A port that the kernel picks and the test closes again can be given to anybody in between, and
Docker takes its own ports from the same range. These lie below that range on Linux and macOS,
and a locked file keeps each one from every other test process on the machine.
"""

from __future__ import annotations

import fcntl
import os
import socket
import tempfile
from pathlib import Path
from typing import IO

_PORTS = range(20_000, 30_000)
_held: list[IO[str]] = []  # A lock ends with its file, so with this process.


def lease_port() -> int:
    """A port nothing listens on, this process's own until it ends."""
    folder = Path(tempfile.gettempdir()) / f"nora-test-ports-{os.getuid()}"
    folder.mkdir(exist_ok=True)
    for port in _PORTS:
        lock = (folder / str(port)).open("w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # Each by itself: macOS lets one stand beside a listener on the other.
            for address in ("127.0.0.1", "0.0.0.0"):
                with socket.socket() as probe:
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    probe.bind((address, port))
        except OSError:  # Another process holds it, or a program outside the tests uses it.
            lock.close()
            continue
        _held.append(lock)
        return port
    raise RuntimeError("no free port for a test")
