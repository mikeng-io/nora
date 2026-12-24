"""Reuse read-only directory RPC to keep member pairing consistent. Report outages as unavailable
because an empty list would assert nobody is present. Use less than the directory's 10 s timeout so
a wedged daemon cannot consume most of a turn."""

from __future__ import annotations

import logging

from nora.domain.ports import Roster

from . import directory

log = logging.getLogger("nora.platform.signal.roster")

# Two failed reads still fit inside a single model round trip (~4 s), which is
# the unit a wedged daemon has to be cheap relative to.
DEFAULT_TIMEOUT_SECONDS = 4.0


class SignalRoster:
    """Satisfies `nora.domain.ports.RosterSource` for Signal."""

    platform = "signal"

    def __init__(
        self,
        *,
        base_url: str,
        account: str,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._base_url = base_url
        self._account = account
        self._timeout = timeout_seconds

    async def roster(self, *, conversation_id: str) -> Roster:
        """An unlisted group is unavailable because omission cannot establish an empty audience."""
        try:
            groups = await directory.list_groups(
                base_url=self._base_url, account=self._account, timeout=self._timeout,
            )
        except directory.DirectoryError as exc:
            log.warning("roster unavailable for %s: %s", conversation_id, exc)
            return Roster(available=False)
        for group in groups:
            if group.id == conversation_id:
                return Roster(available=True, members=group.members, room_name=group.name)
        log.warning(
            "roster unavailable: signal-cli did not list conversation %s at all "
            "(stale group state? see CLAUDE.md constraint 3)", conversation_id,
        )
        return Roster(available=False)
