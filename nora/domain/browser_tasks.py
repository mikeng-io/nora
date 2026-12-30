"""Bind each task to a tab on a particular scope and VM instance so a continuation cannot resume
on another task's page or a replacement VM.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

from nora.domain.computer_events import ensure_utc_event
from nora.domain.computer_rooms import named_rooms

__all__ = [
    "CLOSED", "EXPIRED", "OPEN", "TAB_STATUSES", "BrowserTab",
    "BrowserTabStore", "normalise_tab",
]

OPEN, CLOSED, EXPIRED = "open", "closed", "expired"
TAB_STATUSES: frozenset[str] = frozenset({OPEN, CLOSED, EXPIRED})
_SCOPE = re.compile(r"[0-9a-f]+")

#: The cap on live page targets in one scope's browser, popups included.
MAX_PAGE_TARGETS = 4


@dataclass(frozen=True, slots=True)
class BrowserTab:
    id: UUID
    scope: str
    task_id: UUID
    instance: str
    target_id: str
    status: str
    created_at: datetime
    last_activity_at: datetime
    via: str = "task"  # "task" or "popup"
    # Observed page text: untrusted, never used for actions.
    last_url: str = ""
    last_title: str = ""
    detail: Any = field(default_factory=dict)

    @property
    def rooms(self) -> tuple[str, ...]:
        """The rooms whose work was done in it; none where that was not kept."""
        return named_rooms(self.detail.get("rooms"))

    def __post_init__(self) -> None:
        if self.status not in TAB_STATUSES:
            raise ValueError(f"unknown browser tab status {self.status!r}")
        if not _SCOPE.fullmatch(self.scope or ""):
            raise ValueError(f"browser tab scope is not a hex key: {self.scope!r}")


def normalise_tab(tab: BrowserTab) -> BrowserTab:
    return replace(
        tab,
        created_at=ensure_utc_event(tab.created_at, field="created_at"),
        last_activity_at=ensure_utc_event(tab.last_activity_at, field="last_activity_at"),
        detail=dict(tab.detail),
    )


@runtime_checkable
class BrowserTabStore(Protocol):
    """`browser_tasks`. Implementations:
    `nora.infra.sql.browser_tabs.SqlBrowserTabStore` and
    `nora.testing.FakeBrowserTabStore`. MAY raise on storage failure."""

    async def bind(self, tab: BrowserTab) -> BrowserTab: ...

    async def get(self, tab_id: UUID) -> BrowserTab | None: ...

    async def for_scope(self, scope: str, *, limit: int) -> list[BrowserTab]:
        """The scope's rows, newest first, any status: the sweep's read, for housekeeping."""
        ...

    async def for_rooms(
        self, *, scopes: Collection[str], rooms: Collection[str], limit: int,
    ) -> list[BrowserTab]:
        """The tabs on the computers `scopes` whose every room is among `rooms`, newest first, any
        status — the `<computer>` block's read (an expired tab is reported expired, not hidden)."""
        ...

    async def for_task(self, scope: str, task_id: UUID) -> list[BrowserTab]:
        """Every tab a task ever had on this computer, popups included."""
        ...

    async def open_for_scope(self, scope: str, *, instance: str) -> list[BrowserTab]:
        """Open rows on this VM instance — the population the four-target cap
        counts and the reconcile pass compares with live targets."""
        ...

    async def touch(self, tab_id: UUID, *, now: datetime,
                    url: str = "", title: str = "", segment_id: UUID | None = None,
                    rooms: Sequence[str] | None = None) -> None:
        """Activity on a bound tab moves `last_activity_at` (authorized work
        refreshes; page timers do not — only rows a caller touches move).
        `rooms` replaces the rooms whose work was done in it."""
        ...

    async def set_status(self, tab_id: UUID, *, status: str, now: datetime,
                         reason: str = "") -> None:
        """A status write; `reason` is recorded on the row's `detail` as
        `close_reason` — why it closed, for the context block's report."""
        ...

    async def open_scopes(self, *, limit: int) -> list[str]:
        """The scopes with any `open` row: the sweep's breadth read, from the
        table — never a key scan."""
        ...

    async def expire_instance(self, *, scope: str, instance: str,
                              now: datetime) -> int:
        """Every open row of `scope` NOT on `instance` → `expired`: the VM
        was recreated, so its old tabs are gone. Returns the count."""
        ...
