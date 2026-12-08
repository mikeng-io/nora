"""`InstagramRoster` reads Instagram group members through the bridge."""

from __future__ import annotations

import logging
import urllib.parse

import aiohttp

from ...domain.ports import Roster
from ...infra.trace_propagation import propagation_headers
from .ids import fbid_form

log = logging.getLogger("nora.instagram.roster")

# Matches `DiscordRoster`'s and `SignalRoster`'s budget, for their reason: two
# failed reads still fit inside a single model round trip, which is the unit a
# wedged dependency has to stay cheap relative to. Deliberately LOWER than the
# 10 s `send`/`react` use — nobody is waiting on a reaction, and somebody is
# waiting on this.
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
        """The members of the thread `conversation_id`, or `available=False`."""
        # `.strip()` on a non-str raises, and this line is OUTSIDE the try
        # below — so a caller handing a non-string conversation_id would take
        # `roster()` out through an AttributeError, which the port forbids
        # outright ("It must never raise — the caller is a tool inside a live
        # turn"). Both call sites happen to wrap it today; that is their
        # belt, not this module's braces.
        room_id = conversation_id.strip() if isinstance(conversation_id, str) else ""
        if not room_id:
            # A wiring fault, not an empty room, and it must not reach the
            # network. An empty
            # id would build `/threads//members`, which the bridge's router
            # CLEANS and redirects — so aiohttp would follow it and read a 404
            # for a different path. That is a confusing failure to debug and an
            # even worse one to mistake for "this thread has no members".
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
                    # The session is checkpointed or logged out. Its own log
                    # line because it is the one failure a human can fix, and
                    # the one an operator will be looking for when every
                    # room-scoped tool has gone quiet on Instagram at once.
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
            # Never raises — see the module docstring. `aiohttp` raises for an
            # unreachable bridge, a timeout AND a body that is not JSON, and
            # all three are the same answer here.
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
                # UNDER-REPORTING is the one direction that is unsafe — a room
                # short by one member is a room the disclosure gate approves
                # without ever seeing the account it should have refused over.
                # The bridge already refuses the whole read rather than send a
                # short list, so reaching here means the two disagree about the
                # shape; refusing again is the only answer that cannot be
                # acted on as a complete room.
                log.error(
                    "roster read for room %s carried a member with no fbid — "
                    "refusing the whole roster rather than under-report the room",
                    room_id,
                )
                return Roster(available=False)
            # ONE id form per member and it is the messaging fbid. See the
            # module docstring for why the igid the bridge also sends is
            # deliberately not in here.
            members.append(frozenset({fbid}))

        if not members:
            # A group Nora is in holds at least one account other than her own,
            # so an empty list is the read having nothing to say, not the room
            # having emptied. The bridge refuses this too; answering
            # `available=True, members=()` here would let «there is nobody
            # here» through on a shape that means «I could not look».
            log.warning(
                "roster read for room %s returned no members at all; unavailable",
                room_id,
            )
            return Roster(available=False)
        return Roster(available=True, members=tuple(members))
