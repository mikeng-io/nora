"""Per-room headed Chrome and Xvfb lifecycle driven over `--remote-debugging-pipe`."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import json
import os
import secrets
import shutil
import signal
import stat
import sys
import time
from pathlib import Path
from typing import Any

from aiohttp import web
from computer_common import MAX_TRANSFER_BYTES, RefusedError
from computer_proc import _read_proc_file

MAX_BROWSERS = 2
BROWSER_IDLE_SECONDS = 600.0
CHROME_START_SECONDS = 10.0
CHROME_READY_SECONDS = 60.0
X11_DIR = Path("/tmp/.X11-unix")  # noqa: S108
CHROME_FLAGS = (
    "--remote-debugging-pipe",
    "--no-first-run",
    "--no-default-browser-check",
    "--password-store=basic",
    "--window-size=1920,1080",
    "--disable-blink-features=AutomationControlled",
)


_COMPUTERD_ENTRY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "computerd.py")


def xauthority_entry(cookie: bytes) -> bytes:
    """Encode an MIT-MAGIC-COOKIE-1 FamilyWild Xauthority record for Xvfb."""

    def field(data: bytes) -> bytes:
        return len(data).to_bytes(2, "big") + data

    return (
        (0xFFFF).to_bytes(2, "big")
        + field(b"")
        + field(b"")
        + field(b"MIT-MAGIC-COOKIE-1")
        + field(cookie)
    )


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view) :]


def _kill_browser_proc(proc: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError):
        if sys.platform == "linux":
            os.kill(proc.pid, signal.SIGTERM)
        else:
            os.killpg(proc.pid, signal.SIGKILL)


class Browser:
    """One room's Chrome on its own Xvfb display, driven over NUL-framed CDP pipe fds.

    No debugging TCP port is opened; only one websocket client may attach at a time.
    """

    def __init__(self, scope: str, display: int) -> None:
        self.scope = scope
        self.display = display
        self.chrome: asyncio.subprocess.Process | None = None
        self.xvfb: asyncio.subprocess.Process | None = None
        self.client: web.WebSocketResponse | None = None
        self.last_used = time.monotonic()
        self.started = time.time()
        self._to_chrome: int | None = None
        self._reader: asyncio.Task[None] | None = None
        # Serialize writes so NUL-framed CDP messages never interleave on the pipe.
        self._write_lock = asyncio.Lock()
        self._startup_id = 0
        self._startup_reply: asyncio.Future[dict[str, Any]] | None = None
        self._page_targets: set[str] = set()
        # Negative ids reserve computerd's own CDP calls so replies never reach the client.
        self._own_next = 0
        self._own_pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._orphan_tasks: set[asyncio.Task[None]] = set()
        self._client_pending: set[tuple[int, str | None]] = set()

    @property
    def alive(self) -> bool:
        return self.chrome is not None and self.chrome.returncode is None

    async def send(self, message: str, *, client_command: bool = False) -> None:
        self.last_used = time.monotonic()
        if self._to_chrome is None:
            raise OSError("the browser's pipe is closed")
        if client_command:
            try:
                frame = json.loads(message)
            except ValueError as exc:
                raise OSError("invalid CDP command") from exc
            if not isinstance(frame, dict):
                raise OSError("invalid CDP command")
            mid = frame.get("id")
            if not isinstance(mid, int) or mid <= 0:
                raise OSError("CDP client commands require positive ids")
            self._client_pending.add((mid, frame.get("sessionId")))
        data = message.encode("utf-8") + b"\0"
        async with self._write_lock:
            await asyncio.to_thread(_write_all, self._to_chrome, data)

    async def _handle_message(self, message: bytes) -> bool:
        """Process one NUL-framed CDP message; return False to stop reading."""
        self.last_used = time.monotonic()
        if self._startup_reply is not None:
            try:
                reply = json.loads(message)
            except (ValueError, UnicodeDecodeError):
                return False
            if not isinstance(reply, dict):
                return False
            if reply.get("id") == self._startup_id and reply.get("sessionId") is None:
                if not self._startup_reply.done():
                    self._startup_reply.set_result(reply)
                return True
        if (
            self._client_pending
            or b'"id":-' in message
            or b'"id": -' in message
            or b'"method"' in message
        ):
            try:
                frame = json.loads(message)
            except (ValueError, UnicodeDecodeError):
                frame = None
            if isinstance(frame, dict):
                if self._route_own_reply(frame):
                    return True
                if "id" in frame:
                    self._client_pending.discard((frame["id"], frame.get("sessionId")))
                self._route_target_event(frame)
        client = self.client
        if client is not None and not client.closed:
            with contextlib.suppress(ConnectionResetError, RuntimeError):
                await client.send_str(message.decode("utf-8", errors="replace"))
        return True

    async def _read(self, fd: int) -> None:
        """Forward Chrome CDP messages to the attached client, dropping them if detached."""
        buffer = bytearray()
        try:
            while True:
                chunk = await asyncio.to_thread(os.read, fd, 1 << 16)
                if not chunk:
                    return
                scan = len(buffer)
                buffer += chunk
                # Room commands run as Chrome's user and can flood this pipe; kill Chrome
                # rather than let root memory grow unbounded.
                if len(buffer) > MAX_TRANSFER_BYTES:
                    if self.chrome is not None and self.chrome.returncode is None:
                        _kill_browser_proc(self.chrome)
                    return
                while (end := buffer.find(b"\0", scan)) != -1:
                    message = bytes(buffer[:end])
                    del buffer[: end + 1]
                    scan = 0
                    if not await self._handle_message(message):
                        return
        finally:
            os.close(fd)
            if self._startup_reply is not None and not self._startup_reply.done():
                self._startup_reply.set_exception(OSError("Chrome closed its startup pipe"))
            for pending in self._own_pending.values():
                if not pending.done():
                    pending.set_exception(OSError("Chrome closed its pipe"))
            self._own_pending.clear()

    async def _startup_command(
        self,
        method: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Send one browser-level CDP request at a time during startup."""
        if self._reader is None or self._reader.done():
            raise OSError("Chrome's startup pipe is not running")
        self._startup_id += 1
        self._startup_reply = asyncio.get_running_loop().create_future()
        request = {"id": self._startup_id, "method": method, "params": params or {}}
        try:
            await self.send(json.dumps(request))
            reply = await self._startup_reply
            if "error" in reply:
                raise OSError(f"Chrome startup: {method} failed")
            return reply["result"]
        finally:
            self._startup_reply = None

    def _route_own_reply(self, frame: dict[str, Any]) -> bool:
        """Consume replies matching negative ids reserved by computerd."""
        mid = frame.get("id")
        if not isinstance(mid, int) or mid not in self._own_pending:
            return False
        pending = self._own_pending.pop(mid)
        if not pending.done():
            pending.set_result(frame)
        return True

    def _route_target_event(self, frame: dict[str, Any]) -> None:
        """Close orphan page targets born while no websocket client is attached."""
        method = frame.get("method")
        params = frame.get("params")
        if not isinstance(params, dict):
            return
        if method == "Target.targetDestroyed":
            self._page_targets.discard(str(params.get("targetId") or ""))
            return
        if method != "Target.targetCreated":
            return
        info = params.get("targetInfo")
        if not isinstance(info, dict) or info.get("type") != "page":
            return
        target_id = str(info.get("targetId") or "")
        if not target_id or target_id in self._page_targets:
            return
        self._page_targets.add(target_id)
        if self.client is not None and not self.client.closed:
            return
        task = asyncio.create_task(self._close_orphan(target_id))
        self._orphan_tasks.add(task)
        task.add_done_callback(self._orphan_tasks.discard)

    async def _close_orphan(self, target_id: str) -> None:
        try:
            await self._own_command("Target.closeTarget", {"targetId": target_id})
        except Exception as exc:  # noqa: BLE001 - a failed close retries at the next sweep
            print(f"computerd: orphan page target {target_id} close failed: {exc}", flush=True)

    async def _own_command(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Issue one CDP call with a negative id sharing the pipe write lock."""
        self._own_next -= 1
        mid = self._own_next
        reply: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._own_pending[mid] = reply
        try:
            await self.send(json.dumps({"id": mid, "method": method, "params": params}))
            answered = await asyncio.wait_for(reply, CHROME_START_SECONDS)
            if "error" in answered:
                raise OSError(f"Chrome: {method} failed")
            return answered.get("result") or {}
        finally:
            self._own_pending.pop(mid, None)

    async def stop(self) -> None:
        for proc in (self.chrome, self.xvfb):
            if proc is not None and proc.returncode is None:
                if proc is self.chrome:
                    _kill_browser_proc(proc)
                else:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(proc.pid, signal.SIGKILL)
                await proc.wait()
        self._client_pending.clear()
        if self._to_chrome is not None:
            with contextlib.suppress(OSError):
                os.close(self._to_chrome)
            self._to_chrome = None
        if self._reader is not None:
            self._reader.cancel()
        if self.client is not None and not self.client.closed:
            await self.client.close()


class Browsers:
    """Every room's browser, started on a room's first CDP connection."""

    def __init__(
        self,
        computer: Any,
        *,
        chrome_bin: str = "google-chrome",
        xvfb_bin: str = "Xvfb",
        max_browsers: int = MAX_BROWSERS,
        idle_seconds: float = BROWSER_IDLE_SECONDS,
        x11_dir: Path = X11_DIR,
        idle_reap: bool = True,
    ) -> None:
        self.computer = computer
        self.x11_dir = x11_dir
        self.chrome_bin = chrome_bin
        self.xvfb_bin = xvfb_bin
        self.max_browsers = max_browsers
        self.idle_seconds = idle_seconds
        # False on scoped VMs where the app maintenance segment owns idle retirement.
        self.idle_reap = idle_reap
        self.running: dict[str, Browser] = {}
        self._lock = asyncio.Lock()

    def pids(self, scope: str) -> frozenset[int]:
        """Return managed browser pids (chrome, xvfb, and descendants) to exclude from jobs."""
        browser = self.running.get(scope)
        if browser is None or not browser.alive:
            return frozenset()
        managed = {p.pid for p in (browser.chrome, browser.xvfb) if p is not None}
        parents: dict[int, int] = {}
        try:
            entries = list(self.computer.proc_root.iterdir())
        except OSError:
            return frozenset(managed)
        for entry in entries:
            if not entry.name.isdigit():
                continue
            try:
                fd = os.open(entry, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    raw = _read_proc_file(fd, "stat").decode("utf-8", errors="replace")
                finally:
                    os.close(fd)
                fields = raw[raw.rfind(")") + 1 :].split()
                parents[int(entry.name)] = int(fields[1])
            except (OSError, ValueError, IndexError):
                continue
        while descendants := {
            pid for pid, parent in parents.items() if parent in managed and pid not in managed
        }:
            managed.update(descendants)
        return frozenset(managed)

    async def reap(self) -> None:
        """Stop dead browsers and, on shared VMs, idle ones with no active client or run."""
        async with self._lock:
            await self._reap()

    async def _reap(self) -> None:
        now = time.monotonic()
        for scope, browser in list(self.running.items()):
            idle = (
                self.idle_reap
                and browser.client is None
                and now - browser.last_used > self.idle_seconds
                and not self.computer.busy(scope)
            )
            if not browser.alive or idle:
                await browser.stop()
                self.running.pop(scope, None)

    async def get(self, scope: str) -> Browser:
        """Return the room's running browser, starting one if absent."""
        async with self._lock:
            await self._reap()
            browser = self.running.get(scope)
            if browser is not None:
                browser.last_used = time.monotonic()
                return browser
            if len(self.running) >= self.max_browsers:
                idle = [b for b in self.running.values() if b.client is None]
                if not idle:
                    raise RefusedError(
                        f"{self.max_browsers} rooms are browsing now; try again shortly"
                    )
                oldest = min(idle, key=lambda b: b.last_used)
                await oldest.stop()
                self.running.pop(oldest.scope, None)
            browser = await self._start(scope)
            self.running[scope] = browser
            return browser

    def ensure_x11_dir(self) -> None:
        """Ensure the X socket directory is root-owned mode 1777 without following links."""
        with contextlib.suppress(FileExistsError):
            os.mkdir(self.x11_dir, 0o700)
        fd = os.open(self.x11_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if os.geteuid() == 0:
                if os.fstat(fd).st_uid != 0:
                    raise OSError(f"{self.x11_dir} is not root's; refusing to use it")
                os.fchmod(fd, 0o1777)
        finally:
            os.close(fd)

    async def _read_display(self, fd: int, xvfb: asyncio.subprocess.Process) -> int:
        """Read the display number written by Xvfb to `-displayfd`."""
        os.set_blocking(fd, False)
        data = b""
        deadline = time.monotonic() + CHROME_START_SECONDS
        while time.monotonic() < deadline and b"\n" not in data:
            try:
                chunk = os.read(fd, 64)
            except BlockingIOError:
                if xvfb.returncode is not None:
                    break
                await asyncio.sleep(0.05)
                continue
            if not chunk:
                break
            data += chunk
        line = data.split(b"\n", 1)[0].strip()
        if not line.isdigit():
            raise OSError("Xvfb did not report a display")
        return int(line)

    def _display_is_ours(self, display: int, uid: int | None) -> bool:
        """Check that the X display socket belongs to this room user."""
        try:
            info = os.lstat(self.x11_dir / f"X{display}")
        except FileNotFoundError:
            return False
        return stat.S_ISSOCK(info.st_mode) and (uid is None or info.st_uid == uid)

    async def _start(self, scope: str) -> Browser:
        await asyncio.to_thread(self.computer._ensure_scope, scope)
        await asyncio.to_thread(self.ensure_x11_dir)
        cookie = secrets.token_bytes(16)
        auth = await asyncio.to_thread(self._write_xauthority, scope, cookie)
        profile_name = await asyncio.to_thread(self._fresh_profile, scope)
        profile = self.computer.root / scope / "browser" / profile_name
        env = self.computer._env(scope)
        env.update(XAUTHORITY=str(auth))
        user = self.computer._user(scope)
        browser = Browser(scope, display=-1)
        display_r, display_w = os.pipe()
        try:
            browser.xvfb = await asyncio.create_subprocess_exec(
                self.xvfb_bin,
                "-displayfd",
                str(display_w),
                "-screen",
                "0",
                "1920x1080x24",
                "-nolisten",
                "tcp",
                "-auth",
                str(auth),
                env=env,
                cwd="/",
                pass_fds=(display_w,),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                start_new_session=True,
                **user,
            )
        finally:
            os.close(display_w)
        ids = self.computer.owner.ids(scope)
        opened: list[int] = [display_r]
        try:
            browser.display = await self._read_display(display_r, browser.xvfb)
            if not self._display_is_ours(browser.display, ids[0] if ids else None):
                raise OSError(f"the display :{browser.display} is not our Xvfb's")
            env.update(DISPLAY=f":{browser.display}")
            log_fd = await asyncio.to_thread(self._open_log, scope)
            opened.append(log_fd)
            cmd_r, cmd_w = os.pipe()
            opened += [cmd_r, cmd_w]
            out_r, out_w = os.pipe()
            opened += [out_r, out_w]
            flags = [*CHROME_FLAGS, f"--user-data-dir={profile}"]
            proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
            if proxy:
                flags.append(f"--proxy-server={proxy}")
            # bash redirects fds >= 10, whereas dash only handles single-digit fds.
            command = [self.chrome_bin]
            if sys.platform == "linux":
                command = [sys.executable, _COMPUTERD_ENTRY, "--browser-child", self.chrome_bin]
            browser.chrome = await asyncio.create_subprocess_exec(
                "/bin/bash",
                "-c",
                f'exec "$0" "$@" 3<&{cmd_r} 4>&{out_w}',
                *command,
                *flags,
                "about:blank",
                env=env,
                cwd=str(self.computer.root / scope),
                pass_fds=(cmd_r, out_w),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=log_fd,
                start_new_session=True,
                **user,
            )
        except BaseException:
            for fd in opened:
                with contextlib.suppress(OSError):
                    os.close(fd)
            await browser.stop()
            raise
        for fd in (display_r, log_fd, cmd_r, out_w):
            os.close(fd)
        browser._to_chrome = cmd_w
        browser._reader = asyncio.create_task(browser._read(out_r))
        try:
            async with asyncio.timeout(CHROME_READY_SECONDS):
                await browser._startup_command("Browser.getVersion")
                # Seed existing targets before arming discovery so replays are not closed.
                targets = await browser._startup_command("Target.getTargets")
                browser._page_targets.update(
                    str(t.get("targetId"))
                    for t in targets.get("targetInfos", [])
                    if isinstance(t, dict) and t.get("type") == "page"
                )
                await browser._startup_command("Target.setDiscoverTargets", {"discover": True})
        except BaseException as exc:
            await browser.stop()
            if isinstance(exc, (TimeoutError, ValueError, KeyError, TypeError)):
                raise OSError("Chrome startup did not complete") from exc
            raise
        return browser

    def _open_log(self, scope: str) -> int:
        """Create a fresh `<scope>/browser/chrome.log` atomically via O_EXCL and rename."""
        with self.computer._dir(scope, ["browser"], create=True) as dfd:
            tmp = f".chrome.log.{secrets.token_hex(6)}"
            fd = os.open(
                tmp,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=dfd,
            )
            try:
                self.computer.owner.chown_fd(fd, scope)
                os.replace(tmp, "chrome.log", src_dir_fd=dfd, dst_dir_fd=dfd)
            except BaseException:
                os.close(fd)
                with contextlib.suppress(OSError):
                    os.unlink(tmp, dir_fd=dfd)
                raise
        return fd

    def _fresh_profile(self, scope: str) -> str:
        """Remove stale `browser/profile-*` directories and return a new profile name."""
        name = f"profile-{secrets.token_hex(8)}"
        browser_dir = self.computer.root / scope / "browser"
        if not browser_dir.is_dir():
            return name
        with self.computer._dir(scope, ["browser"], create=True) as dfd:
            for entry in os.listdir(dfd):
                if not entry.startswith("profile-"):
                    continue
                info = os.stat(entry, dir_fd=dfd, follow_symlinks=False)
                if not stat.S_ISDIR(info.st_mode):
                    continue
                shutil.rmtree(entry, dir_fd=dfd)
        return name

    def _write_xauthority(self, scope: str, cookie: bytes) -> Path:
        """Write `<scope>/browser/.Xauthority` mode 0600 without following links."""
        with self.computer._dir(scope, ["browser"], create=True) as dfd:
            tmp = f".Xauthority.{secrets.token_hex(6)}"
            fd = os.open(
                tmp,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=dfd,
            )
            try:
                os.write(fd, xauthority_entry(cookie))
                self.computer.owner.chown_fd(fd, scope)
            finally:
                os.close(fd)
            os.replace(tmp, ".Xauthority", src_dir_fd=dfd, dst_dir_fd=dfd)
        return self.computer.root / scope / "browser" / ".Xauthority"

    async def stop(self, scope: str) -> bool:
        async with self._lock:
            browser = self.running.pop(scope, None)
        if browser is None:
            return False
        await browser.stop()
        return True

    async def stop_all(self) -> None:
        for scope in list(self.running):
            await self.stop(scope)

    def status(self, scope: str) -> dict[str, Any]:
        browser = self.running.get(scope)
        if browser is None or not browser.alive:
            return {"browser": {"running": False}}
        return {
            "browser": {
                "running": True,
                "started": int(browser.started),
                "attached": browser.client is not None,
                "pending_actions": len(browser._client_pending),
            }
        }


class _BrowserStopped(BaseException):
    pass


def run_browser_child(argv: list[str]) -> int:
    """Own and reap Chrome's double-forked helpers in the scope user's process.

    Linux reparents orphan descendants to this subreaper instead of PID 1.
    """
    parent = os.getppid()
    children = Path(f"/proc/self/task/{os.getpid()}/children")
    children.read_text()
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), "cannot own Chrome descendants")

    def stopped(_signum: int, _frame: Any) -> None:
        raise _BrowserStopped

    signal.signal(signal.SIGTERM, stopped)
    signal.signal(signal.SIGINT, stopped)
    try:
        if libc.prctl(1, signal.SIGTERM, 0, 0, 0) != 0:  # PR_SET_PDEATHSIG
            raise OSError(ctypes.get_errno(), "cannot observe computerd exit")
        if os.getppid() != parent or parent == 1:
            return 143
        child = os.fork()
        if child == 0:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            try:
                os.execvp(argv[0], argv)  # noqa: S606 - the configured browser executable
            except OSError:
                os._exit(127)
        os.close(3)
        os.close(4)
        _, status = os.waitpid(child, 0)
        return os.waitstatus_to_exitcode(status)
    except _BrowserStopped:
        return 143
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        while True:
            for pid in children.read_text().split():
                with contextlib.suppress(ProcessLookupError):
                    os.kill(int(pid), signal.SIGKILL)
            try:
                os.waitpid(-1, 0)
            except ChildProcessError:
                break
