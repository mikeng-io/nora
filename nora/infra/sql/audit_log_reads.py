"""The audit log read. Whether somebody may see an entry is asked in `_seen` alone, and every
reading goes through it: no other module reads these tables."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field, fields
from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.audit_log import OWN_SIGN_INS
from nora.infra.sql.engine import reading
from nora.infra.sql.item_registration import units_on
from nora.infra.sql.schema_audit_log import (
    AUDIT_LOG,
    AUDIT_LOG_COUNT,
    AUDIT_LOG_TARGET,
    AUDIT_LOG_USAGE,
    SERVICE_INSTANCE,
)
from nora.infra.sql.schema_managed import MANAGED_PERSON
from nora.infra.sql.schema_registry import RESOURCE

_A, _RUN = AUDIT_LOG.c, SERVICE_INSTANCE.c
_UNIT = RESOURCE.alias("unit_of_entry")
#: The most parts of one entry that are told.
_PARTS = 500


@dataclass(frozen=True, slots=True)
class Viewer:
    """Who reads: somebody who may see these units, and whether also what belongs to none. Their own
    sign-ins are told to `person` alone, whatever else anybody may see."""

    units: frozenset[str] = frozenset()
    instance: bool = False
    person: str | None = None


@dataclass(frozen=True, slots=True)
class LoggedEntry:
    id: UUID
    kind: str
    began_at: datetime
    ended_at: datetime | None
    duration_ms: int | None
    status: str | None
    status_code: str | None
    error_type: str | None
    cause: str | None
    actor: str
    unit: str | None
    room_id: UUID | None
    parent_id: UUID | None
    taken_up_by_id: UUID | None
    pass_id: str | None
    trace_id: str | None
    #: The release that did it.
    version: str
    #: The release of the next run of that process, where there was one.
    next_version: str | None
    targets: tuple[str, ...] = ()
    counts: dict[tuple[str, str], int] = field(default_factory=dict)
    usage: dict[str, Any] | None = None


class SqlAuditReads:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine, self._units_of = reading(engine), engine

    async def logged_entries(
        self, viewer: Viewer, *, limit: int, before: UUID | None = None,
        kinds: Collection[str] = (), status: str | None = None, unit: str | None = None,
        since: datetime | None = None, until: datetime | None = None,
    ) -> list[LoggedEntry]:
        """Entries that are part of no other, the latest first, from before `before` on."""
        first_id = sa.func.audit_log_first_id
        which: list[sa.ColumnElement[bool]] = [_A.parent_id.is_(None)]
        which += [] if before is None else [_A.id < before]
        which += [_A.kind.in_(kinds)] if kinds else []
        which += [] if status is None else [_A.status == status]
        which += [] if unit is None else [_UNIT.c.slug == unit]
        which += [] if since is None else [_A.id >= first_id(since)]
        which += [] if until is None else [_A.id < first_id(until)]
        async with self._engine.connect() as conn:
            return await self._told(conn, viewer, *which, limit=limit)

    async def logged_entry(
        self, viewer: Viewer, id_: UUID,
    ) -> tuple[LoggedEntry, list[LoggedEntry]] | None:
        """One entry and its parts in the order of time. None where there is none to see."""
        async with self._engine.connect() as conn:
            found = await self._told(conn, viewer, _A.id == id_, limit=1)
            if not found:
                return None
            parts = await self._told(conn, viewer, _A.parent_id == id_, limit=_PARTS)
        return found[0], parts[::-1]

    async def logged_pass(self, viewer: Viewer, pass_id: str) -> LoggedEntry | None:
        """The last entry of the pass that her memory knows by `pass_id`."""
        async with self._engine.connect() as conn:
            found = await self._told(conn, viewer, _A.pass_id == pass_id, limit=1)
        return found[0] if found else None

    async def _told(
        self, conn: AsyncConnection, viewer: Viewer, *which: sa.ColumnElement[bool], limit: int,
    ) -> list[LoggedEntry]:
        later = SERVICE_INSTANCE.alias("later").c
        following = sa.select(later.version).where(
            later.service == _RUN.service, later.id > _RUN.id,
        ).order_by(later.id).limit(1).scalar_subquery()
        said = {one.name for one in fields(LoggedEntry)} & set(_A.keys())
        seen = _seen(viewer, units_on(self._units_of))
        rows = (await conn.execute(sa.select(
            *(_A[name] for name in said), _UNIT.c.slug.label("unit"), _RUN.version,
            following.label("next_version"),
        ).join_from(AUDIT_LOG, SERVICE_INSTANCE, _RUN.id == _A.service_instance_id).outerjoin(
            _UNIT, _UNIT.c.id == _A.unit_id,
        ).where(seen, *which).order_by(_A.id.desc()).limit(limit))).mappings().all()
        if not rows:
            return []
        ids = [row["id"] for row in rows]
        targets: dict[UUID, list[str]] = {id_: [] for id_ in ids}
        counts: dict[UUID, dict[tuple[str, str], int]] = {id_: {} for id_ in ids}
        target, count, used = AUDIT_LOG_TARGET.c, AUDIT_LOG_COUNT.c, AUDIT_LOG_USAGE.c
        name = sa.func.coalesce(target.name, sa.cast(target.object_id, sa.Text)).label("name")
        for row in await conn.execute(sa.select(target.entry_id, name).where(
                target.entry_id.in_(ids), name.is_not(None)).order_by(target.position)):
            targets[row.entry_id].append(row.name)
        for row in await conn.execute(sa.select(AUDIT_LOG_COUNT).where(count.entry_id.in_(ids))):
            counts[row.entry_id][row.part, row.sort] = row.n
        usage = {row["entry_id"]: {name: value for name, value in row.items() if name != "entry_id"}
                 for row in (await conn.execute(sa.select(AUDIT_LOG_USAGE).where(
                     used.entry_id.in_(ids)))).mappings()}
        return [LoggedEntry(**row, targets=tuple(targets[row["id"]]), counts=counts[row["id"]],
                            usage=usage.get(row["id"])) for row in rows]


def _seen(viewer: Viewer, on: frozenset[str] | None) -> sa.ColumnElement[bool]:
    """Whether `viewer` may see an entry; nobody that of a private room or of a unit not `on`."""
    private = sa.and_(_A.actor == "nora", _A.unit_id.is_(None), ~_A.unplaced)
    own = _A.kind.startswith(OWN_SIGN_INS, autoescape=True)
    asking = sa.select(MANAGED_PERSON.c.id).where(
        MANAGED_PERSON.c.person_id == viewer.person).scalar_subquery()
    return sa.or_(sa.and_(own, _A.person_id == asking), sa.and_(~own, ~private, sa.or_(
        _UNIT.c.slug.in_(viewer.units if on is None else viewer.units & on),
        sa.and_(_A.unit_id.is_(None), sa.literal(viewer.instance)))))
