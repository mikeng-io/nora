"""Compare after custody so both versions contain handles. A newer edit with unchanged text is still
written, because Signal addresses the next edit by its timestamp; only a true duplicate writes
nothing. Changed mentions alone count as a change. A failed write ends as `audit_refused` and never
raises."""

from __future__ import annotations

import logging
from typing import Any, Literal

from nora.domain.models import EditedMessage, NormalizedMessage
from nora.domain.ports import RecordStore

log = logging.getLogger("nora.ingest.edit_record")

#: `recorded_unchanged` is written but changes nothing a reader sees; the
#: pipeline counts it `edit_unchanged` and stops there.
EditRecordOutcome = Literal[
    "recorded", "recorded_unchanged", "edit_unchanged", "audit_refused",
]


async def run(
    *, message: NormalizedMessage, original: EditedMessage, audit: RecordStore,
    metrics: Any, tx_hook: Any = None, answered_as: NormalizedMessage | None = None,
    decision: Any = None,
) -> EditRecordOutcome:
    same_text = (message.body or "") == (original.body or "")
    same_mentions = (
        original.mentions is None
        or (message.edit_of is not None and not message.edit_of.mentions_known)
        or message.mentions == original.mentions
    )
    unchanged = same_text and same_mentions
    if unchanged and message.timestamp == (original.edited_ts or original.ts):
        return "edit_unchanged"
    inner = (
        None if tx_hook is None or unchanged else
        lambda conn, row_id: tx_hook(
            conn, row_id, {
                "message": answered_as or message,
                "person": None,
                "absorbed": True,
                "decision": decision,
                "unit": None,
                "row_id": None,
                "relink": False,
            })
    )
    try:
        await audit.append_edit(message_id=original.id, message=message, tx_hook=inner)
    except Exception as exc:  # noqa: BLE001 — its text can name the sender
        log.error("edit append failed: %s", type(exc).__name__)
        metrics.inc("nora_errors_total", stage="edit_record", platform=message.platform)
        return "audit_refused"
    return "recorded_unchanged" if unchanged else "recorded"
