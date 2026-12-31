"""Relay under the requester's name only within a shared unit. Verify authority independently in the
destination because its audience can differ. Use guarded delivery because direct sends bypass
disclosure checks and leave no message row in the destination."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any

from ..domain.identity import room_handle
from ..domain.lineage import PORTAL, ROW, Lineage, room_key, unresolved
from ..domain.managed import Verdict
from ..domain.models import PersonRef
from ..domain.room_hold import HoldLost
from ..domain.self_presence import KnownRoom, TransportState, platform_name
from ..language.presence_render import state_phrase
from ..memory import looked_up
from ..policy import Conversation, Policy
from .before_sending import BeforeSending
from .egress import internal_span, kept_from, scan_reply
from .markdown import render_markdown

log = logging.getLogger("nora.agent.relay")

RELAY_METRIC = "nora_relay_total"
#: The ends of a relay's turn that prove the room heard nothing: it never tried the platform, or
#: it was not run. Any other but `sent` is not known.
UNSENT = "failed_unsent"
_NOTHING_SAID = frozenset({UNSENT, "failed_policy"})


def failed_as(outcome: str, kind: str, deliverer: Any) -> str:
    """How a turn that delivered nothing ended: a relay's that never tried the platform, as when
    a guard refused its words, proves it. One cut off by its deadline proves nothing: its send may
    still be under way."""
    unsent = kind == "relay" and (deliverer is None or not deliverer.attempted)
    return UNSENT if unsent and outcome != "failed_timeout" else outcome


def not_known(platform: str, conversation_id: str) -> Lineage:
    """What does not say where it is from stays in the room it was made in."""
    return Lineage.of({ROW: (unresolved(room_key(platform, conversation_id)),)})


def _key(name: str) -> str:
    return " ".join(name.split()).casefold()


@dataclass(frozen=True)
class Refusal:
    """Why nothing may be passed on: a code, and what the model is told."""

    code: str
    answer: dict


@dataclass(frozen=True)
class Cleared:
    """A relay every check that needs no transport allowed: both rooms, the words under the
    requester's name, and what Nora looked up for them."""

    source: Conversation
    destination: Conversation
    requester: PersonRef
    outbound: str
    sources: Lineage


class Relay:
    """Resolve a destination by label and verify delivery gates using process-wide collaborators."""

    def __init__(
        self,
        *,
        policy: Policy,
        access: Any,
        sending: BeforeSending,
        speak: Any = None,
        slots: Any = None,
        occasion_for: Any = None,
        transport: Callable[[str], Awaitable[TransportState]],
        metrics: Any = None,
        content_checks: bool = True,
        drafts: Any = None,
    ) -> None:
        self._content_checks = content_checks
        # Where words wait for their asker's approval (`SqlDrafts`); None while drafts are off.
        self.drafts = drafts
        self._policy = policy
        self._access = access
        self._sending = sending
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

    def _refuse(self, outcome: str, note: str) -> Refusal:
        self._count(outcome)
        return Refusal(outcome, {"status": "refused", "note": note})

    async def _room_admission(
        self, destination: Conversation, requester: PersonRef
    ) -> Refusal | None:
        """The selected backend's room gate: the refusal on a deny, `None` on an allow."""
        verdict = await self._access.permitted(
            platform=destination.platform,
            conversation_id=destination.primary_id,
            person_id=requester.person_id,
        )
        if verdict.allowed:
            return None
        if verdict.verdict is Verdict.UNAVAILABLE:
            return Refusal("access_unavailable", {
                "status": "unavailable",
                "note": "I can't check whether you're in that room right now. "
                        "Say it didn't go rather than guessing.",
            })
        return self._refuse(
            "not_allowed_there",
            "They're not in that room themselves, so I won't speak into it for "
            "them. Say so plainly.",
        )

    def _find(self, room: str, *, unit: str) -> tuple[Conversation, ...]:
        """Resolve only within this unit, using the room tools' shared resolver."""
        # Local import: tools declares Relay and owns the shared name resolver.
        from nora.agent.toolkit.rooms import _rooms_called

        candidates = tuple(c for c in self._policy.rooms() if c.unit == unit)
        known = tuple(KnownRoom(
            platform=c.platform, label=c.label, conversation_id=c.primary_id,
            here=False, state="unknown", channel_name=c.channel_name,
        ) for c in candidates)
        called = {(r.platform, r.conversation_id) for r in _rooms_called(known, room)}
        if called:
            return tuple(c for c in candidates if (c.platform, c.primary_id) in called)
        # Unknown names and another unit's room take the same refusal without consulting it.
        wanted = _key(room)
        return tuple(c for c in candidates if wanted and wanted in {
            _key(c.platform), _key(platform_name(c.platform)),
        })

    def _refused_before(self, body: str, from_platform: str, draft: bool) -> Refusal | None:
        """The refusals that need no room: nothing to say, or said in the portal and no draft."""
        if not body:
            return self._refuse(
                "empty", "There was nothing to pass on. Say so rather than sending nothing."
            )
        if from_platform == PORTAL and not draft:
            # Only words their holder approved leave a portal room: relaying comes later.
            return self._refuse(
                "from_portal", "I can't pass things on from here yet. Say so plainly.",
            )
        return None

    async def may_draft(
        self, room: str, requester: PersonRef | None, *,
        from_platform: str, from_conversation_id: str,
    ) -> bool:
        """Whether words for this room could be prepared for `requester`, by the room gates of a
        draft (`clear_to_send`)."""
        await self._policy.refresh()
        source = self._policy.conversation(from_platform, from_conversation_id)
        if self.drafts is None or requester is None or source is None:
            return False
        found = self._find(room, unit=source.unit)
        return len(found) == 1 and bool(found[0].label.strip()) and (await self._access.permitted(
            platform=found[0].platform, conversation_id=found[0].primary_id,
            person_id=requester.person_id)).allowed

    async def clear_to_send(
        self,
        *,
        room: str,
        text: str,
        requester: PersonRef | None,
        from_platform: str,
        from_conversation_id: str,
        draft: bool = False,
        asked: str = "",
        sources: Lineage | None = None,
    ) -> Cleared | Refusal:
        """Check `requester` may say `text` in the named room of the source unit, whatever the
        state of its platform. `draft`: they approve these words, asked for in the message `asked`.
        `sources`: what Nora had looked up for words that were kept; None is what this pass did."""
        body = (text or "").strip()
        if (refused := self._refused_before(body, from_platform, draft)) is not None:
            return refused
        if requester is None:
            return self._refuse(
                "unmapped",
                "I don't know who you are well enough to pass something on in your "
                "name. Say you can't, and do not send it unattributed.",
            )

        await self._policy.refresh()  # both rooms are of one unit as it is now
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
            return Refusal("ambiguous_room", {
                "status": "ambiguous",
                "rooms": [room_handle(room_key(c.platform, c.primary_id)) for c in matches],
                "note": "Several rooms fit that. Ask which room they mean; "
                        "nothing was sent.",
            })
        destination = matches[0]
        if draft and not destination.label.strip():
            # They approve it by the room's name, so one without a name cannot be shown to them.
            return self._refuse(
                "unnamed_room",
                "That room has no name I could show them, so I can't prepare words for it. Say so.",
            )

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
        if kind := (self._held_back(outbound, destination, asked) if draft else
                    internal_span(outbound)
                    or scan_reply(outbound, content_checks=self._content_checks)):
            log.warning("relay blocked by egress scan (%s)", kind)
            return self._refuse(
                "egress_blocked",
                "There's something in that I can't repeat into another room. Say so.",
            )
        if sources is None:
            sources = looked_up(frozenset(
                {*source.ids, *(room_key(source.platform, ref) for ref in source.ids)}))
        if sources is None:  # Nothing gathers it here, so it is not known.
            sources = not_known(source.platform, source.primary_id)
        refused = await self._not_open_there(destination, sources)
        return refused or Cleared(source, destination, requester, outbound, sources)

    async def _not_open_there(self, room: Conversation, sources: Lineage) -> Refusal | None:
        """The refusal where somebody in `room` may not know `sources`, or nobody can tell."""
        answer = await self._sending.there(room.platform, room.primary_id, sources)
        if answer == "closed":
            return self._refuse(
                "not_open_there",
                "Not everybody in that room may know what you looked up in this turn, so nothing "
                "you write now can go there, however it is worded. Tell them they can say it "
                "there themselves, or ask you again for a message that leaves it out.",
            )
        if answer == "unsure":
            self._count("people_unread")
            return Refusal("people_unread", {
                "status": "unavailable",
                "note": "I can't check right now who is in that room, so nothing was sent. "
                        "Say it didn't go rather than guessing.",
            })
        return None

    def _held_back(self, words: str, room: Conversation, asked: str) -> str | None:
        """Why words Nora wrote may not be read by everyone in `room`, or None."""
        return (internal_span(words)
                or kept_from(words, location=room.location, asked=asked)
                or scan_reply(words, content_checks=self._content_checks))

    def may_show(
        self, words: Iterable[str], *, platform: str, conversation_id: str, asked: str,
    ) -> bool:
        """Whether everyone in this room may read each of `words`, by the guards of a draft that
        goes there. `asked` is the message in which somebody asked for them."""
        room = self._policy.conversation(platform, conversation_id)
        held = None if room is None else next(
            filter(None, (self._held_back(text, room, asked) for text in words)), None)
        if held is not None:
            log.warning("offer blocked by egress scan (%s)", held)
        return room is not None and held is None

    async def _down(self, destination: Conversation) -> dict | None:
        """What to say when the destination's platform is not up, else None."""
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
        return None

    async def say_approved(
        self, *, room: str, text: str, requester: PersonRef, from_platform: str,
        from_conversation_id: str, sources: Lineage, say: Callable[[Cleared], Awaitable[str]],
    ) -> str:
        """Relay words their requester approved: the same checks as `send`, made again now, then
        `say` in the destination's slot, with no model. What `say` returned, else why it was not
        asked: a refusal's code, `transport_down` or `busy`."""
        cleared = await self.clear_to_send(
            room=room, text=text, requester=requester, from_platform=from_platform,
            from_conversation_id=from_conversation_id, draft=True, sources=sources)
        if isinstance(cleared, Refusal):
            return cleared.code
        destination = cleared.destination
        if await self._down(destination) is not None:
            return "transport_down"
        key = (destination.platform, destination.primary_id)
        hold = None if self._slots is None else await self._slots.try_acquire(key)
        if hold is None:
            return "busy"
        try:
            outcome = await hold.run(say(cleared))
        except HoldLost:
            # Words that reached the platform may have been heard; without them the room was busy.
            outcome = "hold_lost" if hold.spoke else "busy"
        finally:
            await self._slots.release_and_dispatch(key)
        self._count("ok" if outcome == "sent" else "failed")
        return outcome

    async def _end_draft(
        self, room: Conversation, requester: PersonRef, text: str, outcome: str,
    ) -> None:
        """A draft of words that went out, or may have, must not say them again."""
        if self.drafts is None or outcome in _NOTHING_SAID:
            return
        try:
            person = requester.person_id
            await self.drafts.said(
                frozenset({person, *await self._access.former_persons(person)}),
                room.platform, room.primary_id, render_markdown(text).text, known=outcome == "sent")
        except Exception as exc:  # noqa: BLE001 — the relay is over; never log the words
            log.error("draft not ended after its relay: %s", type(exc).__name__)

    async def send(
        self, *, room: str, text: str, requester: PersonRef | None, from_platform: str,
        from_conversation_id: str,
    ) -> dict:
        """Relay `text` into the named room of the source unit, as `requester`."""
        cleared = await self.clear_to_send(
            room=room, text=text, requester=requester, from_platform=from_platform,
            from_conversation_id=from_conversation_id)
        if isinstance(cleared, Refusal):
            return cleared.answer
        destination = cleared.destination
        if (down := await self._down(destination)) is not None:
            return down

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
            try:
                outcome = await hold.run(self._speak(
                    self._occasion_for(
                        destination=destination,
                        requester=cleared.requester,
                        text=cleared.outbound,
                        from_platform=from_platform,
                        sources=(cleared.sources,),
                    )
                ))
            except HoldLost:
                outcome = "hold_lost" if hold.spoke else UNSENT
            await self._end_draft(destination, cleared.requester, text, outcome)
        except BaseException:
            await self._end_draft(destination, cleared.requester, text, "")
            raise
        finally:
            # One call in a `finally` (the tag path's and the tick's rule): a
            # turn that dies must not strand whatever queued behind it.
            await self._slots.release_and_dispatch(key)

        if outcome != "sent":
            self._count("failed")
            if outcome not in _NOTHING_SAID:
                return {
                    "status": "unavailable",
                    "note": "It may or may not have reached that room. Say you can't tell. Do not "
                            "send it again.",
                }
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
