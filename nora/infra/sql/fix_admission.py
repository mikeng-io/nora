"""The one SQL definition of a fix the presence fold admits."""

import sqlalchemy as sa

from nora.domain.presence_events import ADMITTED_FIX_ACCURACY_M, ADMITTED_FIX_WIRE_STATE
from nora.infra.sql.schema import PRESENCE_FIXES


def admitted_fix() -> sa.ColumnElement[bool]:
    """Accurate enough and live: the fold reads no other fix (each reader adds visibility)."""
    fix = PRESENCE_FIXES.c
    return sa.and_(
        fix.accuracy_m <= ADMITTED_FIX_ACCURACY_M, fix.wire_state == ADMITTED_FIX_WIRE_STATE,
    )
