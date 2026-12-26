"""Judge whether Nora is still signed in on each site of the accounts sandbox
(docs/design/social/accounts.md «Sessions»). A read that worked proves it. Only a cookie that is
gone, or the site's own 401, twice and minutes apart, says that she is not.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from .accounts_sandbox import AccountsSandbox

log = logging.getLogger("nora.social.accounts")

#: OpenCLI's name for a site to the platform Nora reads.
SITES = {"twitter": "x", "linkedin": "linkedin"}
APART = timedelta(minutes=10)
#: How long a proof holds, and so how seldom a check of our own visits a site.
PROOF_HOLDS = timedelta(days=1)
_WHOAMI_SECONDS = 45.0
#: The alarm rules in nora-observability read these names.
SIGNED_OUT, UNPROVED, SILENT = METRICS = (
    "nora_own_account_signed_out", "nora_own_account_unproved_seconds",
    "nora_accounts_sandbox_unavailable")
#: The site's own refusal of the session, under whichever error OpenCLI puts it.
_REFUSED = re.compile(r"\bHTTP 401\b")

State = Literal["unknown", "signed_in", "signed_out"]
Answer = Literal["signed_in", "signed_out", "cannot_tell"]


def site_answer(code: int | None, out: str) -> Answer:
    """What one command says of the session. OpenCLI ends with «auth required» for a 403 and for a
    page it did not expect too, and a site says those to somebody who asks too often."""
    if code == 0:
        return "signed_in"
    try:
        refused = _REFUSED.search(json.loads(out)["error"]["message"]) is not None
    except (ValueError, KeyError, TypeError):
        return "cannot_tell"
    return "signed_out" if refused else "cannot_tell"


class AccountSessions:
    """One record for each site, kept over a restart: without it every release would visit them."""

    def __init__(
        self, sandbox: AccountsSandbox, path: Path, *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        every_seconds: float = APART.total_seconds(),
    ) -> None:
        self._sandbox = sandbox
        self._path = path
        self._now = now
        self._every_seconds = every_seconds
        self._sites = self._load()
        for record in self._sites.values():
            record.setdefault("first", now().isoformat())
        self._save()

    def _load(self) -> dict[str, dict[str, str]]:
        try:
            held = json.loads(self._path.read_text())
            return {site: {k: str(v) for k, v in held.get(site, {}).items()} for site in SITES}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError):
            log.exception("the record of the account sessions cannot be read; starting a new one")
        return {site: {} for site in SITES}

    def _save(self) -> None:
        new = self._path.with_suffix(".new")
        try:
            new.write_text(json.dumps(self._sites))
            os.replace(new, self._path)
        except OSError:
            log.exception("the record of the account sessions cannot be written")

    def report(self) -> dict[str, dict[str, str | None]]:
        """The sessions by platform, for health: no name, no value."""
        return {platform: {"session": self._sites[site].get("state", "unknown"),
                           "proved_at": self._sites[site].get("proved")}
                for site, platform in SITES.items()}

    def metrics(self) -> str:
        """The same for the alarms, which are the monitoring's: signed out or not, and how long
        nothing has proved the session, since the first look where nothing ever did."""
        lines, now = [], self._now()
        for site, platform in SITES.items():
            record = self._sites[site]
            since = record.get("proved") or record["first"]
            age = (now - datetime.fromisoformat(since)).total_seconds()
            lines += [
                f'{SIGNED_OUT}{{account="{platform}"}} {int(record.get("state") == "signed_out")}',
                f'{UNPROVED}{{account="{platform}"}} {age:.0f}']
        down = int(self._sandbox.health == "unavailable")
        return "\n".join([*sorted(lines), f"{SILENT} {down}", ""])

    def heard(self, site: str, answer: Answer, source: str = "site") -> None:
        """Take one answer in. `source` is the cookie or the site: only the same one can take its
        own doubt back, since a cookie that is there says nothing of whether the site accepts it."""
        record, now = self._sites[site], self._now()
        if answer == "signed_in" and source == "site":
            record["proved"] = now.isoformat()
            record.pop("doubt", None)
            self._become(site, "signed_in")
        elif answer == "signed_in" and record.get("source") == source:
            record.pop("doubt", None)
        elif answer == "signed_out":
            since = record.get("doubt")
            # A doubt nothing confirmed within a day is not the first of two signs any more.
            if since is None or now - datetime.fromisoformat(since) > PROOF_HOLDS:
                record |= {"doubt": now.isoformat(), "source": source}
            elif now - datetime.fromisoformat(since) >= APART:
                self._become(site, "signed_out")
        self._save()

    def _become(self, site: str, state: State) -> None:
        if self._sites[site].get("state") == state:
            return
        self._sites[site]["state"] = state
        if state == "signed_out":
            log.error("own account signed out: %s", SITES[site])
        else:
            log.info("own account signed in: %s", SITES[site])

    async def look(self) -> None:
        """Ask the browser for its cookies, which visits nobody, and the site where that is due."""
        for site, there in (await self._sandbox.cookies()).items():
            if site not in SITES:
                continue
            record, now = self._sites[site], self._now()
            if not there:
                record["gone"] = "yes"
            elif record.get("state") != "signed_out":
                record.pop("gone", None)
            self.heard(site, "signed_in" if there else "signed_out", "cookie")
            # A cookie that came back after a loss is somebody who signed in: ask at once, but
            # never oftener than once an hour, should it come and go.
            back = there and "gone" in record and (
                "back" not in record
                or now - datetime.fromisoformat(record["back"]) >= timedelta(hours=1))
            if there and (back or self._due(site)):
                record["asked"] = now.isoformat()
                if back:
                    record["back"] = now.isoformat()
                self._save()
                code, out, _ = await self._sandbox([site, "whoami", "-f", "json"], _WHOAMI_SECONDS)
                if code is not None:  # Without an answer the return is still to be looked at.
                    record.pop("gone", None)
                self.heard(site, site_answer(code, out))

    def _due(self, site: str) -> bool:
        record, now = self._sites[site], self._now()
        times = {name: datetime.fromisoformat(record[name])
                 for name in ("proved", "asked", "doubt") if name in record}
        doubt = times.get("doubt")
        # The second look at a 401, once: what it says is then the answer for a day.
        if doubt is not None and record.get("state") != "signed_out" \
                and record.get("source") == "site" and now - doubt >= APART \
                and times.get("asked", doubt) <= doubt:
            return True
        latest = max((times[name] for name in ("proved", "asked") if name in times), default=None)
        return latest is None or now - latest >= PROOF_HOLDS

    async def watch(self) -> None:
        while True:
            try:
                await self.look()
            except Exception:
                log.exception("looking at the account sessions failed")
            await asyncio.sleep(self._every_seconds)


def heard_from_read(sessions: AccountSessions | None, site: str, command: str,
                    code: int | None, out: str, data: Any) -> None:
    """A read proves a session only where a stranger would have been refused."""
    if sessions is None or site not in SITES:
        return
    answer = site_answer(code, out)
    if answer == "signed_out" or (data and command != "company"):
        sessions.heard(site, answer)
