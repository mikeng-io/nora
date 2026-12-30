"""computerd — the API Nora's computer serves.

Runs inside the microVM (root owns computerd; each scope's commands run as `c-<12 hex>`).
File ops walk without following symlinks; responses are bounded and use the four status values.
Dependencies: the standard library and aiohttp, nothing from `nora`.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import errno
import fcntl
import hashlib
import heapq
import hmac
import os
import pwd
import secrets
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any, TypeGuard

from aiohttp import web

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from computer_browser import (  # noqa: E402
    BROWSER_IDLE_SECONDS,
    CHROME_FLAGS,
    CHROME_READY_SECONDS,
    CHROME_START_SECONDS,
    MAX_BROWSERS,
    X11_DIR,
    Browser,
    Browsers,
    _BrowserStopped,
    _write_all,
    run_browser_child,
    xauthority_entry,
)
from computer_common import (  # noqa: E402
    _DIR_FLAGS,
    _READ_FLAGS,
    IDLE_COMMANDS,
    MATCH_ALL,
    MAX_LIST_ENTRIES,
    MAX_OUTPUT_CHARS,
    MAX_READ_CHARS,
    MAX_READ_FILE_BYTES,
    MAX_RUN_SECONDS,
    MAX_STATE_FILES,
    MAX_STATE_PROCESSES,
    MAX_STATE_WALK,
    MAX_TRANSFER_BYTES,
    PROCESS_COMMAND_CHARS,
    RESTORE_LOCK,
    SCOPE_ENV,
    SCOPE_RE,
    STATE_SKIP_DIRS,
    TMUX_NO_SERVER,
    TMUX_PANES_FORMAT,
    TMUX_SECONDS,
    TMUX_SERVER_COMM,
    TMUX_SESSIONS_FORMAT,
    TOKEN_ENV,
    MissingError,
    RefusedError,
    _bounded,
    _components,
    _float,
    _int,
    _limit,
    _matches,
)
from computer_http import create_app as _create_http_app  # noqa: E402
from computer_proc import (  # noqa: E402
    _boot_time,
    _previous_sha256,
    _read_proc_file,
    child_parents,
    pane_running,
    scope_processes,
)

__all__ = [
    "BROWSER_IDLE_SECONDS",
    "CHROME_FLAGS",
    "CHROME_READY_SECONDS",
    "CHROME_START_SECONDS",
    "IDLE_COMMANDS",
    "MATCH_ALL",
    "MAX_BROWSERS",
    "MAX_LIST_ENTRIES",
    "MAX_OUTPUT_CHARS",
    "MAX_READ_CHARS",
    "MAX_READ_FILE_BYTES",
    "MAX_RUN_SECONDS",
    "MAX_STATE_FILES",
    "MAX_STATE_PROCESSES",
    "MAX_STATE_WALK",
    "MAX_TRANSFER_BYTES",
    "PROCESS_COMMAND_CHARS",
    "RESTORE_LOCK",
    "SCOPE_ENV",
    "SCOPE_RE",
    "STATE_SKIP_DIRS",
    "TMUX_NO_SERVER",
    "TMUX_PANES_FORMAT",
    "TMUX_SECONDS",
    "TMUX_SERVER_COMM",
    "TMUX_SESSIONS_FORMAT",
    "TOKEN_ENV",
    "X11_DIR",
    "Browser",
    "Browsers",
    "Computer",
    "MissingError",
    "Owner",
    "RefusedError",
    "_BrowserStopped",
    "_boot_time",
    "_bounded",
    "_components",
    "_float",
    "_int",
    "_limit",
    "_matches",
    "_previous_sha256",
    "_read_proc_file",
    "_write_all",
    "build_parser",
    "child_parents",
    "create_app",
    "main",
    "pane_running",
    "run_browser_child",
    "scope_processes",
    "scope_user",
    "xauthority_entry",
]


def scope_user(scope: str) -> str:
    """Return the system user name for `scope`: `c-` plus the first 12 hex characters."""
    return f"c-{scope[:12]}"


class Owner:
    """Resolve and lazily create each scope's system user when running isolated as root."""

    def __init__(self, *, isolate: bool) -> None:
        self.isolate = isolate and os.geteuid() == 0
        self._ids: dict[str, tuple[int, int]] = {}
        self._lock = threading.Lock()

    def ids(self, scope: str) -> tuple[int, int] | None:
        if not self.isolate:
            return None
        with self._lock:
            cached = self._ids.get(scope)
            if cached is not None:
                return cached
            name = scope_user(scope)
            try:
                entry = pwd.getpwnam(name)
            except KeyError:
                # Another computerd process may have raced to create the user.
                with contextlib.suppress(subprocess.CalledProcessError):
                    subprocess.run(  # noqa: S603 - fixed argv, the name is hex
                        ["useradd", "--system", "--no-create-home", "--user-group",  # noqa: S607
                         "--shell", "/usr/sbin/nologin", "--home-dir", "/nonexistent", name],
                        check=True,
                        capture_output=True,
                    )
                entry = pwd.getpwnam(name)
            self._ids[scope] = (entry.pw_uid, entry.pw_gid)
            return self._ids[scope]

    def chown_fd(self, fd: int, scope: str) -> None:
        ids = self.ids(scope)
        if ids is not None:
            os.fchown(fd, *ids)


class Computer:
    """No-follow file ops, subprocess execution, and observed state per scope."""

    def __init__(
        self,
        *,
        root: Path,
        token: str,
        isolate_scopes: bool = True,
        tmux_root: Path | None = None,
        tmux_bin: str = "tmux",
        proc_root: Path = Path("/proc"),
        bound_scope: str | None = None,
    ) -> None:
        if not token:
            raise ValueError("computerd needs a non-empty token")
        self.root = root
        self._token = token
        # When set (`COMPUTERD_SCOPE`), reject requests targeting any other scope.
        self.bound_scope = bound_scope
        self.owner = Owner(isolate=isolate_scopes)
        self.root.mkdir(mode=0o755, parents=True, exist_ok=True)
        self.tmux_root = tmux_root if tmux_root is not None else root / ".tmux"
        self.tmux_bin = tmux_bin
        self.proc_root = proc_root
        self.tmux_root.mkdir(mode=0o755, parents=True, exist_ok=True)
        if stat.S_ISLNK(os.lstat(self.tmux_root).st_mode):
            raise ValueError(f"{self.tmux_root} is a link; refusing to start")
        os.chmod(self.tmux_root, 0o755)  # noqa: S103 - a directory, root-writable only
        self._restore_lock = root / RESTORE_LOCK
        try:
            fd = os.open(
                self._restore_lock,
                os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o600,
            )
        except OSError as exc:
            raise ValueError(
                f"{self._restore_lock}: cannot open the restore lock: {exc}",
            ) from None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid():
                raise ValueError(
                    f"{self._restore_lock}: the restore lock must be a regular "
                    "file owned by computerd's user",
                )
        finally:
            os.close(fd)
        self._runs: dict[str, int] = {}

    def busy(self, scope: str) -> bool:
        """Return True while a `run` call is executing for `scope`."""
        return self._runs.get(scope, 0) > 0

    @contextlib.asynccontextmanager
    async def room_lease(self) -> AsyncIterator[None]:
        """Hold the shared half of the restore lease for one room operation."""
        fd = await asyncio.to_thread(self._lease)
        try:
            yield
        finally:
            await asyncio.to_thread(self._release, fd)

    def _lease(self) -> int:
        fd = os.open(self._restore_lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH)
        except OSError:
            os.close(fd)
            raise
        return fd

    @staticmethod
    def _release(fd: int) -> None:
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    def authorised(self, request: web.Request) -> bool:
        header = request.headers.get("Authorization", "")
        return hmac.compare_digest(header, f"Bearer {self._token}")

    @staticmethod
    def valid_scope(scope: Any) -> TypeGuard[str]:
        return isinstance(scope, str) and SCOPE_RE.match(scope) is not None

    @contextlib.contextmanager
    def _dir(self, scope: str, parts: list[str], *, create: bool) -> Iterator[int]:
        """Open a directory fd under `scope` without following symlinks."""
        opened: list[int] = []
        try:
            fd = os.open(self.root, _DIR_FLAGS)
            opened.append(fd)
            for name in (scope, *parts):
                try:
                    fd = os.open(name, _DIR_FLAGS, dir_fd=fd)
                except FileNotFoundError:
                    if not create:
                        raise MissingError("no such file or directory") from None
                    os.mkdir(name, 0o700 if len(opened) == 1 else 0o755, dir_fd=fd)
                    fd = os.open(name, _DIR_FLAGS, dir_fd=fd)
                    self.owner.chown_fd(fd, scope)
                except OSError as exc:
                    if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                        raise RefusedError(
                            "a path component is a link or not a directory"
                        ) from None
                    raise
                opened.append(fd)
            yield fd
        finally:
            for f in reversed(opened):
                os.close(f)

    def _open_file(self, scope: str, raw: Any) -> tuple[int, os.stat_result]:
        """Open an existing regular file read-only without following symlinks."""
        *parents, name = _components(raw)
        with self._dir(scope, parents, create=False) as dfd:
            try:
                fd = os.open(name, _READ_FLAGS, dir_fd=dfd)
            except FileNotFoundError:
                raise MissingError("no such file") from None
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise RefusedError(
                        "the path is a link; use computer_run to follow it"
                    ) from None
                raise
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            os.close(fd)
            raise RefusedError("not a regular file")
        return fd, info

    def _read_bytes(self, scope: str, raw: Any, cap: int) -> bytes:
        fd, info = self._open_file(scope, raw)
        try:
            if info.st_size > cap:
                raise RefusedError(
                    f"file is {info.st_size} bytes, over the {cap} cap; "
                    "use computer_run with head, tail or grep",
                )
            with os.fdopen(fd, "rb", closefd=False) as f:
                return f.read(cap + 1)[:cap]
        finally:
            os.close(fd)

    def _store(self, scope: str, raw: Any, data: bytes) -> dict[str, Any]:
        *parents, name = _components(raw)
        with self._dir(scope, parents, create=True) as dfd:
            tmp = f".{name}.{secrets.token_hex(6)}.computerd-tmp"
            fd = os.open(
                tmp,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o644,
                dir_fd=dfd,
            )
            try:
                with os.fdopen(fd, "wb", closefd=False) as f:
                    f.write(data)
                self.owner.chown_fd(fd, scope)
            finally:
                os.close(fd)
            previous = _previous_sha256(dfd, name)
            try:
                os.replace(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
            except OSError:
                with contextlib.suppress(OSError):
                    os.unlink(tmp, dir_fd=dfd)
                raise
        return {
            "status": "ok",
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "previous_sha256": previous,
        }

    def read(self, scope: str, body: dict[str, Any]) -> dict[str, Any]:
        data = self._read_bytes(scope, body.get("path"), MAX_READ_FILE_BYTES)
        digest = hashlib.sha256(data).hexdigest()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return {
                "status": "ok",
                "binary": True,
                "size": len(data),
                "sha256": digest,
                "content": "",
            }
        offset = max(_int(body.get("offset"), 0), 0)
        limit = _limit(body.get("limit"), MAX_READ_CHARS)
        lines = text.splitlines(keepends=True)
        chosen = "".join(lines[offset:])
        return {
            "status": "ok",
            "binary": False,
            "size": len(data),
            "sha256": digest,
            "content": chosen[:limit],
            "truncated": len(chosen) > limit,
            "lines_total": len(lines),
        }

    def write(self, scope: str, body: dict[str, Any]) -> dict[str, Any]:
        content = body.get("content")
        if not isinstance(content, str):
            raise RefusedError("content must be a string")
        data = content.encode("utf-8")
        if len(data) > MAX_TRANSFER_BYTES:
            raise RefusedError("content is too large")
        return self._store(scope, body.get("path"), data)

    def edit(self, scope: str, body: dict[str, Any]) -> dict[str, Any]:
        old, new = body.get("old"), body.get("new")
        if not isinstance(old, str) or not old or not isinstance(new, str):
            raise RefusedError("old must be a non-empty string, new a string")
        text = self._read_bytes(scope, body.get("path"), MAX_READ_FILE_BYTES).decode("utf-8")
        count = text.count(old)
        if count == 0:
            raise MissingError("old text not found in the file")
        if count > 1:
            raise RefusedError(f"old text matches {count} places; make it unique")
        return self._store(scope, body.get("path"), text.replace(old, new, 1).encode("utf-8"))

    def files(self, scope: str, body: dict[str, Any]) -> dict[str, Any]:
        pattern = body.get("pattern") or ""
        if not isinstance(pattern, str):
            raise RefusedError("pattern must be a string")
        base = self.root / scope
        try:
            if not stat.S_ISDIR(os.lstat(base).st_mode):
                return {"status": "nothing_found", "entries": [], "truncated": False}
        except FileNotFoundError:
            return {"status": "nothing_found", "entries": [], "truncated": False}
        entries: list[dict[str, Any]] = []
        truncated = False
        for current, dirs, names in os.walk(base, followlinks=False):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for name in sorted(names):
                rel = str((Path(current) / name).relative_to(base))
                if not _matches(rel, name, pattern):
                    continue
                if len(entries) >= MAX_LIST_ENTRIES:
                    truncated = True
                    break
                try:
                    info = os.lstat(Path(current) / name)
                except OSError:
                    continue
                entry: dict[str, Any] = {"path": rel, "size": info.st_size}
                if stat.S_ISLNK(info.st_mode):
                    entry["link"] = True
                entries.append(entry)
            if truncated:
                break
        return {
            "status": "ok" if entries else "nothing_found",
            "entries": entries,
            "truncated": truncated,
        }

    def fetch(self, scope: str, body: dict[str, Any]) -> bytes:
        cap = _limit(body.get("max_bytes"), MAX_TRANSFER_BYTES)
        return self._read_bytes(scope, body.get("path"), cap)

    async def run(
        self,
        scope: str,
        body: dict[str, Any],
        *,
        disconnected: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        command = body.get("command")
        if not isinstance(command, str) or not command.strip():
            raise RefusedError("command must be a non-empty string")
        timeout = min(max(_float(body.get("timeout_s"), 120.0), 1.0), MAX_RUN_SECONDS)
        limit = _limit(body.get("max_output_chars"), MAX_OUTPUT_CHARS, default=8000)
        await asyncio.to_thread(self._ensure_scope, scope)
        workdir = self.root / scope
        env = self._env(scope)
        user = self._user(scope)
        started = time.monotonic()
        self._runs[scope] = self._runs.get(scope, 0) + 1
        try:
            with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
                try:
                    proc = await asyncio.create_subprocess_exec(
                        "bash",
                        "-c",
                        command,
                        cwd=workdir,
                        env=env,
                        stdin=asyncio.subprocess.DEVNULL,
                        stdout=out,
                        stderr=err,
                        start_new_session=True,
                        **user,
                    )
                except OSError as exc:
                    return {"status": "unavailable", "reason": f"could not start bash: {exc}"}
                timed_out = False
                dropped = False
                # Output uses temp files so backgrounded children cannot hold pipes open.
                wait = asyncio.ensure_future(proc.wait())
                deadline = started + timeout
                while not wait.done():
                    if disconnected is not None and disconnected():
                        dropped = True
                        break
                    if time.monotonic() >= deadline:
                        timed_out = True
                        break
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(asyncio.shield(wait), 0.5)
                if timed_out or dropped:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(proc.pid, signal.SIGKILL)
                    await wait
                stdout, out_cut = _bounded(out, limit)
                stderr, err_cut = _bounded(err, max(limit // 4, 200))
            fields = {
                "exit_code": proc.returncode,
                "stdout": stdout,
                "stderr": stderr,
                "truncated": out_cut or err_cut,
                "duration_ms": int((time.monotonic() - started) * 1000),
            }
            if dropped:
                return {
                    "status": "unavailable",
                    "reason": "the caller went away; the command was stopped",
                    **fields,
                }
            if timed_out:
                return {
                    "status": "unavailable",
                    "reason": f"timed out after {timeout:g}s",
                    **fields,
                }
            return {"status": "ok", **fields}
        finally:
            left = self._runs.get(scope, 0) - 1
            if left > 0:
                self._runs[scope] = left
            else:
                self._runs.pop(scope, None)

    def _env(self, scope: str) -> dict[str, str]:
        """Build command environment without computerd's token; force bash as SHELL."""
        workdir = self.root / scope
        env = {k: v for k, v in os.environ.items() if k != TOKEN_ENV}
        env.update(
            HOME=str(workdir),
            PWD=str(workdir),
            TMPDIR=str(workdir / ".tmp"),
            TMUX_TMPDIR=str(self.tmux_root / scope),
            SHELL="/bin/bash",
        )
        return env

    def _user(self, scope: str) -> dict[str, Any]:
        ids = self.owner.ids(scope)
        if ids is None:
            return {}
        return {"user": ids[0], "group": ids[1], "extra_groups": []}

    def _ensure_scope(self, scope: str) -> None:
        """Create and lock down the scope directory, `.tmp`, and tmux socket directory."""
        with self._dir(scope, [".tmp"], create=True) as tmp_fd:
            os.fchmod(tmp_fd, 0o700)
            self.owner.chown_fd(tmp_fd, scope)
        with self._dir(scope, [], create=True) as fd:
            os.fchmod(fd, 0o700)
            self.owner.chown_fd(fd, scope)
        root_fd = os.open(self.tmux_root, _DIR_FLAGS)
        try:
            with contextlib.suppress(FileExistsError):
                os.mkdir(scope, 0o700, dir_fd=root_fd)
            fd = os.open(scope, _DIR_FLAGS, dir_fd=root_fd)
            try:
                os.fchmod(fd, 0o700)
                self.owner.chown_fd(fd, scope)
            finally:
                os.close(fd)
        finally:
            os.close(root_fd)

    def recent_files(self, scope: str) -> dict[str, Any]:
        """Return newest regular files under `scope` without following symlinks."""
        base = self.root / scope
        try:
            if not stat.S_ISDIR(os.lstat(base).st_mode):
                return {"files": [], "files_truncated": False}
        except FileNotFoundError:
            return {"files": [], "files_truncated": False}
        newest: list[tuple[float, str, int]] = []
        walked, truncated = 0, False
        for current, dirs, names in os.walk(base, followlinks=False):
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in STATE_SKIP_DIRS)
            for name in names:
                if name.startswith("."):
                    continue
                walked += 1
                if walked > MAX_STATE_WALK:
                    truncated = True
                    break
                try:
                    info = os.lstat(Path(current) / name)
                except OSError:
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue
                rel = str((Path(current) / name).relative_to(base))
                item = (info.st_mtime, rel, info.st_size)
                if len(newest) < MAX_STATE_FILES:
                    heapq.heappush(newest, item)
                else:
                    heapq.heappushpop(newest, item)
            if truncated:
                break
        ordered = sorted(newest, reverse=True)
        return {
            "files": [{"path": p, "size": size, "mtime": mtime} for mtime, p, size in ordered],
            "files_truncated": truncated,
        }

    async def _tmux(self, scope: str, *args: str) -> tuple[int, str, str]:
        """Run tmux as the scope user on the scope's socket."""
        proc = await asyncio.create_subprocess_exec(
            self.tmux_bin,
            *args,
            env=self._env(scope),
            cwd="/",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
            **self._user(scope),
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), TMUX_SECONDS)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()
            raise
        return (
            proc.returncode if proc.returncode is not None else -1,
            out.decode("utf-8", errors="replace"),
            err.decode("utf-8", errors="replace"),
        )

    async def tmux_sessions(self, scope: str) -> dict[str, Any]:
        """List the scope's tmux sessions and whether any pane is running work."""
        try:
            rc, out, err = await self._tmux(scope, "list-sessions", "-F", TMUX_SESSIONS_FORMAT)
            if rc != 0:
                if any(m in err.lower() for m in TMUX_NO_SERVER):
                    return {"tmux": []}
                return {"tmux": None, "tmux_reason": f"tmux exited {rc}: {err.strip()[:200]}"}
            prc, pout, perr = await self._tmux(scope, "list-panes", "-a", "-F", TMUX_PANES_FORMAT)
        except FileNotFoundError:
            return {"tmux": None, "tmux_reason": "tmux is not installed"}
        except (TimeoutError, OSError) as exc:
            return {"tmux": None, "tmux_reason": f"{type(exc).__name__}: {exc}"}
        if prc != 0:
            return {"tmux": None, "tmux_reason": f"tmux exited {prc}: {perr.strip()[:200]}"}
        running: set[str] = set()
        pane_pids: set[int] = set()
        parents = await asyncio.to_thread(child_parents, self.proc_root)
        for line in pout.splitlines():
            parts = line.split("\t")
            if len(parts) == 4:
                pane_pids.add(_int(parts[3], 0))
            if len(parts) == 4 and pane_running(
                dead=parts[1] == "1",
                command=parts[2],
                pid=_int(parts[3], 0),
                parents=parents,
            ):
                running.add(parts[0])
        sessions: list[dict[str, Any]] = []
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) != 3:
                continue
            name, created, attached = parts
            sessions.append(
                {
                    "name": name,
                    "created": _int(created, 0),
                    "attached": _int(attached, 0) > 0,
                    "running": name in running,
                }
            )
        return {"tmux": sessions, "_pane_pids": frozenset(pane_pids)}

    def processes(self, scope: str, *, panes: frozenset[int] = frozenset()) -> dict[str, Any]:
        """List processes owned by the scope's user when scopes are isolated."""
        ids = self.owner.ids(scope)
        if ids is None:
            return {
                "processes": None,
                "processes_reason": "scopes are not isolated, so no process is one room's own",
            }
        uid = ids[0]
        try:
            found = scope_processes(self.proc_root, uid, time.time(), exclude=panes)
        except OSError as exc:
            return {"processes": None, "processes_reason": f"{type(exc).__name__}: {exc}"[:200]}
        found.sort(key=lambda p: p["started"], reverse=True)
        return {
            "processes": found[:MAX_STATE_PROCESSES],
            "processes_truncated": len(found) > MAX_STATE_PROCESSES,
        }

    async def state(
        self,
        scope: str,
        body: dict[str, Any],
        *,
        exclude_pids: frozenset[int] = frozenset(),
    ) -> dict[str, Any]:
        files = await asyncio.to_thread(self.recent_files, scope)
        tmux = await self.tmux_sessions(scope)
        panes = tmux.pop("_pane_pids", frozenset())
        procs = await asyncio.to_thread(self.processes, scope, panes=panes | exclude_pids)
        return {"status": "ok", "runs": self._runs.get(scope, 0), **files, **tmux, **procs}


def create_app(
    *,
    root: Path,
    token: str,
    isolate_scopes: bool = True,
    tmux_root: Path | None = None,
    tmux_bin: str = "tmux",
    proc_root: Path = Path("/proc"),
    chrome_bin: str = "google-chrome",
    xvfb_bin: str = "Xvfb",
    x11_dir: Path = X11_DIR,
    max_browsers: int = MAX_BROWSERS,
    browser_idle_seconds: float = BROWSER_IDLE_SECONDS,
    bound_scope: str | None = None,
    boot_id: str | None = None,
) -> web.Application:
    """Create the computerd aiohttp application."""
    return _create_http_app(
        computer_cls=Computer,
        root=root,
        token=token,
        isolate_scopes=isolate_scopes,
        tmux_root=tmux_root,
        tmux_bin=tmux_bin,
        proc_root=proc_root,
        chrome_bin=chrome_bin,
        xvfb_bin=xvfb_bin,
        x11_dir=x11_dir,
        max_browsers=max_browsers,
        browser_idle_seconds=browser_idle_seconds,
        bound_scope=bound_scope,
        boot_id=boot_id,
    )


def build_parser() -> argparse.ArgumentParser:
    """Build computerd's CLI parser."""
    parser = argparse.ArgumentParser(description="computerd, the API of Nora's computer")
    parser.add_argument("--root", default="/workspace")
    parser.add_argument("--host", default="0.0.0.0")  # noqa: S104 - inside the VM; sbx publishes it
    parser.add_argument("--port", type=int, default=80)
    return parser


def main() -> None:
    args = build_parser().parse_args()
    token = os.environ.get(TOKEN_ENV, "")
    app = create_app(
        root=Path(args.root),
        token=token,
        bound_scope=os.environ.get(SCOPE_ENV) or None,
    )
    web.run_app(app, host=args.host, port=args.port)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--browser-child"]:
        raise SystemExit(run_browser_child(sys.argv[2:]))
    main()
