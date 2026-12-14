"""Check room admission before audit because storing denied messages would defeat the policy. Check
senders afterward because unknown senders in allowed rooms must remain visible for adoption. A
direct message is in scope only from a person in identity.toml. Every denial is counted."""

from __future__ import annotations

import logging
from typing import Any

from nora.access import IdentityAccess
from nora.domain.models import NormalizedMessage
from nora.policy import Policy

log = logging.getLogger("nora.ingest.scope")


async def run(
    *, message: NormalizedMessage, policy: Policy, access: IdentityAccess,
    metrics: Any,
) -> bool:
    """Return True if this conversation is allowlisted and ingest may continue."""
    if (
        message.conversation_type == "dm"
        and await access.resolve_account(message.platform, message.sender_id) is None
    ):
        metrics.inc("nora_denied_conversations_total", platform=message.platform)
        # No sender id in the line: it is somebody's number, and they are
        # nobody Nora knows.
        log.warning(
            "direct message from somebody not in identity.toml (platform=%s) — "
            "not recorded, not answered", message.platform,
        )
        return False
    if policy.conversation(message.platform, message.conversation_id) is not None:
        return True
    metrics.inc("nora_denied_conversations_total", platform=message.platform)
    # A 1:1 chat's id is the person's number, so it is named "dm" here: the
    # operator admits a known person's DM by the id identity.toml already holds.
    where = "dm" if message.conversation_type == "dm" else message.conversation_id
    log.warning(
        "message from a conversation that is not in policy.toml "
        "(platform=%s conversation_id=%s) — not recorded, not answered. "
        "Run `nora groups` to see its name beside this id.",
        message.platform,
        where,
    )
    return False
