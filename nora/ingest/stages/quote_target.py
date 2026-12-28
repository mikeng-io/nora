"""Rewrite Signal revision timestamps before resolving quotes because the transcript keeps edits
under the original timestamp. An exact match is never moved. A lookup failure can lose threading
but must not lose the reply."""

from __future__ import annotations

import dataclasses
import logging
from typing import Any

from nora.domain.models import NormalizedMessage
from nora.domain.ports import RecordStore

log = logging.getLogger("nora.ingest.quote_target")


async def run(
    *, message: NormalizedMessage, record_store: RecordStore, metrics: Any,
) -> NormalizedMessage:
    quote = message.quote
    # Limit revision lookup to Signal because other platforms already quote the parent's own
    # timestamp.
    if message.platform != "signal" or quote is None or not quote.quoted_ts:
        return message
    try:
        ts = await record_store.quoted_ts_of(
            conversation_id=message.conversation_id, ts=quote.quoted_ts,
        )
    except Exception:
        log.exception("quote target lookup failed; keeping the quote as sent")
        metrics.inc("nora_errors_total", stage="quote_target", platform=message.platform)
        return message
    if ts == quote.quoted_ts:
        return message
    return dataclasses.replace(message, quote=dataclasses.replace(quote, quoted_ts=ts))
