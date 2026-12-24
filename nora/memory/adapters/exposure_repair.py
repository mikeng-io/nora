"""Command: python -m nora.memory.adapters.exposure_repair --config PATH [--apply].

Lower the exposure of stored claims and intentions that no source explains, with the edges written
with them. Without --apply it writes nothing. It prints counts only.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora import config
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, INTENTION, MEDIA_ITEM
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.graph_revocations import lock_claim_unit, visible_message_parent
from nora.infra.sql.held_media import social_item_hidden
from nora.infra.sql.schema import MESSAGES, METADATA, PLATFORM_OBSERVATION, SOCIAL_ITEM
from nora.memory.adapters.admission_rows import SqlAdmissionRows
from nora.memory.adapters.support_revocation import derived_revoked
from nora.memory.app.admission_identity import AdmissionIdentity
from nora.memory.domain.admission_ports import AdmissionUnavailableError
from nora.memory.domain.admission_proposals import RowFacts
from nora.memory.domain.exposure_repair import Decision, StoredLinks, decide_exposures, demanded
from nora.memory.domain.registration import DERIVED_SUPPORT_SOURCES
from nora.persons import Persons
from nora.policy import Policy

_TABLES = {"claim": CLAIM, "intention": INTENTION}
_BATCH = 1000

#: Kind, part, state, outcome, stored exposure and exposure now.
Count = tuple[str, str, str, str, str, str]


class RowsChangedError(RuntimeError):
    """A row to repair changed since it was read. Nothing was written."""


async def repair_exposures(engine: AsyncEngine, *, apply: bool) -> Counter[Count]:
    """Decide every claim and intention, and write the lowered ones, a unit at a time."""
    counts: Counter[Count] = Counter()
    async with engine.connect() as conn:
        units = sorted(await conn.scalars(sa.union(*(
            sa.select(table.c.unit) for table in _TABLES.values()))))
    for unit in units:
        async with engine.connect() as conn:
            links = await _links(conn, unit)
        refs = {ref for link in links.values() for ref in (link.base, *link.targets) if ref}
        facts = await _facts(engine, unit, {*links, *refs})
        decided = decide_exposures(facts, links)
        if apply:
            async with engine.begin() as conn:
                await _write(conn, unit, facts, decided)
        for id_, decision in decided.items():
            row = facts[id_]
            counts[(row.kind, row.part or "", row.state, decision.outcome,
                    decision.stored, decision.exposure)] += 1
    return counts


async def _links(conn: AsyncConnection, unit: str) -> dict[str, StoredLinks]:
    """Each row's base and the targets of the links it was written with."""
    e = EDGE.c
    # The about links to its people are computed after a row, so its exposure never came from them.
    written = sa.or_(e.basis != "computed", e.type == "closed_by")
    links: dict[str, StoredLinks] = {}
    for table in _TABLES.values():
        c = table.c
        rows = await conn.execute(sa.select(
            c.id, c.replaces, c["pass"].is_not(None).label("admitted"),
            sa.func.array_agg(sa.distinct(e.dst_id)).filter(e.id.is_not(None)).label("targets"),
            sa.func.coalesce(sa.func.bool_and(e.state == "live"), sa.true()).label("whole"),
        ).select_from(table.outerjoin(EDGE, sa.and_(
            e.unit == c.unit, e.src_id == c.id, written,
        ))).where(c.unit == unit).group_by(c.id, c.unit))
        for row in rows:
            links[row.id] = StoredLinks(
                row.replaces, tuple(row.targets or ()), row.admitted, row.whole)
    return links


async def _facts(engine: AsyncEngine, unit: str, ids: Collection[str]) -> dict[str, RowFacts]:
    # Rooms and authors have no part in an exposure, so no identity backend is asked for them.
    rows = SqlAdmissionRows(engine, AdmissionIdentity(Persons({}, {}), Policy(())))
    found: dict[str, RowFacts] = {}
    ordered = tuple(sorted(ids))
    for start in range(0, len(ordered), _BATCH):
        batch = ordered[start:start + _BATCH]
        read = await _readable(rows, unit, batch)
        async with engine.connect() as conn:
            withdrawn = await _withdrawn(conn, unit, batch)
            parents = await _parents(conn, unit, batch)
        for id_, row in read.items():
            above = parents.get(id_, ())
            if id_ not in withdrawn and None not in above:
                found[id_] = demanded(row, (value for value in above if value is not None))
    return found


async def _readable(
    rows: SqlAdmissionRows, unit: str, ids: tuple[str, ...],
) -> Mapping[str, RowFacts]:
    """The rows admission can read. One it can't fails its whole batch, so the batch is halved."""
    try:
        return await rows.read(unit, frozenset(ids))
    except AdmissionUnavailableError as exc:
        if isinstance(exc.__cause__, sa.exc.SQLAlchemyError):
            raise
        if len(ids) == 1:
            return {}
        half = len(ids) // 2
        first = await _readable(rows, unit, ids[:half])
        return {**first, **await _readable(rows, unit, ids[half:])}


async def _withdrawn(conn: AsyncConnection, unit: str, ids: tuple[str, ...]) -> set[str]:
    """The sources whose own source was revoked, and the posts removed where they were posted."""
    found: set[str] = set()
    gone = {source: derived_revoked(source) for source in DERIVED_SUPPORT_SOURCES}
    gone["social_item"] = social_item_hidden(SOCIAL_ITEM.c.network, SOCIAL_ITEM.c.item_id)
    for source, condition in gone.items():
        c = METADATA.tables[source].c
        found.update(await conn.scalars(sa.select(c.graph_id).where(
            c.unit == unit, c.graph_id.in_(ids), condition)))
    return found


async def _parents(
    conn: AsyncConnection, unit: str, ids: tuple[str, ...],
) -> dict[str, tuple[str | None, ...]]:
    """The exposure of the message a row belongs to; None is one that can't be shown now."""
    observed = PLATFORM_OBSERVATION.c
    parents: dict[str, tuple[str | None, ...]] = {}
    for child, parent in (
        (MEDIA_ITEM.c, MEDIA_ITEM.c.message_id),
        (observed, observed.target_message_id), (observed, observed.delivered_message_id),
    ):
        rows = await conn.execute(sa.select(child.graph_id, sa.case(
            (visible_message_parent(), MESSAGES.c.exposure))).select_from(
            child.graph_id.table.outerjoin(MESSAGES, MESSAGES.c.id == parent),
        ).where(child.unit == unit, child.graph_id.in_(ids), parent.is_not(None)))
        for id_, exposure in rows:
            parents[id_] = (*parents.get(id_, ()), exposure)
    return parents


async def _write(
    conn: AsyncConnection, unit: str, facts: Mapping[str, RowFacts],
    decided: Mapping[str, Decision],
) -> None:
    groups: dict[tuple[str, str, str], list[str]] = {}
    for id_, decision in decided.items():
        if decision.outcome == "lowered":
            key = (facts[id_].kind, decision.stored, decision.exposure)
            groups.setdefault(key, []).append(id_)
    if not groups:
        return
    await conn.execute(sa.text("SET LOCAL lock_timeout = '10s'"))
    await lock_claim_unit(conn, unit)
    # Each row's search trigger takes a lock until commit; this one stands for all of them.
    await conn.execute(sa.select(sa.func.nora_graph_visibility_hold()))
    for (kind, stored, exposure), ids in sorted(groups.items()):
        table = _TABLES[kind]
        chosen = sa.any_(sa.literal(ids, pg.ARRAY(sa.Text)))
        written = await conn.execute(sa.update(table).where(
            table.c.unit == unit, table.c.id == chosen, table.c.exposure == stored,
        ).values(exposure=exposure))
        if written.rowcount != len(ids):
            raise RowsChangedError(f"{kind} rows changed since they were read; run it again")
        await conn.execute(_edges(unit, table, chosen, stored, exposure))


def _edges(
    unit: str, table: sa.Table, chosen: sa.ColumnElement, stored: str, exposure: str,
) -> sa.Update:
    """The links a row was written with share its exposure."""
    # A computed one takes its target's, and one proposed later or on its own evidence has its own.
    e, evidence = EDGE.c, EDGE.alias("evidence").c
    return sa.update(EDGE).where(
        e.unit == unit, e.src_id == chosen, e.exposure == stored, e.basis != "computed",
        e["pass"] == sa.select(table.c["pass"]).where(
            table.c.unit == e.unit, table.c.id == e.src_id).scalar_subquery(),
        ~sa.exists().where(evidence.unit == e.unit, evidence.src_id == e.id),
    ).values(exposure=exposure)


def report(counts: Mapping[Count, int]) -> Iterable[str]:
    for (kind, part, state, outcome, stored, exposure), count in sorted(counts.items()):
        change = f"{stored}->{exposure}" if outcome == "lowered" else stored
        yield f"{kind} part={part or '-'} state={state} {outcome} {change} rows={count}"


async def _run(path: Path, *, apply: bool) -> None:
    cfg = config.load(path, require_secrets=False)
    url = cfg.credentials.get(cfg.store.database_url_env)
    if not url:
        raise SystemExit(f"Postgres URL is missing ({cfg.store.database_url_env})")
    engine = create_sql_engine(url)
    try:
        for line in report(await repair_exposures(engine, apply=apply)):
            print(line)
        print("written" if apply else "dry run: nothing written, --apply writes")
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Lower stored exposures that no source explains")
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    parser.add_argument("--apply", action="store_true", help="write (default: a dry run)")
    args = parser.parse_args(argv)
    asyncio.run(_run(args.config, apply=args.apply))


if __name__ == "__main__":
    main()
