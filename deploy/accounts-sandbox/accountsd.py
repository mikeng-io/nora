#!/usr/bin/env python3
"""The one thing in the accounts sandbox that answers: it runs OpenCLI for the social bridge, which
holds the allowlist and every decision, and keeps the browser up. Standard library only. Each answer
is `{"code", "out", "err"}`, code null for a command that did not end in time.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import signal
import subprocess  # argv only, never a shell
import sys
import threading
import time
from collections.abc import MutableMapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DISPLAY = ":9"
PROFILE = Path.home() / "profile"
SCREEN_PASSWORD = Path.home() / ".vnc-password"
MAX_BODY = 16_384
MAX_SECONDS = 120.0
#: What a command may say; a page of posts is far below it.
MAX_OUTPUT = 4_000_000
#: Looks whether the session cookies are there and visits no site, so it proves a living browser at
#: no cost to the accounts.
CHECK = ["auth", "status", "--site", "twitter,linkedin", "-f", "json"]
CHECK_SECONDS = 15.0
#: The machine's own environment, because sbx names its proxy there; without what `main` takes out.
ENV = os.environ


class OpenCli:
    """Runs one command at a time: the browser has one owner and the machine little memory."""

    def __init__(self, binary: str = "opencli") -> None:
        self._binary = binary
        self._turn = threading.Lock()

    def run(self, args: list[str], seconds: float) -> dict:
        """The wait for the turn counts as time; one that never got it is `busy`."""
        ends = time.monotonic() + seconds
        if not self._turn.acquire(timeout=seconds):
            return {"code": None, "out": "", "err": "busy"}
        try:
            return self.now(args, max(0.1, ends - time.monotonic()))
        finally:
            self._turn.release()

    def now(self, args: list[str], seconds: float) -> dict:
        """Beside whatever runs: a long read must not make a living browser look dead."""
        try:
            process = subprocess.Popen(
                [self._binary, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, env=ENV, start_new_session=True)
        except OSError:
            return {"code": None, "out": "", "err": "opencli did not start"}
        try:
            out, err = process.communicate(timeout=seconds)
        except subprocess.TimeoutExpired:
            # A frozen browser leaves OpenCLI waiting for ever, so its own limit is not enough.
            process.kill()
            process.wait()
            return {"code": None, "out": "", "err": "timeout"}
        return {"code": process.returncode, "out": out[:MAX_OUTPUT].decode("utf-8", "replace"),
                "err": err[:2000].decode("utf-8", "replace")}


class Browser:
    """The screen, the browser on it and, where a password is set, the operator's view of it."""

    def __init__(self) -> None:
        self._chrome: subprocess.Popen | None = None
        self._ending = False

    def start(self) -> None:
        quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                 "stderr": subprocess.DEVNULL, "env": ENV, "start_new_session": True}
        lock = Path(f"/tmp/.X{DISPLAY[1:]}-lock")  # noqa: S108 -- the X server's own path
        socket = Path(f"/tmp/.X11-unix/X{DISPLAY[1:]}")  # noqa: S108
        for left in (lock, socket):  # by a machine that was stopped, not ended
            left.unlink(missing_ok=True)
        subprocess.Popen(["Xvfb", DISPLAY, "-screen", "0", "1440x900x24", "-nolisten", "tcp"],
                         **quiet)
        for _ in range(50):
            if socket.exists():
                break
            time.sleep(0.1)
        if SCREEN_PASSWORD.is_file():
            subprocess.Popen(["x11vnc", "-display", DISPLAY, "-forever", "-shared", "-noipv6",
                              "-rfbport", "5900", "-rfbauth", str(SCREEN_PASSWORD)], **quiet)
        threading.Thread(target=self._keep, args=(quiet,), daemon=True).start()

    def _keep(self, quiet: dict) -> None:
        while not self._ending:
            for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
                (PROFILE / name).unlink(missing_ok=True)  # left by a browser that was cut off
            self._chrome = subprocess.Popen(
                ["google-chrome-stable", f"--user-data-dir={PROFILE}", "--no-first-run",
                 "--no-default-browser-check", "--disable-gpu", "--ozone-platform=x11",
                 # Cookies readable after a move to another machine: no keyring is involved.
                 "--password-store=basic", "--window-size=1440,900", "about:blank"], **quiet)
            self._chrome.wait()
            if not self._ending:
                time.sleep(3)

    def stop(self) -> None:
        """End the browser the ordinary way, so that it writes its cookies down."""
        self._ending = True
        chrome = self._chrome
        if chrome is None or chrome.poll() is not None:
            return
        chrome.terminate()
        try:
            chrome.wait(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(chrome.pid, signal.SIGKILL)


def recogniser_digest(value: str) -> bytes:
    """The digest in a recogniser printed by `nora auth service`."""
    kind, _, digest = value.strip().partition(":")
    if kind != "sha256" or len(digest) != 64:
        raise ValueError("ACCOUNTS_RECOGNISER is not a recogniser `nora auth service` printed")
    return bytes.fromhex(digest)


def handler(recogniser: bytes, opencli: OpenCli, restart) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        timeout = 30

        def log_message(self, *_args) -> None:
            """No access log: it would say who was read."""

        def _answer(self, status: int, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            if self.path == "/live":
                self._answer(200, {"service": "accountsd", "live": True})
            else:
                self._answer(404, {})

        def do_POST(self) -> None:
            said = self.headers.get("Authorization", "")
            shown = hashlib.sha256(said.removeprefix("Bearer ").encode()).digest()
            if not said.startswith("Bearer ") or not hmac.compare_digest(shown, recogniser):
                self._answer(401, {})
            elif self.path == "/restart":
                # Ends this process: the sandbox service on the host then starts the machine again.
                self._answer(202, {})
                restart()
            elif self.path == "/check":
                self._answer(200, opencli.now(CHECK, CHECK_SECONDS))
            elif self.path == "/run":
                self._run()
            else:
                self._answer(404, {})

        def _run(self) -> None:
            try:
                length = int(self.headers.get("Content-Length", ""))
                body = json.loads(self.rfile.read(length)) if 0 < length <= MAX_BODY else None
                args, seconds = body["args"], float(body["seconds"])
            except (ValueError, TypeError, KeyError):
                self._answer(400, {})
                return
            if not isinstance(args, list) or not args or not 0 < seconds <= MAX_SECONDS \
                    or any(not isinstance(arg, str) or "\0" in arg for arg in args):
                self._answer(400, {})
                return
            self._answer(200, opencli.run(args, seconds))

    return Handler


def settle(env: MutableMapping[str, str]) -> bytes:
    """Take the recogniser out and leave what every program started from here is given."""
    recogniser = recogniser_digest(env.pop("ACCOUNTS_RECOGNISER", ""))
    env["DISPLAY"] = DISPLAY
    # sbx names a Wayland screen that is not there, and x11vnc ends when it reads of one.
    env.pop("WAYLAND_DISPLAY", None)
    return recogniser


def main() -> None:
    recogniser = settle(os.environ)
    browser, over = Browser(), threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(number, lambda *_: over.set())
    server = ThreadingHTTPServer(("0.0.0.0", 8080), handler(recogniser, OpenCli(), over.set))  # noqa: S104 -- the machine's one published port
    server.daemon_threads = True
    browser.start()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    over.wait()
    browser.stop()
    sys.exit(0)


if __name__ == "__main__":
    main()
