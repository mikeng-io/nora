"""Relay under the requester's name only within a shared unit. Verify authority independently in the
destination because its audience can differ. Use guarded delivery because direct sends bypass
disclosure checks and leave no audit row in the destination."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from ..domain.identity import room_handle
from ..domain.lineage import PORTAL, room_key
from ..domain.managed import Verdict
from ..domain.models import PersonRef
from ..domain.room_hold import HoldLost
from ..domain.self_presence import KnownRoom, TransportState, platform_name
from ..language.presence_render import state_phrase
from ..policy import Conversation, Policy
from .egress import internal_span, scan_reply

log = logging.getLogger("nora.agent.relay")

RELAY_METRIC = "nora_relay_total"


def _key(name: str) -> str:
    return " ".join(name.split()).casefold()


class Relay:
    """Resolve a destination by label and verify delivery gates using process-wide collaborators."""

    def __init__(
        self,
        *,
        policy: Policy,
        access: Any,
        speak: Any = None,
        slots: Any = None,
        occasion_for: Any = None,
        transport: Callable[[str], Awaitable[TransportState]],
        metrics: Any = None,
        content_checks: bool = True,
    ) -> None:
        self._content_checks = content_checks
        self._policy = policy
        self._access = access
        # Read current transport state within its deadline. Unknown cannot establish availability.
        self._transport = transport
        # Without destination speech, offline and eval calls return unavailable.
        self._speak = speak
        # The SAME `ConversationSlots` every other path into a conversation
        # holds. A relay speaks into a room that may be mid-turn with somebody
        # else; a second instance would be a second lock and no serialisation.
        self._slots = slots
        self._occasion_for = occasion_for
        self._metrics = metrics

    def _count(self, outcome: str) -> None:
        if self._metrics is not None:
            self._metrics.inc(RELAY_METRIC, outcome=outcome)

    def _refuse(self, outcome: str, note: str) -> dict:
        self._count(outcome)
        return {"status": "refused", "note": note}

    async def _room_admission(
        self, destination: Conversation, requester: PersonRef
    ) -> dict | None:
        """The selected backend's room gate: the refusal on a deny, `None` on an allow."""
        verdict = await self._access.permitted(
            platform=destination.platform,
            conversation_id=destination.primary_id,
            person_id=requester.person_id,
        )
        if verdict.allowed:
            return None
        if verdict.verdict is Verdict.UNAVAILABLE:
            return {
                "status": "unavailable",
                "note": "I can't check whether you're in that room right now. "
                        "Say it didn't go rather than guessing.",
            }
        return self._refuse(
            "not_allowed_there",
            "They're not in that room themselves, so I won't speak into it for "
            "them. Say so plainly.",
        )

    def _find(self, room: str, *, unit: str) -> tuple[Conversation, ...]:
        """Resolve only within this unit, using the room tools' shared resolver."""
        # Local import: tools declares Relay and owns the shared name resolver.
        from nora.agent.toolkit.rooms import _find_room

        candidates = tuple(c for c in self._policy.rooms() if c.unit == unit)
        known = tuple(KnownRoom(
            platform=c.platform, label=c.label, conversation_id=c.primary_id,
            here=False, state="unknown",
        ) for c in candidates)
        found = _find_room(known, room)
        if found is not None:
            return tuple(c for c in candidates if
                         (c.platform, c.primary_id) == (found.platform, found.conversation_id))
        # Only a network with several rooms is ambiguous. Unknown names and
        # another unit's room take the same refusal without consulting it.
        wanted = _key(room)
        return tuple(c for c in candidates if wanted and wanted in {
            _key(c.platform), _key(platform_name(c.platform)),
        })

    def _refused_before(self, body: str, from_platform: str) -> dict | None:
        """The refusals that need no room: nothing to say, or said in the portal."""
        if not body:
            return self._refuse(
                "empty", "There was nothing to pass on. Say so rather than sending nothing."
            )
        if from_platform == PORTAL:
            # Nothing said in a portal room leaves it: relaying from there comes later.
            return self._refuse(
                "from_portal", "I can't pass things on from here yet. Say so plainly.",
            )
        return None

    async def send(
        self,
        *,
        room: str,
        text: str,
        requester: PersonRef | None,
        from_platform: str,
        from_conversation_id: str,
    ) -> dict:
        """Relay `text` into the named room of the source unit, as `requester`."""
        body = (text or "").strip()
        if (refused := self._refused_before(body, from_platform)) is not None:
            return refused
        if requester is None:
            return self._refuse(
                "unmapped",
                "I don't know who you are well enough to pass something on in your "
                "name. Say you can't, and do not send it unattributed.",
            )

        source = self._policy.conversation(from_platform, from_conversation_id)
        if source is None:
            # Ingest admitted this turn from this room, so this is a wiring
            # fault; with no source there is no unit to compare, so refuse.
            log.error(
                "relay refused: source %s/%s is not in policy",
                from_platform, from_conversation_id,
            )
            return self._refuse(
                "unknown_source", "I can't tell which room I'm in well enough to do that."
            )

        # Scoped to the SOURCE's unit from the start: a room belonging to another group is never a
        # candidate, so there is no way to name it and be told no. It does not exist from here.
        matches = self._find(
            room, unit=source.unit,
        )
        if not matches:
            # Not what was asked for: it can be a person's id or name.
            log.warning("relay refused: no such room in unit %r", source.unit)
            return self._refuse(
                "unknown_room",
                "There's no such place I can reach from here. Say so rather than "
                "guessing at one.",
            )
        if len(matches) > 1:
            self._count("ambiguous_room")
            return {
                "status": "ambiguous",
                "rooms": [room_handle(room_key(c.platform, c.primary_id)) for c in matches],
                "note": "Several rooms fit that network. Ask which room they mean; "
                        "nothing was sent.",
            }
        destination = matches[0]

        if (destination.platform, destination.primary_id) == (source.platform, source.primary_id):
            return self._refuse(
                "same_room",
                "That's where we already are: just say it here instead of passing it on.",
            )

        refused = await self._room_admission(destination, requester)
        if refused is not None:
            return refused

        # Build attribution here so model instructions cannot suppress it.
        outbound = f"{requester.name}: {body}"
        if kind := (internal_span(outbound)
                    or scan_reply(outbound, content_checks=self._content_checks)):
            log.warning("relay blocked by egress scan (%s)", kind)
            return self._refuse(
                "egress_blocked",
                "There's something in that I can't repeat into another room. Say so.",
            )

        # Read per call, never cached: a network that was up when the turn began
        # can be down by the time she relays.
        state = await self._transport(destination.platform)
        if state != "up":
            self._count("transport_down")
            log.warning(
                "relay refused: %s transport is %s", destination.platform, state,
            )
            # `reconnecting` is the one state expected to heal on its own, so
            # only there is offering to try later honest.
            later = (
                " It usually comes back by itself, so you can offer to try "
                "again later."
                if state == "reconnecting" else ""
            )
            # The state in `<presence>`'s words, never the adapter's detail: it may name an account.
            return {
                "status": "unavailable",
                "note": f"{state_phrase(destination.platform, state)}, so nothing "
                        "was sent. Tell them here it didn't go; do not say it "
                        f"went or promise it will.{later}",
            }

        if self._speak is None or self._slots is None or self._occasion_for is None:
            self._count("no_adapter")
            return {
                "status": "unavailable",
                "note": "I can't reach that room right now. Say you couldn't send it.",
            }

        # Try the destination lock without waiting so neither room interrupts or blocks the other.
        key = (destination.platform, destination.primary_id)
        hold = await self._slots.try_acquire(key)
        if hold is None:
            self._count("busy")
            return {
                "status": "unavailable",
                "note": "They're mid-conversation with me over there. Say it didn't "
                        "go and they can ask again.",
            }
        try:
            outcome = await hold.run(self._speak(
                self._occasion_for(
                    destination=destination,
                    requester=requester,
                    text=outbound,
                    from_platform=from_platform,
                )
            ))
        except HoldLost:
            outcome = "hold_lost"
        finally:
            # One call in a `finally` (the tag path's and the tick's rule): a
            # turn that dies must not strand whatever queued behind it.
            await self._slots.release_and_dispatch(key)

        if outcome != "sent":
            self._count("failed")
            return {
                "status": "unavailable",
                "note": "I couldn't get that through. Say it didn't send, and do not "
                        "claim it did.",
            }
        self._count("ok")
        return {
            "status": "ok",
            "room": room_handle(room_key(destination.platform, destination.primary_id)),
            "note": "It went to the requested room. Tell the person here which room, "
                    "with message_send.",
        }
