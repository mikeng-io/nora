"""Lineage on the derived stores, against Postgres (migration `0073_lineage`).

Two halves. The BACKFILL: rows written before lineage existed get it from their
own citations, and origin-room-only lineage where a citation cannot be
resolved. The WRITERS: every new note, Standing and culture row gets the same
rule from its store, so the column is never left to a default a reader would
have to guess about.

Fixtures are generated: room ids, person ids and bodies are placeholders.
"""

from __future__ import annotations

import json

import pytest
import sqlalchemy as sa

from nora.domain.lineage import (
    ROW,
    UNRESOLVED,
    Lineage,
    LineageEntry,
    message,
)
from nora.infra.sql.engine import create_sql_engine

ROOM_A = "room-a"
ROOM_B = "room-b"


KEY_A, KEY_B, KEY_C = "signal:room-a", "signal:room-b", "signal:room-c"


@pytest.fixture
async def engine(clean_pg_url):
    eng = create_sql_engine(clean_pg_url)
    try:
        yield eng
    finally:
        await eng.dispose()


async def _message(engine, *, room: str, ts: int) -> int:
    async with engine.begin() as conn:
        return (await conn.execute(sa.text(
            "INSERT INTO messages (platform, conversation_id, conversation_type, "
            "sender_id, ts, body) VALUES ('signal', :room, 'group', 's', :ts, 'x') "
            "RETURNING id"
        ), {"room": room, "ts": ts})).scalar_one()


def test_lineage_json_round_trips_and_a_malformed_entry_reads_as_unresolved():
    good = Lineage.of({ROW: [message(KEY_B), message(KEY_A)]})
    assert good.to_json() == [["message", None, KEY_A], ["message", None, KEY_B]]
    assert Lineage.from_json(json.loads(json.dumps(good.to_json()))) == good
    bad = Lineage.from_json([[3, None, None], "nonsense"], origin=ROOM_A)
    assert set(bad.section(ROW)) == {LineageEntry(kind=UNRESOLVED, origin=ROOM_A)}
    assert Lineage.from_json(None).sections == ()


