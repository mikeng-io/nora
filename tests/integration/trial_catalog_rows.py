"""Generated pairs for the trial rewind's migrated-schema coverage."""

import re
from datetime import datetime
from math import ceil
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.history import APPEND_ONLY, HISTORY_TABLES
from nora.infra.sql.snapshot_at import copied_tables

# Fields with a domain value beyond their SQL type.
_VALUES: dict[str, dict[str, object]] = {
    "computer_events": {"actor": "operator", "path": "direct", "phase": "started"},
    "computer_exports": {"destination": "keep", "blob_key": "probe"},
    "nora_act": {"act_kind": "effect", "guarantee": "unknown"},
    "nora_act_outcome": {"verdict": "done"},
    "nora_pass_output": {"output_kind": "silence"},
    "assess_report": {"kind": "nightly_dq"},
    "blob_tombstone": {"kind": "story_frame"},
    "cognition_session": {"mode": "live"},
    "cognition_wake": {"mode": "live"},
    "computer_sessions": {"actor": "operator", "status": "open"},
    "notebook_entry": {"kind": "topic"},
    "self_tension": {"source": "lesson"},
    "standing_thread": {"status": "open"},
    "standing_thread_revision": {"status": "open"},
    "music_operations": {"kind": "add", "outcome": "complete"},
    "place_operation": {"kind": "save_place", "outcome": "complete", "subject": "place:probe"},
    "notified_device_operation": {"kind": "add_notified_device", "outcome": "complete"},
    "messages": {"platform": "signal", "conversation_type": "group"},
    "media_item": {"media_type": "image/png"},
    "reminders": {"platform": "signal", "conversation_type": "group", "state": "pending"},
    "registry": {"kind": "item", "table_name": "messages"},
    "graph_exchange": {"kind": "aggregate", "basis": "computed"},
    "graph_deed": {"kind": "aggregate", "basis": "computed"},
    "room_roster": {"status": "ok", "members": [["probe"]]},
    "setting": {"text_value": "probe"},
    "resource": {"kind": "unit", "slug": ""},
    "tool_permit": {"audience": "private"},
    "space": {"platform": "discord"},
    "room": {"platform": "discord", "location": False, "ambient": False},
    # Its space is taken from the parent.
    "platform_address": {"platform": "discord", "use": "excluded", "space_id": ""},
}

# Tables with domain contracts the generic fixture cannot construct.
OMITTED = {
    # These stores require meaningful evidence references, anchors or digests.
    "lesson_revision": "requires cited source evidence",
    "memo_revision": "requires cited source evidence",
    "note": "requires a typed anchor",
    "note_candidate": "requires a coherent miss disposition",
    "note_merge_decision": "requires two anchored note parents",
    "note_revision": "requires an anchored note parent",
    "notebook_entry_revision": "requires a typed initial revision",
    "otp_challenge": "requires a valid code hash",
    "otp_claim": "requires a valid code hash",
    "profile_line": "requires typed citations",
    "legacy_relation_evidence": "requires an admissible legacy evidence target",
    # These graph families require multiple typed registry identities per cohort.
    "claim": "requires a claim registry entry and typed evidence basis",
    "claim_support": "requires claim and aggregate registry entries",
    "dispute": "requires a claim parent",
    "edge": "requires an edge registry entry and both endpoints",
    "entity": "requires an entity registry entry and typed identity",
    "intention": "requires an intention registry entry and typed evidence basis",
    "intention_stop": "requires an intention parent",
    "intention_verdict": "requires intention and aggregate entries",
    "lesson_tally": "requires claim and aggregate entries",
    "watch_result": "requires a registered watch edge",
    "activity_session": "requires an aggregate registry entry in the activity unit",
    "rollup_colocation": "requires an aggregate registry entry in the rollup unit",
    "rollup_coplay": "requires an aggregate registry entry in the rollup unit",
    "rollup_daybook": "requires an aggregate registry entry in the rollup unit",
    "rollup_outing": "requires an aggregate registry entry in the rollup unit",
    "rollup_response": "requires an aggregate registry entry in the rollup unit",
    "rollup_tie": "requires an aggregate registry entry in the rollup unit",
    # Typed payloads cannot be generated from their nullable SQL fields alone.
    "fetched_pages": "live page requires a coherent captured payload",
    "platform_object_state": "live head requires its observation payload",
    "platform_observation": "live observation requires a typed event payload",
    "presence_places": "live placement requires coordinates and labels",
    "presence_stays": "live stay requires a consistent observed interval",
    "presence_trips": "live trip requires a consistent observed route",
    "social_item": "media variant requires matching expiry and media fields",
    # Mobility outputs need coherent spans, place links and update clocks.
    # test_chained_rewind_drops_future_mobility_and_its_graph_rows covers the sweep.
    "presence_corridors": "requires a held and a removed trip in the same lane",
    "presence_derived_places": "requires a held and a removed stay in the same lane",
    "presence_occupancy": "requires stays linked to a derived place",
    "presence_place_rhythm": "requires stays linked to a derived place",
}


def _sample(column: sa.Column, serial: int, at: datetime) -> object:
    kind = column.type
    if isinstance(kind, sa.Uuid):
        return UUID(int=serial) if kind.as_uuid else str(UUID(int=serial))
    if isinstance(kind, sa.String):
        if column.name in {"created_at", "started_at", "finished_at"}:
            return at.isoformat()
        return f"{serial:064x}" if "sha" in column.name or "digest" in column.name else str(serial)
    if isinstance(kind, sa.DateTime):
        return at if kind.timezone else at.replace(tzinfo=None)
    if isinstance(kind, sa.Date):
        return at.date()
    if isinstance(kind, sa.Boolean):
        return False
    if isinstance(kind, sa.ARRAY):
        return []
    if isinstance(kind, sa.JSON):
        return {}
    if isinstance(kind, sa.LargeBinary):
        return b"probe"
    if isinstance(kind, sa.Float):
        return serial / 100_000
    if isinstance(kind, (sa.Integer, sa.Numeric)):
        return 1 if kind.__class__ is sa.SmallInteger else serial
    raise AssertionError(f"unsupported fixture type {kind} for {column}")


def _values(table: sa.Table, parents: dict[str, dict], serial: int, at: datetime) -> dict:
    values = {
        col.name: _sample(col, serial, at)
        for col in table.columns
        if col.name not in _VALUES.get(table.name, {})
        and col.computed is None and col.identity is None
        and (col.name == APPEND_ONLY.get(table.name)
             or (not col.nullable and col.server_default is None))
    }
    for rule in table.constraints:
        if isinstance(rule, sa.CheckConstraint):
            match = re.fullmatch(r"(\w+) = ANY \(ARRAY\[(.+)]\)", str(rule.sqltext))
            if match and match[1] in values:
                values[match[1]] = re.findall(r"'([^']+)'", match[2])[0]
    values.update(_VALUES.get(table.name, {}))
    if table.name == "managed_authority_block":
        values["subject_id"] = str(serial)
    if table.name == "resource":
        values["slug"] = str(serial)
    if table.name == "reminders":
        values["due_tick"] = ceil(at.timestamp() / 60)
    for fk in table.foreign_key_constraints:
        if any(e.parent.nullable and values.get(e.parent.name) is None for e in fk.elements):
            continue
        parent = parents.get(fk.referred_table.name)
        if parent is not None:
            values.update((e.parent.name, parent[e.column.name]) for e in fk.elements
                          if e.parent.computed is None)
    return values


async def seed_catalog_cut(
    conn: AsyncConnection, at: datetime, later: datetime,
) -> dict[str, tuple[dict, dict]]:
    """Write through the migrated triggers and move their version clocks to the fixture cut."""
    names = set(copied_tables())
    assert set(OMITTED) <= names
    metadata = sa.MetaData()
    await conn.run_sync(lambda sync: metadata.reflect(bind=sync, only=list(names)))
    covered = names - OMITTED.keys()
    assert names <= metadata.tables.keys()
    results: list[dict[str, dict]] = []
    failures = {}
    for cohort, tick in enumerate((at, later), start=1):
        marker = await conn.scalar(sa.text("SELECT coalesce(max(id), 0) FROM row_history"))
        rows: dict[str, dict] = {}
        refs: dict[str, dict] = {}
        for index, table in enumerate(metadata.sorted_tables, start=1):
            if table.name in covered:
                keys = tuple(table.primary_key.columns) or tuple(
                    table.c[key] for key in HISTORY_TABLES.get(table.name, ()))
                try:
                    async with conn.begin_nested():
                        serial = cohort * 1000 + index
                        parents = refs
                        if table.name in ("graph_exchange", "graph_deed"):
                            exchange = {
                                "id": f"generated-{table.name}-{serial}",
                                "unit": refs["registry"]["unit"], "kind": "aggregate",
                                "table_name": table.name, "registered_at": tick,
                            }
                            registry = metadata.tables["registry"]
                            await conn.execute(sa.insert(registry).values(exchange))
                            parents = {**refs, "registry": exchange}
                        if table.name in ("space", "room"):
                            place = {"id": UUID(int=serial), "kind": table.name,
                                     "operation_id": refs["resource"]["operation_id"]}
                            await conn.execute(sa.insert(metadata.tables["resource"]).values(place))
                            parents = {**refs, "resource": place}
                        stmt = sa.insert(table).values(**_values(table, parents, serial, tick))
                        inserted = (await conn.execute(stmt.returning(table))).mappings().one()
                        refs[table.name] = dict(inserted)
                        rows[table.name] = {col.name: inserted[col.name] for col in keys}
                        assert rows[table.name], "missing fixture key"
                except sa.exc.DBAPIError as exc:
                    failures[table.name] = str(exc.orig).splitlines()[0]
                except AssertionError as exc:
                    failures[table.name] = str(exc)
        assert not failures, "\n".join(f"{name}: {why}" for name, why in failures.items())
        await conn.execute(sa.text(
            "UPDATE row_history SET recorded_at = :tick WHERE id > :marker"
        ), {"tick": tick, "marker": marker})
        results.append(rows)
    return {name: (results[0][name], results[1][name]) for name in covered}
