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


def says_whether_it_opens_once(
    platform: sa.ColumnElement[Any], raw_json: sa.ColumnElement[Any],
) -> sa.ColumnElement[bool]:
    """False for a message of WhatsApp's from before its bridge said so: a picture that was meant
    to open a single time cannot be told from the others there."""
    return sa.or_(platform != "whatsapp", sa.func.coalesce(raw_json, "").contains('"view_once"'))
