"""A room that is denied and a list that nobody can vouch for are different answers. Nothing is
captured for either, but only the second loses what may have been allowed, so it leaves a count."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, get_args

log = logging.getLogger("nora.bridge.admission")

#: The field that only a withheld list carries; the other two bridges read the same name.
ACCESS_UNKNOWN = "access_unknown"
#: The publisher could not load its settings, read the managed grants or list a server that is
#: admitted whole, or serves another account than its settings name; or the bridge has never read
#: a list.
UnknownReason = Literal[
    "settings_unloaded", "grants_unreadable", "account_mismatch", "list_unreadable",
    "server_unread"]
UNKNOWN_REASONS: tuple[UnknownReason, ...] = get_args(UnknownReason)


def unread_list() -> dict[str, Any]:
    """What a bridge holds before it has read any list."""
    return {"revision": 0, "enabled": False, ACCESS_UNKNOWN: "list_unreadable"}


def unknown_reason(proj: Mapping[str, Any]) -> UnknownReason | None:
    """Why nobody can say who is admitted; None when this list decides."""
    given = proj.get(ACCESS_UNKNOWN)
    if not given:
        return None
    return next((r for r in UNKNOWN_REASONS if r == given), "list_unreadable")


def first_account_file(listed: Path) -> Path:
    """What stands beside a published list while somebody waits for a first account."""
    return listed.with_suffix(".first-account.json")


class AdmissionList:
    """The published list as one bridge reads it. A read that fails keeps the last good one."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._last = unread_list()

    def read(self) -> dict[str, Any]:
        try:
            found = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return self._last
        if isinstance(found, dict):
            self._last = found
        return self._last

    def first_account(self) -> dict[str, Any]:
        """Until when anybody may ask for a code, and who may undo a claim. Nothing for a file
        that is not there or cannot be read, and never an earlier one."""
        try:
            found = json.loads(first_account_file(self.path).read_text())
        except (OSError, ValueError):
            return {}
        return found if isinstance(found, dict) else {}


class UnknownAccessDrops:
    """Counts what is dropped while nobody can say who is admitted, and logs each outage once."""

    def __init__(self, platform: str, metrics: Any | None) -> None:
        self._platform, self._metrics = platform, metrics
        self._told = False

    def judge(self, proj: Mapping[str, Any]) -> None:
        """Call once for each arriving event, with the list it is judged by."""
        reason = unknown_reason(proj)
        if reason is None:
            self._told = False
            return
        if self._metrics is not None:
            self._metrics.inc("nora_bridge_access_unknown_drops_total",
                              platform=self._platform, reason=reason)
        if not self._told:
            log.error("%s: nobody can say which rooms are allowed (%s); what arrives is dropped "
                      "and counted", self._platform, reason)
            self._told = True


# The projection contract's exactness bound: `revision` must stay inside
# [0, 2^53-1] so JS/Go/Python all read the same integer out of JSON.
_MAX_ADMISSION_REV = 9_007_199_254_740_991


def admission_rev(proj: Mapping[str, Any]) -> int:
    """The revision of the list something was admitted by; 0 for one that states none."""
    rev = proj.get("revision")
    if not isinstance(rev, int) or isinstance(rev, bool):
        return 0
    return max(0, min(rev, _MAX_ADMISSION_REV))
