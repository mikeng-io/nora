"""Record a person's forget request or dispute in one scoped transaction."""

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.changes import ChangeKind, media_lost
from nora.domain.graph_stimuli import GraphStimulus
from nora.infra.sql.attachment_notices import tell_files
from nora.infra.sql.cognitive_graph_schema import CLAIM, DISPUTE, FORGET_REQUEST, REGISTRY
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph, content_digest, dependent_claims
from nora.infra.sql.gallery_notices import holds_any, tell_media, text_array
from nora.infra.sql.graph_exchanges import SqlExchanges
from nora.infra.sql.graph_revocations import lock_claim_unit
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.item_registration import SqlItemRegistration
from nora.infra.sql.item_retention import tombstone_items
from nora.infra.sql.schema import (
    MEMORY_OPERATION,
    MESSAGE_DELETE,
    MESSAGE_EDIT,
    MESSAGES,
    METADATA,
    SOCIAL_ITEM,
)
from nora.memory.adapters.admission_rows import GRAPH_TABLES
from nora.memory.adapters.claim_support import SqlClaimSupport
from nora.memory.adapters.sightings import tell_names_lost
from nora.memory.adapters.subject_claims import ClaimRows, actionable_claims
from nora.memory.domain.operations import (
    MemoryCommitUncertainError,
    MemoryOperationIn,
    MemoryOperationRecord,
    MemoryOperationWrite,
)
from nora.memory.domain.registration import (
    AGGREGATE_FAMILIES,
    ITEM_SOURCES,
    PROTECTED_ITEM_SOURCES,
    TOUCH_SUPPORT_SOURCES,
)


@dataclass(frozen=True, slots=True)
class BlockedTarget:
    graph_id: str
    table: str
    reason: Literal["protected_source", "foreign_key", "missing_source"]


@dataclass(frozen=True, slots=True)
class ForgetResult:
    graph_id: str
    tombstoned: tuple[str, ...]
    blocked: tuple[BlockedTarget, ...]


async def raise_dispute_dependency(
    conn: AsyncConnection, *, unit: str, claim_id: str, dispute_id: str,
    at: datetime, room: str | None,
) -> bool:
    """Raise the dependency stimulus when a disputed claim has live dependents."""
    dependents = await dependent_claims(conn, unit, claim_id)
    if not dependents:
        return False
    await SqlGraphStimuli.append_in(conn, GraphStimulus(
        unit, "dependency", claim_id, at, "dispute",
        room=room, revision_id=dispute_id, dependents=dependents, occurrence=dispute_id,
    ))
    return True


def _record(row: Any) -> MemoryOperationRecord:
    return MemoryOperationRecord(
        actor=row.actor, id=row.id, kind=row.kind, unit=row.unit, subject=row.subject,
        digest=row.digest, outcome=row.outcome, reason=row.reason, recorded_at=row.recorded_at,
        revision=row.revision,
    )


async def find_operation(
    conn: AsyncConnection, actor: str, operation_id: UUID,
) -> MemoryOperationRecord | None:
    row = (await conn.execute(sa.select(MEMORY_OPERATION).where(
        MEMORY_OPERATION.c.actor == actor, MEMORY_OPERATION.c.id == operation_id,
    ))).first()
    return None if row is None else _record(row)


def held_operation(existing: MemoryOperationRecord, digest: str) -> MemoryOperationWrite:
    """What an id that already holds a record answers."""
    if existing.digest == digest:
        return MemoryOperationWrite("repeat", existing)
    return MemoryOperationWrite("conflict")


async def write_operation(
    conn: AsyncConnection, op: MemoryOperationIn,
) -> MemoryOperationWrite:
    row = (await conn.execute(pg_insert(MEMORY_OPERATION).values(
        actor=op.actor, id=op.id, kind=op.kind, unit=op.unit, subject=op.subject,
        digest=op.digest, outcome=op.outcome, reason=op.reason, revision=op.revision,
    ).on_conflict_do_nothing(index_elements=["actor", "id"]).returning(MEMORY_OPERATION))).first()
    if row is not None:
        return MemoryOperationWrite("written", _record(row))
    existing = await find_operation(conn, op.actor, op.id)
    if existing is None:  # the row that won the key was rolled back since
        raise RuntimeError("memory operation key held by no committed record")
    return held_operation(existing, op.digest)


async def _lock_claim(
    conn: AsyncConnection, unit: str, claim_id: str, acting: ClaimRows | None = None,
) -> sa.RowMapping | None:
    rows = acting or ClaimRows(CLAIM, sa.true())
    return (await conn.execute(sa.select(
        CLAIM.c.identities, CLAIM.c.state, CLAIM.c.origin_room, CLAIM.c.lineage,
    ).select_from(rows.source).where(
        CLAIM.c.unit == unit, CLAIM.c.id == claim_id, rows.allowed,
    ).limit(1).with_for_update(of=CLAIM))).mappings().one_or_none()


async def _rollback(trans: Any) -> None:
    try:
        if trans.is_active:
            await trans.rollback()
    except Exception:  # noqa: BLE001 — never mask the failure that left it open
        return


class SqlOperationRecords:
    """`OperationRecords` in Postgres."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def operation(
        self, *, actor: str, operation_id: UUID,
    ) -> MemoryOperationRecord | None:
        async with self._engine.connect() as conn:
            return await find_operation(conn, actor, operation_id)

    async def record_rejection(self, record: MemoryOperationIn) -> MemoryOperationWrite:
        async with self._engine.begin() as conn:
            return await write_operation(conn, record)


class SqlMemoryIntake(SqlOperationRecords):
    def __init__(
        self, engine: AsyncEngine, registration: SqlItemRegistration, graph: SqlCognitiveGraph,
        *, zone: ZoneInfo,
    ) -> None:
        super().__init__(engine)
        self._registration = registration
        self._graph = graph
        self._support = SqlClaimSupport(engine, graph, zone=zone)

    async def claim_identities(self, *, unit: str, claim_id: str) -> tuple[str, ...] | None:
        """Who a claim of this unit is about, or `None` when the unit holds no such claim."""
        async with self._engine.connect() as conn:
            row = (await conn.execute(sa.select(CLAIM.c.identities).where(
                CLAIM.c.unit == unit, CLAIM.c.id == claim_id,
            ))).first()
        return None if row is None else tuple(row.identities or ())

    async def apply(self, record: MemoryOperationIn, *, at: datetime) -> MemoryOperationWrite:
        """Apply a person's operation once per id; refused when it cannot be linked to them."""
        async with self._engine.connect() as conn:
            trans = await conn.begin()
            committed = False
            try:
                await lock_claim_unit(conn, record.unit)
                existing = await find_operation(conn, record.actor, record.id)
                if existing is not None:
                    return held_operation(existing, record.digest)
                # The state part of `can_act` again, on the row this transaction holds.
                claim = await _lock_claim(
                    conn, record.unit, record.subject,
                    actionable_claims(record.kind, record.actor),
                )
                if claim is None:
                    return MemoryOperationWrite("gone")
                if record.kind == "forget":
                    await self._forget_in(
                        conn, unit=record.unit, author=record.actor,
                        targets=(record.subject,), at=at, linked=True,
                    )
                else:
                    await self._dispute_in(
                        conn, unit=record.unit, author=record.actor,
                        claim_id=record.subject, at=at, claim=claim, linked=True,
                    )
                written = await write_operation(conn, record)
                if written.status != "written":
                    return written  # a lost key race: the effect rolls back below
                try:
                    await trans.commit()
                except Exception as exc:
                    raise MemoryCommitUncertainError("memory operation commit unknown") from exc
                committed = True
                return written
            finally:
                if not committed:
                    await _rollback(trans)

    async def forget(
        self, *, unit: str, author: str, targets: Sequence[str], at: datetime,
        delete_now: bool = False,
    ) -> ForgetResult:
        async with self._engine.begin() as conn:
            await lock_claim_unit(conn, unit)
            return await self._forget_in(
                conn, unit=unit, author=author, targets=targets, at=at, delete_now=delete_now,
            )

    async def _forget_in(
        self, conn: AsyncConnection, *, unit: str, author: str, targets: Sequence[str],
        at: datetime, delete_now: bool = False, linked: bool = False,
    ) -> ForgetResult:
        targets = tuple(sorted(set(targets)))
        tombstoned: list[str] = []
        blocked: list[BlockedTarget] = []
        exchange_sources = await self._lock_exchange_sources(conn, unit, targets)
        planes = await self._registration.planes(
            conn, FORGET_REQUEST, unit=unit, occurred_at=at, identities=(author,), linked=linked,
        )
        graph_id: str = planes["graph_id"]
        await self._tell_gallery(conn, unit, targets)
        await tell_files(conn, ChangeKind.ACCESS_CHANGED, MESSAGES.c.unit == unit,
                         MESSAGES.c.graph_id == sa.any_(text_array(targets)))
        await conn.execute(sa.update(CLAIM).where(
            CLAIM.c.unit == unit, CLAIM.c.id.in_(targets),
            sa.any_(CLAIM.c.identities) == author,
            CLAIM.c.state.not_in(("superseded", "tombstoned")),
        ).values(state="hidden"))
        # Deleting a message takes its touches with it, so the recount needs their ids first.
        touches = await _touches_of(conn, unit, targets) if delete_now else ()
        if delete_now:
            # ponytail: a blocked target waits for its blocker to go.
            # The blocked list is durable. There is no retry sweep.
            for target in targets:
                failure = await self._try_delete(conn, unit, target)
                if failure is None:
                    tombstoned.append(target)
                else:
                    blocked.append(failure)
        # Finish source writes before taking the search eviction locks. A
        # searchable writer already holding its source row needs the same lock.
        await conn.execute(sa.insert(FORGET_REQUEST).values(
            **planes, author=author, targets=list(targets), delete_now=delete_now,
            blocked=[asdict(target) for target in blocked],
        ))
        exchanges = SqlExchanges()
        await exchanges.refresh_removed(
            conn, [row for row in exchange_sources if row["graph_id"] not in tombstoned],
        )
        await self._support.rebuild_revoked(
            conn, unit=unit, targets=(*targets, *touches), at=at,
        )
        return ForgetResult(graph_id, tuple(tombstoned), tuple(blocked))

    @staticmethod
    async def _tell_gallery(conn: AsyncConnection, unit: str, targets: tuple[str, ...]) -> None:
        """Forgetting takes a post, a name, or the picture a forgotten message carried."""
        here, wanted = SOCIAL_ITEM.c.unit == unit, text_array(targets)
        await tell_media(conn, media_lost, here, SOCIAL_ITEM.c.graph_id == sa.any_(wanted))
        await tell_names_lost(conn, CLAIM.c.unit == unit, CLAIM.c.id == sa.any_(wanted))
        carried = tuple(await conn.scalars(
            sa.select(sa.func.nora_forgotten_message_media(unit, wanted))))
        if carried:
            await tell_media(conn, media_lost, here, holds_any(text_array(carried)))

    @staticmethod
    async def _lock_exchange_sources(
        conn: AsyncConnection, unit: str, targets: tuple[str, ...],
    ) -> list[sa.RowMapping]:
        m = MESSAGES.c
        # An edit or a removal forgotten by its own id changes its message's exchange too.
        touched = sa.union(*(
            sa.select(t.c.message_id).where(t.c.unit == unit, t.c.graph_id.in_(targets))
            for t in (MESSAGE_EDIT, MESSAGE_DELETE)
        ))
        selected = sa.select(m.unit, m.platform, m.conversation_id, m.ts, m.id, m.graph_id).where(
            m.unit == unit, sa.or_(m.graph_id.in_(targets), m.id.in_(touched)),
        )
        rows = (await conn.execute(selected)).mappings().all()
        if not rows:
            return []
        for platform, room in sorted({(row["platform"], row["conversation_id"]) for row in rows}):
            await SqlExchanges.lock(conn, (unit, platform, room))
        return list((await conn.execute(selected)).mappings())

    async def dispute(
        self, *, unit: str, author: str, claim_id: str, at: datetime,
    ) -> str:
        async with self._engine.begin() as conn:
            await lock_claim_unit(conn, unit)
            return await self._dispute_in(
                conn, unit=unit, author=author, claim_id=claim_id, at=at,
            )

    async def _dispute_in(
        self, conn: AsyncConnection, *, unit: str, author: str, claim_id: str, at: datetime,
        claim: sa.RowMapping | None = None, linked: bool = False,
    ) -> str:
        if claim is None:
            claim = await _lock_claim(conn, unit, claim_id)
        if claim is None:
            raise sa.exc.NoResultFound("no claim of this unit has this id")
        planes = await self._registration.planes(
            conn, DISPUTE, unit=unit, occurred_at=at, identities=(author,),
            room=claim["origin_room"], linked=linked,
        )
        await conn.execute(sa.insert(DISPUTE).values(
            **planes, lineage=claim["lineage"], author=author, claim_id=claim_id,
        ))
        dispute_id: str = planes["graph_id"]
        await tell_names_lost(conn, CLAIM.c.unit == unit, CLAIM.c.id == claim_id)
        if claim["state"] not in {"hidden", "tombstoned"}:
            await conn.execute(sa.update(CLAIM).where(
                CLAIM.c.id == claim_id, CLAIM.c.unit == unit,
            ).values(state="hidden" if author in claim["identities"] else "awaiting_weighing"))
        await raise_dispute_dependency(
            conn, unit=unit, claim_id=claim_id, dispute_id=dispute_id,
            at=at, room=claim["origin_room"],
        )
        return dispute_id

    async def _try_delete(
        self, conn: AsyncConnection, unit: str, graph_id: str,
    ) -> BlockedTarget | None:
        try:
            async with conn.begin_nested():
                return await self._delete(conn, unit, graph_id)
        except sa.exc.IntegrityError as exc:
            driver = getattr(exc.orig, "__cause__", None) or exc.orig
            table = getattr(driver, "table_name", None) or getattr(
                getattr(driver, "diag", None), "table_name", None,
            )
            if getattr(exc.orig, "sqlstate", None) != "23503" or not table:
                raise
            return BlockedTarget(graph_id, table, "foreign_key")

    async def _delete(
        self, conn: AsyncConnection, unit: str, graph_id: str,
    ) -> BlockedTarget | None:
        registry = (await conn.execute(sa.select(REGISTRY.c.kind, REGISTRY.c.state).where(
            REGISTRY.c.id == graph_id, REGISTRY.c.unit == unit,
        ))).one_or_none()
        if registry is None:
            return BlockedTarget(graph_id, REGISTRY.name, "missing_source")
        if registry.state == "tombstoned":
            return None
        if registry.kind in {"item", "aggregate"}:
            sources = ITEM_SOURCES if registry.kind == "item" else AGGREGATE_FAMILIES
            for name in sources:
                table = METADATA.tables[name]
                where = table.c.unit == unit, table.c.graph_id == graph_id
                if name in PROTECTED_ITEM_SOURCES:
                    if await conn.scalar(sa.select(sa.exists().where(*where))):
                        return BlockedTarget(graph_id, name, "protected_source")
                    continue
                if await tombstone_items(conn, table, *where):
                    return None
            return BlockedTarget(graph_id, REGISTRY.name, "missing_source")
        table = GRAPH_TABLES[registry.kind]
        row = (await conn.execute(sa.select(table).where(
            table.c.id == graph_id, table.c.unit == unit,
        ).with_for_update())).mappings().one()
        await self._graph.tombstone_in(
            conn, table, row_id=graph_id, unit=unit, content_hash=content_digest(table.name, row),
        )
        return None


async def _touches_of(
    conn: AsyncConnection, unit: str, targets: Sequence[str],
) -> tuple[str, ...]:
    """The graph ids of the edits, reactions and deletion records of the targeted messages."""
    m = MESSAGES.c
    messages = sa.select(m.id).where(m.unit == unit, m.graph_id.in_(targets))
    found: list[str] = []
    for source in TOUCH_SUPPORT_SOURCES:
        c = METADATA.tables[source].c
        found += await conn.scalars(sa.select(c.graph_id).where(
            c.unit == unit, c.message_id.in_(messages), c.graph_id.is_not(None),
        ))
    return tuple(found)
