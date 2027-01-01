"""What SQL says of who may be shown a row: the one form never keeps back what Clearance permits,
and the other never lets through what it refuses."""

from __future__ import annotations

import json
from dataclasses import replace
from itertools import product

import pytest
import sqlalchemy as sa

from nora.domain.acquaintances import Before
from nora.domain.clearance import Clearance, for_nobody
from nora.domain.lineage import (
    ACQUAINTANCE,
    FACE,
    PLAY,
    PRESENCE,
    ROW,
    SOCIAL,
    Lineage,
    LineageEntry,
    message,
    said,
    unresolved,
)
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
from nora.infra.sql.graph_time_schema import row_key
from nora.infra.sql.schema import METADATA
from nora.memory.adapters import query_engine_readable
from tests.infra.test_retrieval_scope import scenario as scenario

HERE, OTHER, CLOSED, CHAT = "signal:here", "signal:other", "signal:closed", "portal:chat"
ROOMS = (None, HERE, OTHER, CLOSED, CHAT)
ENTRIES = (
    (), (message(HERE),), (said(HERE),), (said(CLOSED),), (said(HERE), said(CLOSED)),
    (message(CLOSED),), (message(HERE), message(OTHER)), (message(""),), (unresolved(HERE),),
    (LineageEntry(PRESENCE, "ann"),), (LineageEntry(PLAY, "ann"),), (LineageEntry(SOCIAL, "ann"),),
    (LineageEntry(FACE, None, HERE, (said(HERE),)),),
    (said(HERE), LineageEntry(ACQUAINTANCE, "bob")),
)
LINEAGES = (*({} if not e else Lineage.of({ROW: e}).to_json() for e in ENTRIES), [],
            {"row": [message(HERE).to_json()]}, {"row": [said(HERE).to_json()]},
            {"row": [said(CLOSED).to_json()]}, {"row": []},
            {"notes": [message(HERE).to_json()], "row": [said(OTHER).to_json()]})
_ROOM = Clearance(frozenset({HERE}), frozenset({HERE, OTHER}), unit=True,
                  groups=frozenset({HERE, OTHER, CLOSED}), located=(frozenset({"ann"}),))
#: Each table with the columns that say who may be shown a row, whether a reader knows it or not.
KINDS = sorted(name for name, table in METADATA.tables.items() if table is not GRAPH_SEARCH
               and {"exposure", "lineage", "origin_room"} <= set(table.c.keys()))
CLEARANCES = {
    "a room": _ROOM,
    "a guest is there": replace(_ROOM, rooms=frozenset({HERE}), unit=False, located=()),
    "told across": replace(_ROOM, told=frozenset({HERE, OTHER, CLOSED})),
    "told across, one room": replace(
        _ROOM, rooms=frozenset({HERE}), told=frozenset({OTHER, CLOSED})),
    "oneself": Clearance(frozenset({CHAT}), frozenset({CHAT, HERE}), unit=True, oneself="ann",
                         groups=frozenset({HERE, OTHER, CLOSED})),
    "nobody": for_nobody(frozenset({HERE, OTHER, CLOSED})),
    "nothing": Clearance(frozenset(), frozenset(), unit=False),
    "held before": replace(_ROOM, before=Before(
        acquaintances=frozenset({"bob"}), records=frozenset({"k1", "k2", "k30"}))),
    "no line is known to be open": replace(_ROOM, before=Before(unread=True, lines_unread=True)),
}


@pytest.mark.parametrize("name", CLEARANCES)
async def test_sql_agrees_with_clearance_in_the_one_way_or_the_other(scenario, monkeypatch, name):
    # Which build is current is no question of who may see a row.
    monkeypatch.setattr(query_engine_readable, "current_build_id", lambda: sa.literal(1))
    clearance, kept_back, let_through, closed, sure = CLEARANCES[name], [], [], 0, 0
    async with scenario.engine.connect() as conn:
        for source in (*KINDS, GRAPH_SEARCH.name):
            table = METADATA.tables[source]
            key, search = row_key(table).name, table is GRAPH_SEARCH
            rows = [{
                key: f"k{n}", "unit": "u", "exposure": "external", "build_id": 1,
                "origin_room": origin, "lineage": lineage, "table_name": kind, "pointer": pointer,
            } for n, (origin, lineage, pointer, kind) in enumerate(product(
                ROOMS, LINEAGES, (False, True),
                KINDS if search else (source,)))
                if kind == "entity" or not pointer]
            # A table of the same name that only this connection has stands before the real one.
            made = sa.text(f"CREATE TEMP TABLE {source} AS SELECT * FROM jsonb_populate_recordset("  # noqa: S608
                           f"NULL::public.{source}, CAST(:rows AS jsonb))")
            await conn.execute(made, {"rows": json.dumps(rows)})
            if search:
                await conn.execute(sa.update(table).values(
                    lineage_room=sa.func.nora_graph_lineage_room(table.c.lineage)))
            found, certain = [set(await conn.scalars(sa.select(row_key(table)).where(
                *said(table, "u", clearance)))) for said in (
                    query_engine_readable.perhaps_readable, query_engine_readable.surely_readable)]
            for row in rows:
                permitted = clearance.permits(
                    row["lineage"], origin=row["origin_room"], source=row["table_name"],
                    pointer=row["pointer"], record=row[key])
                if permitted and row[key] not in found:
                    kept_back.append((source, row["table_name"], row["origin_room"],
                                      row["lineage"]))
                if not permitted and row[key] in certain:
                    let_through.append((source, row["table_name"], row["origin_room"],
                                        row["lineage"]))
                closed += row[key] not in found
                sure += row[key] in certain
    assert not kept_back, (len(kept_back), kept_back[:6])
    assert not let_through, (len(let_through), let_through[:6])
    assert closed, "the one keeps something back at all"
    assert sure or not clearance.rooms or clearance.before.lines_unread, (
        "the other lets something through at all")
