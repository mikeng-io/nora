"""Resolve in memory before storing to avoid a second write per message. Continue on missing
mappings but count them because the display-name fallback can conceal a failure. The row preserves
the person ID across counter resets on restart. A rejected reload keeps the old mapping."""

from __future__ import annotations

import logging
from typing import Any

from nora.access import IdentityAccess
from nora.domain.models import NormalizedMessage, PersonRef
from nora.persons import sanitize_unmapped

log = logging.getLogger("nora.ingest.identity")


async def run(
    *, message: NormalizedMessage, access: IdentityAccess, metrics: Any
) -> PersonRef | None:
    """Return the mapped person, or `None` if the sender is unmapped."""
    person = await access.resolve_ref(message.platform, message.sender_id)
    if person is None:
        metrics.inc("nora_unmapped_senders_total", platform=message.platform)
        # Redacted: the raw id is already in the message row's `raw_json`, and
        # `nora persons pending` is where the operator gets a pasteable copy.
        # Logs are a separate exposure surface and do not need it.
        log.warning(
            "unmapped sender (platform=%s sender=%s) — no person_id, so nothing "
            "keyed by one is written for them; check identity.toml and its reload outcome",
            message.platform,
            sanitize_unmapped(message.sender_id),
        )
    return person
