"""What its sender meant to vanish: a message with a timer, or one that opens a single time."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

#: Signal's names for it, the WhatsApp bridge's and the Instagram bridge's, wherever they stand.
_SAID = (
    "$.** ? (@.expiresInSeconds > 0 || @.viewOnce == true || @.isViewOnce == true"
    " || @.disappearing == true || @.view_once == true || @.one_time == true)"
)


def vanishes(raw_json: sa.ColumnElement[Any]) -> sa.ColumnElement[bool]:
    """Whether the envelope a message was stored with says so; NULL when it cannot be read."""
    return sa.case((
        sa.func.pg_input_is_valid(raw_json, "jsonb"),
        sa.func.jsonb_path_exists(sa.cast(raw_json, JSONB), sa.text(f"'{_SAID}'::jsonpath")),
    ))
