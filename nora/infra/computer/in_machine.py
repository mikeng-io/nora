"""What runs INSIDE a rented machine, the less-trusted side: `code_interpreter.py` sends this file's
text with each request, and the answers are `computerd`'s. It imports nothing of Nora's. One machine
serves one scope and nobody else's files are there, so a path is checked for sense: the machine is
the boundary."""

import contextlib
import fnmatch
import hashlib
import heapq
import json
import os
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import IO, Any

#: Beside it, and never listed, lie the files that are on their way in or out.
WORKSPACE = "workspace"
MAX_READ_FILE_BYTES = 8 * 1024 * 1024
MAX_READ_CHARS = 200_000
MAX_LIST_ENTRIES = 1000
MAX_STATE_FILES = 50
#: AWS hands over what it takes for text with other line ends. With each byte there is in front, no
#: file is text.
NO_TEXT = bytes(range(256))
SKIPPED_DIRS = ("node_modules", "__pycache__")


class RefusedError(Exception):
    """Refused as asked: `denied`."""


class MissingError(Exception):
    """What was asked about is not there: `nothing_found`."""


def _place(raw: Any) -> Path:
    """The path in the workspace; none leads out of it or through a link."""
    if not isinstance(raw, str) or raw.startswith("/") or "\x00" in raw:
        raise RefusedError("path must be relative to the workspace")
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if not parts or ".." in parts:
        raise RefusedError("path escapes the workspace")
    place = Path(WORKSPACE).absolute()
    for part in parts:
        place = place / part
        if place.is_symlink():
            raise RefusedError("the path is a link; use computer_run to follow it")
    return place


def _held(raw: Any, cap: int) -> bytes:
    place = _place(raw)
    if not place.exists():
        raise MissingError("no such file")
    if not place.is_file():
        raise RefusedError("not a regular file")
    if (size := place.stat().st_size) > cap:
        raise RefusedError(f"file is {size} bytes, over the {cap} cap; "
                           "use computer_run with head, tail or grep")
    return place.read_bytes()


def _keep(raw: Any, data: bytes) -> dict[str, Any]:
    place = _place(raw)
    if place.is_dir():
        raise RefusedError("the path is a folder")
    before = hashlib.sha256(place.read_bytes()).hexdigest() if place.is_file() else None
    try:
        place.parent.mkdir(parents=True, exist_ok=True)
    except (FileExistsError, NotADirectoryError):
        raise RefusedError("a path component is not a directory") from None
    with tempfile.NamedTemporaryFile(dir=place.parent, prefix=".", delete=False) as made:
        made.write(data)
    os.chmod(made.name, 0o644)
    os.replace(made.name, place)
    return {"status": "ok", "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            "previous_sha256": before}


def place(asked: dict[str, Any]) -> dict[str, Any]:
    """Put what AWS wrote beside the workspace where it was meant to go."""
    arrived = Path(asked["arrived"])
    try:
        return _keep(asked.get("path"), arrived.read_bytes())
    finally:
        arrived.unlink()


def fetch(asked: dict[str, Any]) -> dict[str, Any]:
    """What the file holds, by size and digest, and where a copy lies whose bytes AWS hands over."""
    data = _held(asked.get("path"), asked["max_bytes"])
    digest = hashlib.sha256(data).hexdigest()
    with tempfile.NamedTemporaryFile(dir=".", prefix="leaving-", delete=False) as copy:
        copy.write(NO_TEXT + data)
    os.chmod(copy.name, 0o644)
    return {"status": "ok", "size": len(data), "sha256": digest, "at": Path(copy.name).name}


def read(asked: dict[str, Any]) -> dict[str, Any]:
    data = _held(asked.get("path"), MAX_READ_FILE_BYTES)
    known = {"status": "ok", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return {**known, "binary": True, "content": ""}
    asked_for = asked.get("limit") or 0
    limit = min(asked_for if asked_for > 0 else MAX_READ_CHARS, MAX_READ_CHARS)
    lines = text.splitlines(keepends=True)
    chosen = "".join(lines[max(asked.get("offset") or 0, 0):])
    return {**known, "content": chosen[:limit], "truncated": len(chosen) > limit,
            "lines_total": len(lines)}


def edit(asked: dict[str, Any]) -> dict[str, Any]:
    old, new = asked.get("old"), asked.get("new")
    if not isinstance(old, str) or not old or not isinstance(new, str):
        raise RefusedError("old must be a non-empty string, new a string")
    text = _held(asked.get("path"), MAX_READ_FILE_BYTES).decode("utf-8")
    if (count := text.count(old)) == 0:
        raise MissingError("old text not found in the file")
    if count > 1:
        raise RefusedError(f"old text matches {count} places; make it unique")
    return _keep(asked["path"], text.replace(old, new, 1).encode())


def _walk(skipped: tuple[str, ...]) -> Iterator[tuple[str, str, os.stat_result]]:
    """Each file under the workspace: its path there, its name and what it is, no link followed."""
    base = Path(WORKSPACE).absolute()
    for folder, dirs, names in os.walk(base):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in skipped)
        for name in sorted(names):
            with contextlib.suppress(OSError):
                file = Path(folder) / name
                yield str(file.relative_to(base)), name, file.lstat()


def files(asked: dict[str, Any]) -> dict[str, Any]:
    pattern = asked.get("pattern") or "*"
    short = pattern.removeprefix("**/")
    found = [{"path": path, "size": info.st_size} for path, name, info in _walk(())
             if any(fnmatch.fnmatch(path, each) or fnmatch.fnmatch(name, each)
                    for each in (pattern, short))]
    return {"status": "ok" if found else "nothing_found", "entries": found[:MAX_LIST_ENTRIES],
            "truncated": len(found) > MAX_LIST_ENTRIES}


def state(_: dict[str, Any]) -> dict[str, Any]:
    newest = heapq.nlargest(MAX_STATE_FILES, (
        (info.st_mtime, path, info.st_size) for path, name, info in _walk(SKIPPED_DIRS)
        if not name.startswith(".")))
    why = "this computer ends with the work it was opened for and has no lasting terminals"
    return {"status": "ok", "tmux_reason": why, "processes_reason": why,
            "files": [{"path": path, "size": size, "mtime": at} for at, path, size in newest]}


def _bounded(printed: IO[bytes], limit: int) -> tuple[str, bool]:
    """The first three quarters and the last quarter of `limit`, and how much is missing between."""
    size = printed.seek(0, os.SEEK_END)
    printed.seek(0)
    if size <= limit:
        return printed.read().decode("utf-8", errors="replace"), False
    first = limit * 3 // 4
    head = printed.read(first).decode("utf-8", errors="replace")
    printed.seek(size - (limit - first))
    tail = printed.read().decode("utf-8", errors="replace")
    return f"{head}\n…[{size - limit} bytes omitted]…\n{tail}", True


def run(asked: dict[str, Any]) -> dict[str, Any]:
    command, timeout = asked.get("command"), asked["timeout_s"]
    if not isinstance(command, str) or not command.strip():
        raise RefusedError("command must be a non-empty string")
    began, timed_out = time.monotonic(), False
    # Files, not pipes: a child left in the background cannot hold up the answer.
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        ran = subprocess.Popen(  # noqa: S603 — what the computer is for, on that machine alone
            ["bash", "-c", command], cwd=WORKSPACE, stdin=subprocess.DEVNULL,  # noqa: S607
            stdout=out, stderr=err, start_new_session=True)
        try:
            ran.wait(timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            with contextlib.suppress(ProcessLookupError):
                os.killpg(ran.pid, signal.SIGKILL)
            ran.wait()
        stdout, out_cut = _bounded(out, asked["max_output_chars"])
        stderr, err_cut = _bounded(err, max(asked["max_output_chars"] // 4, 200))
    told = {"exit_code": ran.returncode, "stdout": stdout, "stderr": stderr,
            "truncated": out_cut or err_cut,
            "duration_ms": int((time.monotonic() - began) * 1000)}
    if timed_out:
        return {"status": "unavailable", "reason": f"timed out after {timeout:g}s", **told}
    return {"status": "ok", **told}


OPERATIONS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "run": run, "read": read, "edit": edit, "files": files, "state": state, "place": place,
    "fetch": fetch}


def answer(request: str) -> str:
    """`request` done and answered, each as one line of JSON."""
    asked = json.loads(request)
    Path(WORKSPACE).mkdir(exist_ok=True)
    try:
        told = OPERATIONS[asked["op"]](asked)
    except RefusedError as exc:
        told = {"status": "denied", "reason": str(exc)}
    except MissingError as exc:
        told = {"status": "nothing_found", "reason": str(exc)}
    except (OSError, ValueError) as exc:
        told = {"status": "unavailable", "reason": f"{type(exc).__name__}: {exc}"}
    return json.dumps(told)
