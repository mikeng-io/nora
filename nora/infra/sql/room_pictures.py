"""Which pictures people sent in group rooms still show whoever Nora recognised in them: one rule
for the look at one, the write of a name and every read of it. What a room still shows is the
gallery's rule; this one only asks for less."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import sqlalchemy as sa

from nora.domain.media import FILES_STAY
from nora.infra.sql.cognitive_graph_schema import MEDIA_ITEM, REGISTRY
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.schema import FACE_REFERENCE, FACE_WEIGHED, MESSAGE_EDIT, MESSAGES
from nora.infra.sql.sent_media import (
    CARRIED,
    DIGEST,
    is_a_picture,
    is_readable,
    readable_messages,
)

_I, _M = MEDIA_ITEM.c, MESSAGES.c

#: The longest a picture may wait for its look; one from before that is never looked at.
TOO_OLD = timedelta(days=3)
#: In `face_weighed`, a room's picture that could not be looked at, and never will be.
NOT_SEEN = "unavailable"
#: Before what was known, where somebody whose face is held could not be read: looked at again
#: once something else is known.
PARTLY = "partly:"


def unseen(known: Any) -> sa.ColumnElement[bool]:
    """Whether `known` of a weighed picture says that not all of it was checked for everybody."""
    return sa.or_(known.in_(("", NOT_SEEN)), known.startswith(PARTLY))


def named_in_rooms(*which: Any) -> sa.Select[Any]:
    """The pictures of group rooms that `which` selects and a room still shows, without videos;
    one that a message carries twice comes twice. Where an edit can take a picture off, one of an
    edited message is not among them."""
    r = REGISTRY.c
    taken_off = sa.and_(_M.platform.not_in(sorted(FILES_STAY)),
                        sa.exists().where(MESSAGE_EDIT.c.message_id == _M.id))
    return sa.select(
        _I.graph_id, _I.unit, _I.sha256, _I.media_type, _I.message_id, _M.ts, _M.platform,
        _M.conversation_id,
    ).select_from(MEDIA_ITEM.join(MESSAGES, sa.and_(
        _M.id == _I.message_id, _M.unit == _I.unit)).join(CARRIED, _I.sha256 == DIGEST)).where(
        # The message's own rule stays beside its table: nested deeper it would ask of any message.
        *readable_messages(), is_readable(), is_a_picture(), ~taken_off,
        _M.conversation_type == "group", _I.state == "live", _I.media_type.like("image/%"),
        graph_visible(MEDIA_ITEM),
        sa.exists().where(r.unit == _I.unit, r.id == _I.graph_id, r.state == "live"), *which)


def looked_at(shown: Any, now: Any) -> tuple[sa.ColumnElement[bool], sa.ColumnElement[bool]]:
    """Of `named_in_rooms` beside `FACE_WEIGHED`: whether it was not all checked, null before any
    look, and whether a look is still to come: recent at `now`, in a unit that knows somebody."""
    w = FACE_WEIGHED.c
    return (
        sa.case((w.graph_id.is_not(None), unseen(sa.func.coalesce(w.known, "nobody")))),
        sa.and_(sa.func.to_timestamp(shown.ts / 1000.0) > now - TOO_OLD,
                sa.exists().where(FACE_REFERENCE.c.unit == shown.unit)),
    )
