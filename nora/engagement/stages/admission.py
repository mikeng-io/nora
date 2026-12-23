"""Admit before model construction. Only RUN_NOW acquires the slot. The pipeline enqueues after
creating the reaction and releases in finally so the next turn sees the preceding reply. Check every
self alias because an account can arrive under several identifiers."""

from __future__ import annotations

import enum
import logging
from typing import Any

from nora.domain.models import NormalizedMessage
from nora.domain.ports import PlatformIdentity
from nora.tag import Debounce

from ..slots import ConversationSlots, Key

log = logging.getLogger("nora.engagement.admission")


def _where(message: NormalizedMessage) -> str:
    """A direct room's address names its person, so its log lines say only that it is one."""
    return "a direct room" if message.conversation_type == "dm" else message.conversation_id


class Admission(enum.Enum):
    """Represent the four possible admission outcomes."""

    RUN_NOW = "run_now"
    QUEUED = "queued"
    QUEUE_FULL = "queue_full"
    REJECTED = "rejected"


def run(
    *,
    message: NormalizedMessage,
    identity: PlatformIdentity,
    debounce: Debounce,
    slots: ConversationSlots,
    metrics: Any,
    slot_key: Key | None = None,
    note: bool = True,
) -> Admission:
    """RUN_NOW hands the caller an acquired slot to release. QUEUED leaves actual enqueue to the
    caller, and `note=False` the debounce's note of a tag that is not REJECTED."""
    if message.sender_id in identity.aliases:
        log.info("ignoring a trigger from our own account")
        return Admission.REJECTED

    key = (message.platform, message.conversation_id)
    if not debounce.allow(key, note=note):
        log.info("debounced tag in %s", _where(message))
        metrics.inc("nora_tags_debounced_total")
        return Admission.REJECTED

    key = slot_key if slot_key is not None else key
    if slots.held(key):
        depth, maximum = slots.depth(key), slots.maxlen
        if depth >= maximum:
            log.warning(
                "tag_dropped_queue_full in %s (depth=%d, max=%d)",
                _where(message), depth, maximum,
            )
            metrics.inc("nora_tags_dropped_total", reason="queue_full")
            return Admission.QUEUE_FULL
        log.info(
            "tag_queued in %s (depth=%d)", _where(message), depth,
        )
        # Counted the same as a run-now tag: a queued tag IS accepted for
        # handling, just later — dequeue does not pass back through here, so
        # this is the one and only place it is counted.
        metrics.inc("nora_tags_total", platform=message.platform)
        metrics.inc("nora_tags_queued_total")
        return Admission.QUEUED

    slots.acquire(key)
    metrics.inc("nora_tags_total", platform=message.platform)
    return Admission.RUN_NOW
