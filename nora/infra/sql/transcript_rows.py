"""Project SQL transcript rows and reaction folds into domain values."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Mapping, Sequence
from typing import Any

from nora.domain.models import (
    DeliveryStatus,
    RowEdit,
    RowReactions,
    TranscriptRow,
)
from nora.domain.observation_fold import StoredObservation


def _stored_from_json(d: dict[str, Any]) -> StoredObservation | None:
    """Flag unreadable observations as partial because skipping them overstates coverage."""
    from nora.infra.sql.observations import _row_to_stored
    try:
        return _row_to_stored(d)
    except (ValueError, TypeError, KeyError):
        return None


def with_reactions(
    rows: Sequence[TranscriptRow], states: Mapping[int, RowReactions],
) -> list[TranscriptRow]:
    """Attach the grouped reaction fold after transcript selection because counts depend on
    multiple rows.
    """
    return [
        dataclasses.replace(r, reactions=states.get(r.id)) if r.id in states else r
        for r in rows
    ]


def transcript_row(r: Any) -> TranscriptRow:
    """Pair the newest body with its edit metadata while retaining the original envelope for
    message provenance.
    """
    edited = r.edit_ts is not None
    return TranscriptRow(
        id=r.id,
        sender_id=r.sender_id,
        sender_name=r.sender_name,
        ts=r.ts,
        body=r.edit_body if edited else r.body,
        is_nora=bool(r.is_nora),
        delivery_status=DeliveryStatus(r.delivery_status),
        raw_json=r.raw_json,
        quoted_ts=r.quoted_ts,
        media_json=r.media_json,
        unit=getattr(r, "unit", None),
        external_files_json=r.external_files_json,
        person_id=r.person_id,
        turn_id=r.turn_id,
        mention_persons=tuple(json.loads(r.mention_persons_json or "[]")),
        edit=(RowEdit(ts=r.edit_ts, was=r.body, raw_json=r.edit_raw_json) if edited else None),
    )
