"""The erasing of a group that is under way: empty before one begins and after it is done."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.infra.sql.metadata import METADATA


def _texts(name: str, **more: object) -> sa.Column[list[str]]:
    return sa.Column(name, pg.ARRAY(sa.Text), nullable=False, **more)  # type: ignore[arg-type]


# What names the unit is read once and kept here, because the rows it was read from go too. The
# triggers of the append-only tables let a row go only while its unit stands here.
UNIT_ERASURE = sa.Table(
    "unit_erasure", METADATA,
    sa.Column("unit", sa.Text, primary_key=True),
    _texts("names"),
    _texts("rooms"),
    _texts("chats"),
    _texts("guilds"),
    # Of all bytes its rows named, whoever else may name them too.
    _texts("hashes", server_default="{}"),
    sa.Column("erased", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("begun_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
)
