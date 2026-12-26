"""Enforce the read-only allowlist on the host because a compromised caller could otherwise
drive the authenticated browser. Exit 66 means no input. Other nonzero exits mean unavailable.
Keep stderr out of replies because it can contain session details.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import urllib.parse
from collections.abc import Awaitable, Callable
from types import MappingProxyType
from typing import Any

from aiohttp import web

from nora.web.v1.services import Services

from .accounts_sandbox import AccountsSandbox
from .accounts_sessions import AccountSessions, heard_from_read

log = logging.getLogger("nora.social.bridge")

# Freeze command selection to the OpenCLI 1.8.7 read allowlist so request data cannot introduce
# verbs.
READ_ONLY_ALLOWLIST: MappingProxyType[tuple[str, str], tuple[str, str]] = (
    MappingProxyType({
        ("x", "post"): ("twitter", "thread"),
        ("x", "profile"): ("twitter", "profile"),
        ("x", "posts"): ("twitter", "tweets"),
        ("x", "search"): ("twitter", "search"),
        # Use people-search because OpenCLI's LinkedIn search command returns jobs.
        ("linkedin", "profile"): ("linkedin", "profile-read"),
        ("linkedin", "experience"): ("linkedin", "profile-experience"),
        ("linkedin", "posts"): ("linkedin", "posts"),
        ("linkedin", "company"): ("linkedin", "company"),
        ("linkedin", "search"): ("linkedin", "people-search"),
    })
)

# Keep known write verbs as a cross-check. Only the frozen positive mapping supplies executable
# commands.
OPENCLI_WRITE_VERBS = frozenset({
    "accept", "block", "bookmark", "comment", "delete", "follow",
    "follow-batch", "hide-reply", "like", "list-add", "list-add-batch",
    "list-create", "list-delete", "list-remove", "list-remove-batch",
    "login", "mute-word", "note", "post", "quote", "reel", "reply",
    "reply-dm", "retweet", "save", "story", "unblock", "unbookmark",
    "unfollow", "unlike", "unretweet", "unsave", "collection-create",
    "collection-delete",
    # LinkedIn's (1.8.7).
    "connect", "safe-send", "salesnav-message",
})

# Commands that accept `--limit` (OpenCLI 1.8.7). Omit the thread limit because OpenCLI
# interprets it as thread length rather than the requested number of posts.
_LIMIT_COMMANDS = frozenset({
    ("twitter", "tweets"),
    ("twitter", "search"),
    ("linkedin", "posts"),
    ("linkedin", "people-search"),
})
# A command whose own `--limit` range is narrower than `_LIMIT_MAX`.
# `people-search` takes 1 to 10, and each call counts against LinkedIn's
# monthly Commercial Use Limit on people search.
_LIMIT_CEILINGS: MappingProxyType[tuple[str, str], int] = MappingProxyType({
    ("linkedin", "people-search"): 10,
})
# Always supply the profile URL because OpenCLI otherwise returns the logged-in account as a
# plausible success.
_PROFILE_URL_COMMANDS = frozenset({
    ("linkedin", "profile-read"),
    ("linkedin", "profile-experience"),
    ("linkedin", "posts"),
})

# Validate again at the host boundary because a bridge caller can bypass the tool.
_USERNAME_RE = re.compile(r"[A-Za-z0-9_.]{1,30}")
_TWEET_ID_RE = re.compile(r"[0-9]{1,25}")
_TWEET_URL_RE = re.compile(
    r"https?://(?:www\.)?(?:x|twitter)\.com/[A-Za-z0-9_]{1,20}"
    r"/status/([0-9]{1,25})(?:[?#]\S*)?"
)
_QUERY_MAX_CHARS = 200
_LIMIT_MIN, _LIMIT_MAX = 1, 20
# A LinkedIn person's public id (the `<id>` in `/in/<id>/`) and a company's
# universal name (the `<slug>` in `/company/<slug>/`). ASCII only: an id
# LinkedIn percent-encodes (a non-Latin name) is refused, not decoded.
_LINKEDIN_PERSON_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{2,99}")
_LINKEDIN_COMPANY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,99}")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")

# The subprocess runner seam: argv in, (returncode, stdout, stderr) out,
# returncode None on timeout or spawn failure. Injected through `__init__`
# (CLAUDE.md's test-seam policy), never a module-level hook.
Runner = Callable[[list[str], float], Awaitable[tuple[int | None, str, str]]]


async def _spawn_opencli(argv: list[str], timeout_seconds: float) -> tuple[int | None, str, str]:
    """Run argv without a shell. Missing binaries and timeouts yield no exit status."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError:
        log.exception("could not spawn %r", argv[0])
        return None, "", ""
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout_seconds)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        log.warning("opencli timed out after %.0fs: %s", timeout_seconds, argv[1:3])
        return None, "", ""
    return proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def _extract_tweet_id(target: str) -> str | None:
    """The tweet id out of a status URL or a bare numeric id, else None."""
    match = _TWEET_URL_RE.fullmatch(target.strip())
    if match is not None:
        return match.group(1)
    if _TWEET_ID_RE.fullmatch(target.strip()) is not None:
        return target.strip()
    return None


def _username(target: str) -> str | None:
    stripped = target.strip()
    return stripped if _USERNAME_RE.fullmatch(stripped) is not None else None


def _query(target: str) -> str | None:
    query = target.strip()
    if not 0 < len(query) <= _QUERY_MAX_CHARS or _CONTROL_RE.search(query):
        return None
    return query


def _linkedin_person(target: str) -> str | None:
    stripped = target.strip()
    return stripped if _LINKEDIN_PERSON_RE.fullmatch(stripped) is not None else None


def _linkedin_company(target: str) -> str | None:
    stripped = target.strip()
    return stripped if _LINKEDIN_COMPANY_RE.fullmatch(stripped) is not None else None


#: Require a declared target shape per command because unknown commands cannot safely accept
#: arbitrary text.
_VALIDATORS: MappingProxyType[tuple[str, str], Callable[[str], str | None]] = MappingProxyType({
    ("twitter", "thread"): _extract_tweet_id,
    ("twitter", "profile"): _username,
    ("twitter", "tweets"): _username,
    ("twitter", "search"): _query,
    ("linkedin", "profile-read"): _linkedin_person,
    ("linkedin", "profile-experience"): _linkedin_person,
    ("linkedin", "posts"): _linkedin_person,
    ("linkedin", "company"): _linkedin_company,
    ("linkedin", "people-search"): _query,
})


def _validate_target(site: str, command: str, target: str) -> str | None:
    """Reject flag-like targets before spawning because OpenCLI parses them as options."""
    validator = _VALIDATORS.get((site, command))
    value = None if validator is None else validator(target)
    return None if value is None or value.startswith("-") else value


def _linkedin_profile_url(person_id: str) -> str:
    return f"https://www.linkedin.com/in/{person_id}/"


def _target_args(site: str, command: str, target_arg: str) -> list[str]:
    """Always name profile targets because omission selects the logged-in account."""
    if (site, command) in _PROFILE_URL_COMMANDS:
        return ["--profile-url", _linkedin_profile_url(target_arg)]
    return [target_arg]


def _source_url(site: str, command: str, target_arg: str) -> str | None:
    """Build canonical provenance URLs and return None where no mapping exists."""
    if site == "twitter":
        if command == "thread":
            return f"https://x.com/i/status/{target_arg}"
        if command in ("profile", "tweets"):
            return f"https://x.com/{target_arg}"
        return "https://x.com/search?q=" + urllib.parse.quote(target_arg)
    if site == "linkedin":
        if (site, command) in _PROFILE_URL_COMMANDS:
            return _linkedin_profile_url(target_arg)
        if command == "company":
            return f"https://www.linkedin.com/company/{target_arg}/"
    return None


def _unwrap(data: Any) -> Any:
    """What OpenCLI 2 puts in an `{ok, data}` envelope and 1.8 said bare."""
    if isinstance(data, dict) and data.get("ok") is True and "data" in data:
        return data["data"]
    return data


class SocialBridge:
    """The `/health` + `/read` request handlers, with the OpenCLI subprocess
    spawn behind an injected `runner` (test-seam policy: collaborators through
    `__init__` only). Built once per process by `__main__`."""

    def __init__(
        self,
        *,
        opencli_bin: str = "opencli",
        opencli_profile: str = "nora",
        # OpenCLI's own browser-command timeout is 60 s; 75 leaves it room to answer.
        timeout_seconds: float = 75.0,
        runner: Runner | None = None,
        callers: Services | None = None,
        sandbox: AccountsSandbox | None = None,
        sessions: AccountSessions | None = None,
    ) -> None:
        # Specify Nora's browser profile because the OpenCLI default can select another session.
        if not opencli_profile.strip():
            raise ValueError("opencli_profile must name Nora's Browser Bridge profile")
        if sandbox is not None and (callers is None or not callers):
            raise ValueError("a bridge to the accounts sandbox must know its callers")
        # The sandbox has one browser and starts OpenCLI itself.
        self._opencli = [] if sandbox is not None else [
            opencli_bin, "--profile", opencli_profile.strip()]
        self._callers = callers
        self._sandbox = sandbox
        self._sessions = sessions
        self._watch: asyncio.Task[None] | None = None
        self._timeout_seconds = timeout_seconds
        self._runner: Runner = sandbox or runner or _spawn_opencli

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/health", self.health)
        app.router.add_post("/read", self.read)
        if self._sandbox is not None:
            app.on_cleanup.append(self._close)
        if self._sessions is not None:
            app.on_startup.append(self._start)
            app.router.add_get("/metrics", self.metrics)
        return app

    async def _start(self, _app: web.Application) -> None:
        if self._sessions is not None:
            self._watch = asyncio.create_task(self._sessions.watch())

    async def _close(self, _app: web.Application) -> None:
        if self._watch is not None:
            self._watch.cancel()
            await asyncio.gather(self._watch, return_exceptions=True)
        if self._sandbox is not None:
            await self._sandbox.close()

    async def health(self, request: web.Request) -> web.Response:
        if self._sandbox is None:
            return web.json_response({"ok": True})
        return web.json_response({
            "ok": True, "sandbox": self._sandbox.health,
            "accounts": self._sessions.report() if self._sessions is not None else {}})

    async def metrics(self, request: web.Request) -> web.Response:
        text = self._sessions.metrics() if self._sessions is not None else ""
        return web.Response(text=text, headers={"Content-Type": "text/plain; version=0.0.4"})

    async def read(self, request: web.Request) -> web.Response:
        """Revalidate request fields before constructing an allowlisted read so callers cannot
        rely on bypassing the tool.
        """
        if self._callers is not None and self._callers.identify(
                request.headers.get("Authorization")) is None:
            return web.json_response({"status": "unavailable", "note": "not signed in"}, status=401)
        try:
            body: Any = await request.json()
        except json.JSONDecodeError:
            return self._refuse("body is not JSON")
        if not isinstance(body, dict):
            return self._refuse("body is not an object")
        platform, what, target = body.get("platform"), body.get("what"), body.get("target")
        if not isinstance(platform, str) or not isinstance(what, str) \
                or not isinstance(target, str):
            return self._refuse("platform/what/target must be strings")
        site_command = READ_ONLY_ALLOWLIST.get((platform, what))
        if site_command is None:
            # The boundary itself: the pair names no READ command, so no argv
            # is ever built from it. Logged WITHOUT the values — they are
            # model-influenced strings and this log is an exit.
            log.warning("read refused: (platform, what) outside the allowlist")
            return self._refuse("that read is not supported")
        site, command = site_command
        target_arg = _validate_target(site, command, target)
        if target_arg is None:
            log.warning("read refused: bad target for %s %s", site, command)
            return self._refuse("bad target")
        limit = min(
            self._clamp_limit(body.get("limit", 5)),
            _LIMIT_CEILINGS.get((site, command), _LIMIT_MAX),
        )
        argv = [*self._opencli, site, command, *_target_args(site, command, target_arg)]
        if (site, command) in _LIMIT_COMMANDS:
            argv += ["--limit", str(limit)]
        argv += ["-f", "json"]
        returncode, stdout, stderr = await self._runner(argv, self._timeout_seconds)
        if stderr:
            # stderr can carry session detail and whose page it was, so only that it spoke is said.
            log.warning("opencli %s %s wrote %d characters to stderr", site, command, len(stderr))
        if returncode == 66:  # EX_NOINPUT — the read ran and found nothing
            return web.json_response({"status": "nothing_found"})
        if returncode != 0:  # 69, 77 and timeouts mean unavailable
            heard_from_read(self._sessions, site, command, returncode, stdout, None)
            log.warning("opencli %s %s exited %s", site, command, returncode)
            return web.json_response({"status": "unavailable"})
        try:
            data: Any = _unwrap(json.loads(stdout))
        except ValueError:
            log.warning("opencli %s %s returned non-JSON on exit 0", site, command)
            return web.json_response({"status": "unavailable"})
        heard_from_read(self._sessions, site, command, returncode, stdout, data)
        if not data:
            # Treat an empty successful response as no result because an empty object cannot
            # support a post description.
            return web.json_response({"status": "nothing_found"})
        payload: dict[str, Any] = {"status": "ok", "data": data}
        url = _source_url(site, command, target_arg)
        if url is not None:
            payload["source_url"] = url
        return web.json_response(payload)

    @staticmethod
    def _clamp_limit(raw: Any) -> int:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return 5
        return max(_LIMIT_MIN, min(value, _LIMIT_MAX))

    @staticmethod
    def _refuse(reason: str) -> web.Response:
        return web.json_response({"status": "unavailable", "note": reason}, status=400)
