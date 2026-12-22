"""The chat's way to turn one's own face recognition off."""

from __future__ import annotations

import logging

from nora.agent.toolkit.results import _record

log = logging.getLogger("nora.tools")

_REFUSED = (
    "I cannot tell who sent this, so nothing changed. Say that the person has to ask in a "
    "message of their own."
)
_UNAVAILABLE = (
    "Recognition could not be turned off just now, so it may still be on. Say so and offer to "
    "try again; do not say it is off."
)


def _make_recognition_cancel(deps):
    metrics = deps.metrics
    turn_off = deps.recognition_off
    room = deps.room

    async def recognition_cancel() -> dict:
        """Turn face recognition off for whoever sent this message. Call this when
        somebody asks you not to recognise them in pictures.

        It covers the sender only, never someone they name: that person has to ask
        for themselves. What was learned of the sender's face is deleted. It
        cannot be turned on again from chat.

        Returns `status`: ok, refused or unavailable, with a `note` on how to
        report it."""
        tagger = room.tagger
        if turn_off is None:
            _record(metrics, "recognition_cancel", "unavailable", reason="unwired")
            return {"status": "unavailable", "note": _UNAVAILABLE}
        if tagger is None:
            _record(metrics, "recognition_cancel", "refused", reason="no_tagger")
            return {"status": "refused", "note": _REFUSED}
        try:
            await turn_off(tagger.person_id)
        except Exception as exc:  # noqa: BLE001 - the transaction is undone; nothing is claimed
            log.error("recognition_cancel failed: %s", type(exc).__name__)
            _record(metrics, "recognition_cancel", "unavailable", reason="failed")
            return {"status": "unavailable", "note": _UNAVAILABLE}
        _record(metrics, "recognition_cancel", "ok")
        return {
            "status": "ok",
            "person": tagger.name,
            "note": f"{tagger.name} is no longer recognised in pictures, in any group, and what "
            "was learned of their face is deleted. This covers nobody else. A picture is still "
            "described as before, without their name.",
        }

    return recognition_cancel
