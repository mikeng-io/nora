"""What people's messages carried and whom it may be shown to at all: one rule for the files people
sent, the gallery and the small copies. A row is one file at its place in its message."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from nora.domain.media import COVER_ROLE, HANDLE_CHARS, PICTURE_ENDINGS
from nora.infra.sql.attachment_notices import carries_files, files_as_sent
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.graph_revocations import graph_visible, visible_media
from nora.infra.sql.schema import MESSAGE_DELETE, MESSAGE_EDIT, MESSAGES
from nora.infra.sql.vanishing import says_whether_it_opens_once, vanishes

_M = MESSAGES.c
LISTED = files_as_sent()
CARRIED = sa.func.jsonb_array_elements(LISTED).table_valued(
    sa.column("blob", JSONB), with_ordinality="position").render_derived()
BLOB = CARRIED.c.blob
POSITION: sa.ColumnElement[int] = CARRIED.c.position
DIGEST = BLOB["sha256"].astext


def _mime() -> sa.ColumnElement[str]:
    essence = sa.func.split_part(sa.func.coalesce(BLOB.op("->>")("media_type"), ""), ";", 1)
    return sa.func.lower(sa.func.btrim(essence))


def is_a_file() -> sa.ColumnElement[bool]:
    """`nora.domain.media.is_sent_file`, asked of a stored row."""
    mime = _mime()
    name = sa.func.lower(sa.func.btrim(sa.func.coalesce(BLOB.op("->>")("filename"), "")))
    return sa.and_(
        sa.or_(mime == "image/svg+xml", ~mime.op("~")("^(image|video)/")),
        ~name.op("~")(rf"\.({'|'.join(PICTURE_ENDINGS)})$"),
    )


def is_a_picture() -> sa.ColumnElement[bool]:
    """`nora.domain.media.is_sent_picture`, asked of a stored row, of a message that is known not
    to open a single time."""
    mime = _mime()
    sticker = sa.func.strpos(
        sa.func.coalesce(_M.body, ""), sa.literal("[sticker ") + sa.func.left(DIGEST, HANDLE_CHARS))
    return sa.and_(
        mime.op("~")("^(image|video)/."), mime != "image/svg+xml",
        BLOB.op("->>")("role").is_distinct_from(COVER_ROLE), sa.func.coalesce(sticker, 0) == 0,
        says_whether_it_opens_once(_M.platform, _M.raw_json),
    )


def readable_messages() -> list[sa.ColumnElement[bool]]:
    """What a person's message and its file must be for anybody at all to be shown them."""
    r, d = REGISTRY.c, MESSAGE_DELETE.c
    return [
        _M.is_nora == 0, _M.hidden_at.is_(None),
        carries_files(),
        _M.state == "live", _M.exposure == "external", vanishes(_M.raw_json).is_not(True),
        graph_visible(MESSAGES),
        sa.exists().where(r.unit == _M.unit, r.id == _M.graph_id, r.state != "tombstoned"),
        ~sa.exists().where(d.message_id == _M.id, graph_visible(MESSAGE_DELETE, unit=_M.unit)),
        visible_media(DIGEST, unit=_M.unit),
    ]


def newest_edit() -> sa.ScalarSelect[Any]:
    """The envelope of a message's newest edit; NULL when nobody edited it."""
    e = MESSAGE_EDIT.c
    # The newest by arrival, and also one that was itself forgotten: what it took off stays off.
    return sa.select(sa.func.coalesce(e.raw_json, "null")).where(
        e.message_id == _M.id).order_by(e.id.desc()).limit(1).correlate(MESSAGES).scalar_subquery()


def is_readable() -> sa.ColumnElement[bool]:
    """Whether a row names its bytes and its message says whether it was meant to vanish."""
    named = sa.func.coalesce(DIGEST.regexp_match("^[0-9a-f]{64}$"), sa.false())
    return sa.and_(named, vanishes(_M.raw_json).is_not(None))


def sent_pictures(
    files_stay: Collection[str], *which: sa.ColumnElement[bool], edited: bool,
) -> sa.Select[Any]:
    """Every picture and video that anybody may be shown of a room. With `edited`, only those of
    messages an edit may have taken one off, with both envelopes; without, all the others. `which`
    asks for less."""
    touched = sa.and_(_M.platform.not_in(sorted(files_stay)),
                      sa.exists().where(MESSAGE_EDIT.c.message_id == _M.id))
    size = BLOB.op("->>")("size")
    columns: list[Any] = [
        DIGEST.label("sha256"), _mime().label("media_type"),
        # A size nobody can read is told as unknown; the maker's own bounds hold all the same.
        sa.case((size.op("~")("^[0-9]{1,15}$"), sa.cast(size, sa.BigInteger)), else_=0)
        .label("size"),
        sa.func.to_timestamp(_M.ts / sa.literal(1000.0)).label("taken_at"),
    ]
    if edited:
        columns += [_M.platform, _M.raw_json.label("original"), newest_edit().label("edit"),
                    POSITION, sa.func.jsonb_array_length(LISTED).label("held")]
    return sa.select(*columns).select_from(MESSAGES.join(CARRIED, sa.true())).where(
        *readable_messages(), is_readable(), is_a_picture(), touched if edited else ~touched,
        _M.unit.is_not(None),
        sa.or_(_M.conversation_type == "group", _M.direct_owner.is_not(None)), *which)
