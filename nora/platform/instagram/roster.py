"""Resolve accounts only by messaging fbid. Never turn an unreadable roster into an empty room. Room
trust can waive an unnamed account because it was observed, but it cannot authorize an audience that
was never read. roster() never raises."""

from __future__ import annotations

import logging
import urllib.parse

import aiohttp

from ...domain.ports import Roster
from ...infra.trace_propagation import propagation_headers
from .ids import fbid_form

log = logging.getLogger("nora.instagram.roster")

# Keep two failed reads within one model round trip because a caller waits for roster results.
DEFAULT_TIMEOUT_SECONDS = 4.0


class InstagramRoster:
    """Satisfies `nora.domain.ports.RosterSource` for Instagram."""

    platform = "instagram"

    def __init__(
        self,
        base_url: str,
        *,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)

    async def roster(self, *, conversation_id: str) -> Roster:
        """Use the short thread ID verbatim and mark unreadable membership unavailable."""
        # Validate before strip because non-string IDs would raise outside the handler.
        room_id = conversation_id.strip() if isinstance(conversation_id, str) else ""
        if not room_id:
            # Reject empty thread IDs before building an invalid URL. Missing wiring cannot
            # establish an empty room.
            log.warning("empty instagram conversation_id; roster unavailable")
            return Roster(available=False)

        try:
            async with (
                aiohttp.ClientSession(timeout=self._timeout) as session,
                session.get(
                    f"{self._base_url}/threads/{urllib.parse.quote(room_id, safe='')}/members",
                    headers=propagation_headers(),
                ) as resp,
            ):
                if resp.status == 409:
                    # Log challenged or logged-out sessions distinctly because operator intervention
                    # can restore them.
                    log.error(
                        "roster read refused for room %s: the instagram session is "
                        "checkpointed or logged out — a human has to clear it, and "
                        "every room-scoped tool stays unavailable until they do",
                        room_id,
                    )
                    return Roster(available=False)
                if resp.status != 200:
                    log.warning(
                        "roster read for room %s returned HTTP %s", room_id, resp.status
                    )
                    return Roster(available=False)
                body = await resp.json()
        except Exception:
            # Transport failures, timeouts and invalid JSON all mean membership is unavailable.
            log.warning("roster read failed for room %s", room_id, exc_info=True)
            return Roster(available=False)

        if not isinstance(body, dict):
            log.warning("roster read for room %s returned a non-object body", room_id)
            return Roster(available=False)
        rows = body.get("members")
        if not isinstance(rows, list):
            log.warning(
                "roster read for room %s carried no members list", room_id
            )
            return Roster(available=False)

        members: list[frozenset[str]] = []
        for row in rows:
            fbid = fbid_form(row.get("fbid")) if isinstance(row, dict) else ""
            if not fbid:
                # Reject partial rosters because an omitted member could bypass audience checks.
                log.error(
                    "roster read for room %s carried a member with no fbid — "
                    "refusing the whole roster rather than under-report the room",
                    room_id,
                )
                return Roster(available=False)
            # Keep only the messaging fbid because public Instagram IDs cannot address mentions.
            members.append(frozenset({fbid}))

        if not members:
            # An empty group result cannot establish membership because a group includes another
            # account.
            log.warning(
                "roster read for room %s returned no members at all; unavailable",
                room_id,
            )
            return Roster(available=False)
        title = body.get("title")
        return Roster(available=True, members=tuple(members),
                      room_name=title if isinstance(title, str) else "")
