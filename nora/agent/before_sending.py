"""Clearance, asked once more just before something leaves (docs/design/system/read-path.md «Before
something leaves»): may everybody who is in the place now know what it was made from? Every way out
asks here, and what is decided stays in `nora.domain.clearance`."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import replace
from typing import Literal

from nora.access import IdentityAccess
from nora.agent.clearance import Readers
from nora.agent.lineage import LineagePolicy
from nora.agent.room import Room
from nora.domain.clearance import Clearance
from nora.domain.lineage import PORTAL, ROW, Lineage, LiveRoom, room_key, unresolved
from nora.memory import before_the_model

log = logging.getLogger("nora.agent.before_sending")

#: `unsure`: nobody could tell who is there, or what they may know.
Answer = Literal["open", "closed", "unsure"]

#: Who hands something to a platform, and asks here before it goes.
ASKED: frozenset[str] = frozenset({
    "nora.engagement.pipeline",  # a reply
    "nora.app.fire",  # the result of a job, a relay
    "nora.app.proactive_fire",  # a planned message
    "nora.app.draft_send",  # an approved draft, asked about in the relay's checks
})
#: Who hands over only what rests on nothing Nora holds, each with what that is.
RESTS_ON_NOTHING: dict[str, str] = {
    "nora.app.otp": "a one-time code",
    "nora.app.link_notices": "a sign-in message, a fixed text",
    "nora.engagement.stages.command": "what became of a command, told where it was given",
    "nora.engagement.stages.indicate": "a mark that she is at work",
    "nora.app.summons": "a public answer, which is only held here and never sent",
}


class BeforeSending:
    """`room_for` gives a room by its platform and address, for a place the pass is not in."""

    def __init__(
        self, access: IdentityAccess, lineage: LineagePolicy, room_for: Callable[[str, str], Room],
    ) -> None:
        self._access = access
        self._readers = Readers(access, lineage)
        self._room_for = room_for

    async def here(
        self, room: Room, *brought: Lineage, direct: bool = False,
    ) -> Answer:
        """What this pass says in its own `room`, which rests on all that it was shown. While the
        same accounts are there as when it looked, only what it `brought` along is asked about."""
        private = direct and room.platform != PORTAL  # Its people are its holder, not a list.
        now = room if private else await room.look_again()
        if not private and room.accounts is not None:
            if now.accounts is None:
                return "unsure"  # Who was there may have changed, and nobody can say how.
            if now.accounts == room.accounts:
                return await self._ask(brought, now, direct)
        shown = before_the_model()
        if shown is None:
            its = unresolved(room_key(room.platform, room.conversation_id))
            return await self._ask((*brought, Lineage.of({ROW: (its,)})), now, direct)
        if shown.untold and room.accounts and now.accounts and now.accounts - room.accounts:
            # What does not say its sources was told to those who were there: it is not asked again.
            return "closed"
        return await self._ask((*brought, *shown.records), now, direct)

    async def there(
        self, platform: str, conversation_id: str, *sources: Lineage, direct: bool = False,
    ) -> Answer:
        """What rests on `sources` and goes to a place that no pass has looked into."""
        return await self._ask(sources, self._room_for(platform, conversation_id), direct)

    async def who_is_there(self, room: Room, *, direct: bool) -> LiveRoom:
        """Who is in `room` as it was read; in a direct chat, its holder."""
        if not direct or room.platform == PORTAL:
            view = await room.scope()
            # A platform's empty member list is a failed read: somebody is there to deliver to.
            return replace(view.live(), available=view.available and bool(view.people))
        person = await self._access.direct_holder(room.platform, room.conversation_id)
        if person is None:
            return LiveRoom(frozenset(), available=False)
        return LiveRoom(frozenset({person}))

    async def _ask(self, sources: Iterable[Lineage], room: Room, direct: bool) -> Answer:
        """Each is asked about alone, for each is a record of its own."""
        asked = [lineage for lineage in sources if any(lineage.entries())]
        if not asked:
            return "open"
        try:
            live = await self.who_is_there(room, direct=direct)
            _, clearance = await self._readers.clearance_for(
                room.platform, room.conversation_id, live)
        except Exception as error:  # noqa: BLE001 - a look that fails lets nothing out
            log.error("who may know what is to be sent was not read (%s)", type(error).__name__)
            return "unsure"
        answers = {_answer(clearance, lineage) for lineage in asked}
        return "closed" if "closed" in answers else "unsure" if "unsure" in answers else "open"


def _answer(clearance: Clearance, lineage: Lineage) -> Answer:
    raw = lineage.to_json()
    if clearance.permits(raw, origin=None, source=""):
        return "open"
    unsure = clearance.unread or clearance.unsure(raw, origin=None, source="")
    return "unsure" if unsure else "closed"
