"""Private evaluation views of canonical SQL history, revisions and delivery receipts."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora import memory
from nora.domain.lineage import room_key
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS_CLAIM
from nora.infra.sql.graph_revocations import visible_message_parent
from nora.infra.sql.schema import BRIDGE_ACTION, MESSAGES, ROW_HISTORY
from nora.subject.environment import IsolatedServices


@dataclass(frozen=True)
class EffectBoundary:
    at: datetime
    history_id: int
    receipts: frozenset[tuple[Any, ...]] = frozenset()


@dataclass(frozen=True)
class EffectScope:
    unit: str
    rooms: tuple[tuple[str, str], ...]
    people: tuple[str, ...]


class _SharedConnection:
    """Yields the frozen transaction's connection; exits close nothing."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    async def __aenter__(self) -> Any:
        return self._conn

    async def __aexit__(self, *_: Any) -> None:
        return None


class FrozenReads:
    """Share one repeatable-read connection across effects, state and diff so a concurrent commit
    cannot divide the measurement."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def get_execution_options(self) -> Any:
        return self._conn.sync_connection.get_execution_options()

    def connect(self) -> _SharedConnection:
        return _SharedConnection(self._conn)

    def begin(self) -> _SharedConnection:
        return _SharedConnection(self._conn)


@asynccontextmanager
async def frozen_reads(engine: AsyncEngine) -> AsyncIterator[FrozenReads]:
    """Share a repeatable-read snapshot without locking out writers. It must allow stimulus claims
    even though semantic rows stay unchanged."""
    async with engine.connect() as conn:
        conn = await conn.execution_options(isolation_level="REPEATABLE READ")
        async with conn.begin():
            yield FrozenReads(conn)


async def _measured(engine: AsyncEngine | FrozenReads,
                    read: Callable[[Any], Any]) -> Any:
    """`read(conn)` on the shared cut when one is active, else its own."""
    if isinstance(engine, FrozenReads):
        async with engine.connect() as conn:
            return await read(conn)
    async with engine.connect() as conn:
        conn = await conn.execution_options(isolation_level="REPEATABLE READ")
        async with conn.begin():
            return await read(conn)


def effect_scope(subject: Any) -> EffectScope:
    """Resolve the composed unit's rooms and people once before execution."""
    from nora.app.composition_readers import social_unit_rooms

    policy, unit = subject.deps.config_reload.policy, subject.unit
    persons: set[str] = set()
    for room in policy.rooms():
        if room.unit == unit:
            persons |= (set(subject.deps.persons.by_person)
                        if room.persons is None else set(room.persons))
    return EffectScope(unit, tuple(social_unit_rooms(policy).get(unit, ())),
                       tuple(sorted(persons)))


#: What a run changed in place, by table, and the kind each change is reported as.
HISTORY_KINDS = {"claim": "profile", "messages": "record"}
#: What dates a delivery receipt: made, begun and ended.
_RECEIPT_CLOCKS = ("created_at", "started_at", "completed_at")


def _plain(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


def observed_effects(value: Any) -> bool:
    """A complete captured projection, distinct from absent or partial evidence."""
    return (isinstance(value, dict) and value.get("status") == "observed"
            and all(isinstance(value.get(key), list) for key in ("items", "tools")))


def result_values(result: Any) -> list[Any]:
    """A Strands tool result's content values, JSON-decoded — the same
    decode `evidence_exchanges` applies, so a caller never reads the
    raw envelope."""
    if not isinstance(result, dict):
        return []
    values = []
    for part in result.get("content") or []:
        if not isinstance(part, dict):
            continue
        if "json" in part:
            values.append(part["json"])
        elif "text" in part:
            try:
                values.append(json.loads(part["text"]))
            except ValueError:
                values.append(part["text"])
    return values


def tool_outcome(result: Any) -> dict[str, Any]:
    """The tool's own three-state outcome inside the Strands envelope: the
    envelope says `success` for a refused or unavailable write too."""
    for value in result_values(result):
        if isinstance(value, dict) and "status" in value:
            return value
    return {}


async def prepare_effect_reads(engine: AsyncEngine, environment: IsolatedServices) -> None:
    """Index system-time reads once in the disposable database before owned execution."""
    if not environment.guarded or engine.url != sa.engine.make_url(environment.database_url):
        raise ValueError("effect indexes require the active case-owned database")
    environment.check()
    quote = engine.dialect.identifier_preparer.quote_identifier
    async with engine.begin() as conn:
        for column in _RECEIPT_CLOCKS:
            index = quote(f"eval_effect_bridge_action_{column}")
            await conn.execute(sa.text(
                f"CREATE INDEX IF NOT EXISTS {index} ON bridge_action ({quote(column)})"
            ))


def _receipt(row: Mapping[str, Any]) -> tuple[Any, ...]:
    """What makes a delivery receipt the same one: a later state of it is another effect."""
    return (row["action_id"], row["state"], _plain(row["started_at"]), _plain(row["completed_at"]))


async def _receipts_since(conn: Any, at: datetime) -> frozenset[tuple[Any, ...]]:
    """The receipts already stamped at or after `at`."""
    c = BRIDGE_ACTION.c
    rows = (await conn.execute(sa.select(c.action_id, c.state, c.started_at, c.completed_at).where(
        sa.or_(*(c[name] >= at for name in _RECEIPT_CLOCKS))))).mappings().all()
    return frozenset(_receipt(row) for row in rows)


async def effect_boundary(
    engine: AsyncEngine | FrozenReads, *, at: datetime | None = None,
) -> EffectBoundary:
    """Read before starting the owned execution; no semantic writer may be in flight.

    Inside `frozen_reads` the boundary is taken from the same cut as the
    before-state beside it, so the opening image is one instant too.
    """
    history = sa.select(sa.func.coalesce(sa.func.max(ROW_HISTORY.c.id), 0)).scalar_subquery()

    async def read(conn: Any) -> EffectBoundary:
        row = (await conn.execute(sa.select(
            sa.func.clock_timestamp().label("at"), history.label("history_id"),
        ))).mappings().one()
        since = row["at"] if at is None else at
        return EffectBoundary(since, int(row["history_id"]), await _receipts_since(conn, since))

    return await _measured(engine, read)


def _room_clause(platform: Any, conversation: Any, rooms: tuple[tuple[str, str], ...]) -> Any:
    return sa.tuple_(platform, conversation).in_(rooms)


def _history_scope(table: str, unit: str, rooms: tuple[tuple[str, str], ...],
                   people: tuple[str, ...]) -> Any:
    image = ROW_HISTORY.c.image
    if table == "claim":
        return sa.and_(
            image["unit"].astext == unit,
            image["origin_room"].astext.in_(tuple(room_key(p, r) for p, r in rooms)),
            image["part"].astext.in_(memory.wire.PROFILE_PARTS),
            image["exposure"].astext == "external",
            image["identities"].contained_by(list(people)),
            ~sa.func.nora_graph_revoked(unit, image["id"].astext),
        )
    return sa.and_(
        image["unit"].astext == unit,
        _room_clause(image["platform"].astext, image["conversation_id"].astext, rooms),
        ~sa.func.nora_graph_revoked(
            unit, image["graph_id"].astext, table, image["id"].astext,
        ),
    )


def _visible_receipt() -> sa.ColumnElement[bool]:
    message_id = BRIDGE_ACTION.c.message_id
    return sa.or_(
        message_id.is_(None),
        sa.exists().where(MESSAGES.c.id == message_id, visible_message_parent()),
    )


def _effect(kind: str, source: str, key: dict[str, Any], at: datetime,
            row: dict[str, Any], *, operation: str) -> dict[str, Any]:
    identity = json.dumps(_plain(key), sort_keys=True, separators=(",", ":"))
    return {"ref": f"{kind}:{source}:{identity}", "kind": kind, "source": source,
            "key": _plain(key), "at": at.isoformat(), "operation": operation,
            "row": _plain(row)}


async def read_effects(engine: AsyncEngine | FrozenReads, *, since: EffectBoundary,
                       unit: str, events: list[dict[str, Any]],
                       rooms: tuple[tuple[str, str], ...],
                       people: tuple[str, ...]) -> dict[str, Any]:
    """Read intermediate and terminal versions after owned work settles. Frozen reads exclude
    concurrent commits from every part of the measurement."""
    effects = []

    async def read(conn: Any) -> Any:
        until = (await conn.execute(sa.select(sa.func.clock_timestamp()))).scalar_one()
        for table_name, kind in HISTORY_KINDS.items():
            rows = (await conn.execute(sa.select(ROW_HISTORY).where(
                ROW_HISTORY.c.id > since.history_id,
                ROW_HISTORY.c.table_name == table_name,
                _history_scope(table_name, unit, rooms, people),
            ).order_by(ROW_HISTORY.c.id))).mappings().all()
            for row in rows:
                payload = dict(row)
                if table_name == "claim":
                    payload = {key: row["image"].get(key) for key in memory.wire.PROFILE_METADATA}
                effects.append(_effect(kind, "row_history", {"id": row["id"]},
                    row["recorded_at"], payload, operation=row["op"]))
        c = BRIDGE_ACTION.c
        receipts = (await conn.execute(sa.select(BRIDGE_ACTION).where(
            sa.or_(*(c[name] >= since.at for name in _RECEIPT_CLOCKS)),
            _room_clause(c.platform, c.request["target"]["id"].astext, rooms), _visible_receipt(),
        ))).mappings().all()
        for row in receipts:
            if _receipt(row) not in since.receipts:
                effects.append(_effect(
                    "delivery", "bridge_action", {"action_id": row["action_id"]},
                    row["completed_at"] or row["started_at"] or row["created_at"], dict(row),
                    operation="receipt"))
        return until

    until = await _measured(engine, read)
    if (clock := engine.get_execution_options().get("semantic_clock")) is not None:
        until = clock()
    effects.sort(key=lambda effect: (effect["at"], effect["ref"]))
    return {"status": "observed", "unit": unit, "unit_rooms": _plain(rooms),
            "people": list(people), "since": since.at.isoformat(),
            "through": until.isoformat(), "history_after": since.history_id,
            "items": effects,
            "tools": tool_effects(events)}


def tool_effects(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Retain tool domain outcomes, including refused writes and transport success."""
    return [{"ref": "tool:" + str(event["event_id"]),
             "invocation_id": event.get("invocation_id"), "attempt_id": event.get("attempt_id"),
             "tool": event.get("tool"),
             "transport_status": (event["result"].get("status")
                                  if isinstance(event.get("result"), dict) else None),
             "outcome": tool_outcome(event.get("result")),
             "values": result_values(event.get("result")),
             "error_type": event.get("error_type"), "retry": event.get("retry"),
             "argument_validation": event.get("argument_validation")}
            for event in events if event.get("kind") == "tool_finished"]


async def graph_wake_passes(
    engine: AsyncEngine | FrozenReads, *, pass_id: str | None = None,
) -> list[dict[str, Any]]:
    """One ledger row per pass, closed only when every claimed stimulus closed."""
    c = GRAPH_STIMULUS_CLAIM.c
    claimed = sa.func.min(c.claimed)
    stmt = sa.select(c.pass_id.label("id"), c.unit, claimed.label("claimed"),
                     sa.func.max(c.settled).label("settled"),
                     sa.func.bool_and(c.state == "closed").label("closed")
                     ).where(c.claimant == "wake").group_by(c.unit, c.pass_id
                     ).order_by(claimed, c.unit, c.pass_id)
    if pass_id is not None:
        stmt = stmt.where(c.pass_id == pass_id)
    async with engine.connect() as conn:
        rows = (await conn.execute(stmt)).mappings().all()
    return [{**row, "at_ms": int(row["claimed"].timestamp() * 1000), "reason": "graph_wake"}
            for row in rows]
