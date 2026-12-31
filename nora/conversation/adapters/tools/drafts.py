"""Nora's way to show somebody the words before she says them in another room."""

from __future__ import annotations

import logging

from nora.agent.markdown import render_markdown
from nora.agent.relay import Refusal
from nora.agent.toolkit.results import _record
from nora.agent.toolkit.transcript import _strip_media_markers
from nora.conversation.domain.drafts import DRAFT_MAX_CHARS, DraftRoom, NewDraft
from nora.domain.identity import room_handle
from nora.domain.lineage import room_key
from nora.domain.models import EditTarget
from nora.domain.spoken import said_in_call

log = logging.getLogger("nora.tools")

_UNAVAILABLE = (
    "No draft was saved. Say you cannot prepare one right now, and that nothing was sent."
)


def _make_draft_create(deps):
    metrics, relay = deps.metrics, deps.relay

    async def draft_create(room: str, text: str) -> dict:
        """Save the exact words for another room until the asker approves them in the portal.
        Call this when somebody asks to see or approve a message before it is sent.

        Nothing is sent now. Once they approve, the words go to that room as they
        are, under the asker's name. A new draft for the same room replaces the
        one still waiting. You MUST answer here with message_send afterwards.

        Returns `status`: ok, refused, ambiguous or unavailable, with a `note` on
        what to tell them.

        Args:
            room: Destination room ID from room_list.
            text: The words as they will appear, in plain text without Markdown.
        """
        result = await _create(room, text)
        _record(metrics, "draft_create", result["status"], chars=len(text or ""))
        return result

    async def _line() -> int | None:
        """The message this is asked in, None where it was not recorded."""
        message = deps.message
        if message is None:
            return None
        found = await deps.store.find_edited(
            conversation_id=message.conversation_id, sender_id=message.sender_id,
            target=EditTarget(message_id=message.message_id or "", sent_ts=message.timestamp))
        return found.id if found is not None and not found.is_nora else None

    async def _create(room: str, text: str) -> dict:
        if relay is None or relay.drafts is None:
            return {"status": "unavailable", "note": _UNAVAILABLE}
        if deps.relay_turn or (deps.grant is not None and "draft_create" not in deps.grant):
            return {"status": "refused",
                    "note": "This turn cannot prepare words for another room. Answer here."}
        words = render_markdown(_strip_media_markers(text or "")).text.strip()
        if len(words) > DRAFT_MAX_CHARS:
            return {"status": "refused",
                    "note": f"Keep a draft within {DRAFT_MAX_CHARS} characters. Nothing was saved."}
        cleared = await relay.clear_to_send(
            room=room, text=words, requester=deps.relay_requester,
            from_platform=deps.relay_platform, from_conversation_id=deps.conversation_id,
            draft=True,
            # What was said aloud is a reading of sound, and never counts as the asker's own words.
            asked=deps.message.body if deps.message is not None
            and not said_in_call(deps.message.raw) else "")
        if isinstance(cleared, Refusal):
            return cleared.answer
        if render_markdown(cleared.outbound).text != cleared.outbound:
            return {"status": "refused",
                    "note": "Those words would change when sent. Write them in plain text, "
                            "without Markdown. Nothing was saved."}
        source, to = cleared.source, cleared.destination
        try:
            await relay.drafts.add(NewDraft(
                asker=cleared.requester.person_id, said_as=cleared.requester.name,
                source=DraftRoom(source.platform, source.primary_id),
                room=DraftRoom(to.platform, to.primary_id), text=words, message=await _line(),
                sources=cleared.sources.to_json()),
                now=deps.now_fn())
        except Exception as exc:  # noqa: BLE001 — never claimed as saved, and never logged
            log.error("draft_create failed: %s", type(exc).__name__)
            return {"status": "unavailable", "note": _UNAVAILABLE}
        return {
            "status": "ok",
            "room": room_handle(room_key(to.platform, to.primary_id)),
            "text": words,
            "note": "Nothing was sent. The words wait for the asker in the portal for a day, "
                    "and go out only if they approve them there. What became of them shows "
                    "there, beside the draft. Tell them so. Never say it was sent unless you "
                    "looked: transcript_read(room=...) shows what that room heard.",
        }

    return draft_create
