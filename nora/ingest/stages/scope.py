"""Check room admission before audit because storing denied messages would defeat the policy. Check
senders afterward because unknown senders in allowed rooms must remain visible for adoption. No
private message is in scope, whatever the policy lists. Every denial is counted."""

from __future__ import annotations

import logging
from typing import Any

from nora.domain.models import NormalizedMessage
from nora.policy import Policy

log = logging.getLogger("nora.ingest.scope")


async def run(*, message: NormalizedMessage, policy: Policy, metrics: Any) -> bool:
    """Return True if this conversation is allowlisted and ingest may continue."""
    if message.conversation_type == "dm":
        metrics.inc("nora_denied_conversations_total", platform=message.platform)
        # A listed room may be viewed by others in its unit, so a private message is never
        # recorded into one. No id in the line: a private chat's id is somebody's number.
        log.warning(
            "private message (platform=%s) — not recorded, not answered", message.platform,
        )
        return False
    if policy.conversation(message.platform, message.conversation_id) is not None:
        return True
    metrics.inc("nora_denied_conversations_total", platform=message.platform)
    log.warning(
        "message from a conversation that is not in policy.toml "
        "(platform=%s conversation_id=%s) — not recorded, not answered. "
        "Run `nora groups` to see its name beside this id.",
        message.platform,
        message.conversation_id,
    )
    return False
