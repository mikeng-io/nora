"""Read changed paths and source blobs from Git."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path


def git(root: Path, *args: str, no_match: bool = False) -> bytes:
    result = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=root,
        capture_output=True,
    )
    if result.returncode and not (no_match and result.returncode == 1):
        detail = result.stderr.decode(errors="replace").strip()
        raise ValueError(detail or f"git {args[0]} exited {result.returncode}")
    return result.stdout


@dataclass(frozen=True)
class Change:
    status: str
    before: str | None
    after: str | None
    after_mode: str


def changed_files(root: Path, base: str | None) -> list[Change]:
    """Read the index against HEAD, or HEAD against an explicit base."""
    compared = ("--cached",) if base is None else (base, "HEAD")
    raw = git(root, "diff", "--raw", "-z", "--no-renames", "-M100%", *compared, "--")
    fields = iter(raw.split(b"\0"))
    changes = []
    for header in fields:
        if not header:
            break
        _, mode, _, _, status = header.decode("ascii").split()
        path = os.fsdecode(next(fields))
        before = path if status != "A" else None
        after = os.fsdecode(next(fields)) if status[0] in "CR" else path
        changes.append(Change(status[0], before, after if status != "D" else None, mode))
    return changes


def blob(root: Path, revision: str | None, path: str) -> bytes:
    return git(root, "cat-file", "blob", f"{revision or ''}:{path}")


class BlobReader:
    """Read Git blobs over a single NUL-delimited batch connection."""

    def __init__(self, root: Path):
        self.root = root

    def __enter__(self) -> BlobReader:
        self.process = subprocess.Popen(
            ["git", "cat-file", "--batch", "-Z"],  # noqa: S607
            cwd=self.root,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        return self

    def __exit__(self, *_exc: object) -> None:
        self.process.__exit__(None, None, None)

    def get(self, revision: str | None, path: str) -> bytes | None:
        """Read a blob, or return None when the path is absent."""
        prefix = f"{revision}:" if revision else ":0:"
        request = os.fsencode(prefix + path)
        stdin, stdout = self.process.stdin, self.process.stdout
        if stdin is None or stdout is None:
            raise ValueError("Git blob connection has no pipes")
        stdin.write(request + b"\0")
        stdin.flush()
        header = bytearray()
        while (byte := stdout.read(1)) != b"\0":
            if not byte:
                raise ValueError("Git blob connection closed")
            header.extend(byte)
        if header == request + b" missing":
            return None
        _, kind, size = header.split()
        length = int(size)
        data = stdout.read(length)
        if len(data) != length or stdout.read(1) != b"\0":
            raise ValueError("Git returned an incomplete blob")
        return bytes(data) if kind == b"blob" else None

    def read(self, revision: str | None, path: str) -> bytes:
        data = self.get(revision, path)
        if data is None:
            raise ValueError(f"{revision or 'index'}:{path} is not a blob")
        return data
