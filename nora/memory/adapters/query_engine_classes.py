"""Live rows read for a member as what many share, once, and what each has of its own.

Whether a member may see a row turns on its room, limits, evidence and people, which thousands
of rows share. Rows alike in all of it are one class, decided once by the one rule.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.mobility import current_build_id
from nora.infra.sql.schema import METADATA
from nora.memory.adapters.query_engine_rows import (
    ROUTE_UNIT,
    ROUTED,
    GraphReadError,
    RowRoute,
    _check_source,
    live_fields,
    table_row_revoked,
)
from nora.memory.domain.sightings import SIGHTING_PART

#: What the shape of a row says beside its limits and times; no words of anybody.
_SHAPE = ("person_id", "message_id", "reasoning", "confidence", "form", "trigger", "owed_to",
          "ending", "source_kind", "operation")
#: Read of each row for itself, because no rule on who may see it asks for it. Anything not
#: named here is part of the class, so a new field parts the classes and never joins two.
_OWN = frozenset({
    *_SHAPE, "occurred_at", "asserted_at", "valid_from", "valid_to", "ended_at", "replaces",
    "id", "sha256", "filename", "media_type", "src_id", "dst_id", "hidden_at",
    "pointer_kind", "pointer_ref", "possible_successor",
})


@dataclass(frozen=True, slots=True)
class ClassedRows:
    """Rows by id: their route, their image and revocation, and the class each belongs to."""

    routes: dict[str, RowRoute] = field(default_factory=dict)
    versions: dict[str, tuple[Mapping[str, Any], bool]] = field(default_factory=dict)
    classes: dict[str, str] = field(default_factory=dict)

    def heads(self, unsent: set[str], closed: frozenset[str] = frozenset()) -> dict[str, str]:
        """By each id the one row that is decided for all of its class. A sighting, a row with no
        version and one closed by its id are decided alone: that is not in their image."""
        first: dict[tuple[object, ...], str] = {}
        found = {}
        for key, route in self.routes.items():
            image, revoked = self.versions.get(key, (None, False))
            alone = image is None or image.get("part") == SIGHTING_PART or key in closed
            found[key] = key if alone else first.setdefault(
                (route.source, self.classes[key], route.tombstoned, route.revoked, revoked,
                 key in unsent), key)
        return found


def _fields(source: str) -> dict[str, Any]:
    table = METADATA.tables[source]
    return live_fields(source, table) | {name: table.c[name] for name in _SHAPE if name in table.c}


@lru_cache(maxsize=len(ROUTED))
def _own_names(source: str) -> tuple[str, ...]:
    return tuple(name for name in _fields(source) if name in _OWN)


def _ids(source: str) -> str:
    return f"ids_{source}"


def _path(source: str) -> sa.Select[Any]:
    r, table, fields = REGISTRY.c, METADATA.tables[source], _fields(source)
    c, own = table.c, _own_names(source)
    key = c["graph_id"] if "graph_id" in c else c["id"]
    shared = sa.func.json_build_object(*(
        part for name, value in fields.items() if name not in own for part in (name, value)))
    here = sa.and_(
        c.unit == r.unit, key == r.id, r.state != "tombstoned",
        *((c.build_id == current_build_id(),) if "build_id" in c else ()))
    return sa.select(
        r.id, r.table_name, r.kind, r.state, r.occurred_at, r.content_hash,
        sa.case((key.is_(None), sa.func.nora_graph_revoked(r.unit, r.id)),
                else_=table_row_revoked(source, table, ROUTE_UNIT, replay=False)).label("revoked"),
        sa.case((key.is_not(None), sa.cast(shared, sa.Text))).label("shared"),
        sa.func.json_build_array(*(fields[name] for name in own), type_=sa.JSON).label("own"),
    ).select_from(REGISTRY.outerjoin(table, here)).where(
        r.unit == ROUTE_UNIT, r.id == sa.any_(sa.bindparam(_ids(source), type_=ARRAY(sa.Text))))


@lru_cache(maxsize=64)
def _statement(sources: tuple[str, ...]) -> sa.CompoundSelect[Any]:
    return sa.union_all(*map(_path, sources))


async def read_classed_rows(
    conn: AsyncConnection, unit: str, ids: tuple[str, ...], tables: Mapping[str, str],
) -> ClassedRows:
    """The route and image of each of `ids` now, and its class; `tables` names those it knows."""
    known = {key: tables[key] for key in ids if key in tables}
    if left := [key for key in ids if key not in known]:
        r = REGISTRY.c
        known.update((await conn.execute(
            sa.select(r.id, r.table_name).where(r.unit == ROUTE_UNIT, r.id == sa.any_(
                sa.bindparam("ids", type_=ARRAY(sa.Text)))),
            {ROUTE_UNIT.key: unit, "ids": left})).all())
    by_source: dict[str, list[str]] = defaultdict(list)
    for key, source in known.items():
        if source not in ROUTED:
            raise GraphReadError("registry_route_unavailable")
        by_source[source].append(key)
    if not by_source:
        return ClassedRows()
    rows, images = ClassedRows(), dict[str, dict[str, Any]]()
    for key, table, kind, state, at, digest, revoked, shared, own in await conn.execute(
        _statement(tuple(sorted(by_source))),
        {ROUTE_UNIT.key: unit, **{_ids(source): keys for source, keys in by_source.items()}},
    ):
        source = _check_source(table, kind)
        if key in rows.routes:
            raise GraphReadError("row_version_ambiguous")
        rows.routes[key] = RowRoute(
            key, source, kind, state == "tombstoned", bool(revoked), at, digest)
        if shared is None:
            continue
        if (image := images.get(shared)) is None:
            image = images[shared] = json.loads(shared)
        rows.classes[key] = shared
        rows.versions[key] = (
            {**image, **dict(zip(_own_names(source), own, strict=True))}, bool(revoked))
    return rows
