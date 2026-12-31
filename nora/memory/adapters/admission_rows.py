"""Read admission facts through the unit's registry and the registered planes."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from typing import Any, Literal, cast

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from sqlalchemy.sql import FromClause

from nora.agent.egress import text_fragments
from nora.domain.graph_registration import identities_column
from nora.domain.lineage import Lineage
from nora.infra.sql.aggregate_revocations import aggregate_unavailable
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    EDGE,
    ENTITY,
    GRAPH_DEED,
    GRAPH_EXCHANGE,
    GRAPH_STIMULUS,
    INTENTION,
    NORA_ACT,
    REGISTRY,
)
from nora.infra.sql.engine import sql_clock
from nora.infra.sql.graph_revocations import graph_visible, visible_message_parent
from nora.infra.sql.mobility import current_build_id
from nora.infra.sql.schema import MESSAGES, METADATA
from nora.infra.sql.social_item_writes import held_place
from nora.memory.adapters.first_hand import SPOKEN, lineage_of_words
from nora.memory.adapters.query_engine_told import _stands
from nora.memory.app.admission_identity import AdmissionIdentity
from nora.memory.domain.admission_ports import AdmissionUnavailableError
from nora.memory.domain.admission_proposals import (
    Condition,
    IdentityAuthor,
    RowFacts,
    SourceReference,
)
from nora.memory.domain.events import Event
from nora.memory.domain.graph import Kind
from nora.memory.domain.registration import AGGREGATE_FAMILIES, ITEM_SOURCES
from nora.memory.domain.revisions import KEPT, NAMES
from nora.memory.domain.told_of import acquaintances_in

GRAPH_TABLES = {table.name: table for table in (CLAIM, EDGE, ENTITY, INTENTION)}
_PLANES = (
    "kind",
    "basis",
    "state",
    "unit",
    "origin_room",
    "exposure",
    "lineage", "asserted_at",
)
_SPEECH = {"messages", "message_edit", "message_reaction"}


class SqlAdmissionRows:
    def __init__(self, engine: AsyncEngine, identity: AdmissionIdentity) -> None:
        self._engine = engine
        self._identity = identity

    async def read(self, unit: str, ids: frozenset[str]) -> Mapping[str, RowFacts]:
        try:
            async with self._engine.connect() as raw:
                conn = await raw.execution_options(isolation_level="REPEATABLE READ")
                result: dict[str, RowFacts] = {}
                pending: set[str] = set(ids)
                visited: set[str] = set()
                while pending:
                    result.update(await self._batch(conn, unit, pending))
                    forward = await self._dependencies(conn, unit, pending)
                    for source, targets in forward.items():
                        if source in result:
                            result[source] = replace(result[source], dependencies=tuple(targets))
                    visited.update(pending)
                    pending = {target for targets in forward.values() for target in targets}
                    pending.difference_update(visited)
                return result
        except sa.exc.SQLAlchemyError as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc

    async def on(
        self, conn: AsyncConnection, unit: str, graph_id: str,
    ) -> Mapping[str, RowFacts]:
        """One row, as the caller's own transaction sees it."""
        return await self._batch(conn, unit, {graph_id})

    async def _batch(
        self,
        conn: AsyncConnection,
        unit: str,
        ids: set[str],
    ) -> dict[str, RowFacts]:
        exchange = GRAPH_EXCHANGE.c
        revoked_exchange = sa.exists(sa.select(exchange.graph_id).where(
            exchange.unit == unit, exchange.graph_id == REGISTRY.c.id,
            sa.func.nora_exchange_revoked(unit, sa.func.to_jsonb(exchange.members)),
        ))
        deed = GRAPH_DEED.c
        revoked_deed = sa.exists(sa.select(deed.graph_id).where(
            deed.unit == unit, deed.graph_id == REGISTRY.c.id,
            sa.func.nora_deed_revoked(
                unit, deed.started_by, deed.intention_id, sa.func.to_jsonb(deed["items"]),
            ),
        ))
        registry = dict(
            (
                await conn.execute(
                    sa.select(REGISTRY.c.id, REGISTRY.c.kind).where(
                        REGISTRY.c.unit == unit, REGISTRY.c.id.in_(ids),
                        ~sa.func.nora_graph_revoked(unit, REGISTRY.c.id),
                        sa.or_(REGISTRY.c.table_name.is_distinct_from("graph_exchange"),
                               ~revoked_exchange),
                        sa.or_(REGISTRY.c.table_name.is_distinct_from("graph_deed"),
                               ~revoked_deed),
                    )
                )
            ).all()
        )
        found: dict[str, RowFacts] = {}
        for kind in set(registry.values()):
            keys = {key for key, value in registry.items() if value == kind}
            tables = (
                ITEM_SOURCES
                if kind == "item"
                else AGGREGATE_FAMILIES
                if kind == "aggregate"
                else {kind: GRAPH_TABLES[kind]}
            )
            graph_id = "graph_id" if kind in ("item", "aggregate") else "id"
            for name in tables:
                if not keys:
                    break
                table = METADATA.tables[name]
                values = await conn.execute(
                    _select(table, graph_id, sql_clock(conn, None)).where(
                        table.c[graph_id].in_(keys), table.c.unit == unit
                    )
                )
                # Builds can share a graph ID: the current build's row is the one read last.
                for row in sorted(values.mappings(), key=lambda r: r.get("current", True)):
                    found[row["id"]] = await self._facts(name, row)
                    keys.discard(row["id"])
            if keys:
                raise AdmissionUnavailableError(commit_uncertain=False)
        return found

    @staticmethod
    async def _dependencies(
        conn: AsyncConnection,
        unit: str,
        ids: set[str],
    ) -> dict[str, list[str]]:
        edges = await conn.execute(
            sa.select(EDGE.c.src_id, EDGE.c.dst_id).where(
                EDGE.c.unit == unit,
                EDGE.c.state == "live",
                EDGE.c.type.in_(("draws_on", "rests_on")),
                EDGE.c.src_id.in_(ids),
            )
        )
        result: dict[str, list[str]] = {}
        for source, target in edges:
            result.setdefault(source, []).append(target)
        return result

    async def _facts(self, table: str, row: sa.RowMapping) -> RowFacts:
        origin, unit = row["origin_room"], row["unit"]
        platform = row.get("source_platform")
        room = await self._identity.stored_room(origin, unit, platform=platform) if origin else None
        author: IdentityAuthor | Literal["nora"] | None = None
        if row.get("document_write") or table == "graph_deed" or (
            table == "nora_pass_output"
            and row.get("output_kind") in ("handoff_note", "deed_answer")
        ):
            author = "nora"
        if table in _SPEECH:
            sender = row["sender"]
            if row.get("source_is_nora") or self._identity.is_nora(platform, sender):
                author = "nora"
            elif sender and row["sender_identity"]:
                identity = await self._identity.identity(row["sender_identity"])
                if identity is not None:
                    author = IdentityAuthor(identity)
        spoke = row["identities"] if table == "graph_exchange" else ()
        known = [person for person in spoke if await self._identity.identity(person) is not None]
        is_dm = row.get("source_room_type") == "dm" or bool(room and room.is_dm)
        origin_id = room.id if room and room.unit == unit else (None if is_dm else origin)
        return RowFacts(
            row["id"],
            cast(Kind, row["kind"]),
            row["basis"],
            row["state"],
            unit,
            origin_id,
            is_dm,
            tuple(row["identities"]),
            row["exposure"],
            Lineage.from_json(row["lineage"], origin=origin),
            form=row.get("form"),
            trigger=row.get("trigger"),
            delivery_mode=row.get("delivery_mode"),
            pointer_kind=row.get("pointer_kind"),
            source=table if table in ITEM_SOURCES else AGGREGATE_FAMILIES.get(table),
            author=author,
            source_ref=SourceReference(row["source_ref_kind"], row["source_ref_value"])
            if row.get("source_ref_kind") is not None else None,
            fetched_url=row.get("fetched_url"),
            table=table, evidence_at=row["evidence_at"],
            verdict_ending=row.get("ending") if table == "intention_verdict" else None,
            aimed_at_nora=bool(row.get("aimed_at_nora")), known_speaker=bool(known),
            pointer_ref=row.get("pointer_ref"), part=row.get("part"),
            edge_type=row.get("type") if table == "edge" else None,
            asserted_at=row["asserted_at"], window_end=row.get("window_end"),
            has_place_tag=bool(row.get("has_place_tag")), current=row.get("current", True),
            output_kind=row.get("output_kind"),
            deed_revision=row.get("revision") if table == "graph_deed" else None,
            about_nora_only=bool(row.get("about_nora_only")),
            about_acquaintances=frozenset[str]().union(*(
                acquaintances_in(Lineage.from_json(held))
                for held in row.get("about_lineages") or ())),
            deadline=row.get("deadline") if table == "intention" else None,
            drop_when_form=row.get("drop_when_form") if table == "intention" else None,
            drop_when=row.get("drop_when") if table == "intention" else None,
            date_moves=row.get("date_moves") or 0,
            event=Event.from_json(row.get("event")) if table == "intention" else None,
            finished_job=bool(row.get("finished_job")),
            on_nora_message=bool(row.get("on_nora_message")), words=_words(row),
            condition=_held_condition(row) if table == "intention" else None,
            parts={name: row[name] for name in (*NAMES, *KEPT)} if table == "claim" else {},
        )


def _held_condition(row: sa.RowMapping) -> Condition | None:
    guard = "done_when" if row["form"] == "achieve" else "holds_while"
    form = row[f"{guard}_form"]
    return Condition(form, row[guard]) if form is not None else None


def _words(row: sa.RowMapping) -> str | None:
    """What a message says, or an intention in every part, its conditions and event included."""
    if row.get("words") is None:
        return None
    return "\n".join(text_fragments(
        [row.get(name) for name in (
            "words", "done_when", "holds_while", "drop_when", "trigger", "event")]))


def _document_write(table: sa.Table) -> sa.ColumnElement[bool]:
    return sa.exists(sa.select(1).where(
        NORA_ACT.c.id == table.c.act_id, NORA_ACT.c.unit == table.c.unit,
        NORA_ACT.c.executor == "document.write",
    ))


def _finished_job(table: sa.Table) -> sa.ColumnElement[bool]:
    return sa.and_(table.c.verdict == "done", sa.exists(sa.select(1).where(
        NORA_ACT.c.id == table.c.act_id, NORA_ACT.c.unit == table.c.unit,
        NORA_ACT.c.act_kind == "delegation",
    )))


def _about_nora_only(table: sa.Table) -> sa.ColumnElement[bool]:
    e_tbl, ent_tbl = EDGE.alias("claim_about_edge"), ENTITY.alias("claim_about_entity")
    e, ent = e_tbl.c, ent_tbl.c
    has_nora = sa.exists(sa.select(1).select_from(
        e_tbl.join(ent_tbl, (ent.unit == e.unit) & (ent.id == e.dst_id)),
    ).where(
        e.unit == table.c.unit, e.src_id == table.c.id, e.type == "about", e.state == "live",
        ent.pointer_kind == "nora", ent.pointer_ref == "nora",
    ))
    has_other = sa.exists(sa.select(1).select_from(
        e_tbl.join(ent_tbl, (ent.unit == e.unit) & (ent.id == e.dst_id)),
    ).where(
        e.unit == table.c.unit, e.src_id == table.c.id, e.type == "about", e.state == "live",
        sa.or_(ent.pointer_kind.is_distinct_from("nora"), ent.pointer_ref.is_distinct_from("nora")),
    ))
    return sa.and_(
        has_nora, ~has_other, sa.func.coalesce(sa.func.cardinality(table.c.identities), 0) == 0,
    )


def _about_lineages(table: sa.Table) -> sa.ScalarSelect[Any]:
    """The sources of every entity a row is about that is no pointer: they say who it is of."""
    e_tbl, ent_tbl = EDGE.alias("told_of_edge"), ENTITY.alias("told_of_entity")
    e, ent = e_tbl.c, ent_tbl.c
    return sa.select(sa.func.jsonb_agg(ent.lineage)).select_from(
        e_tbl.join(ent_tbl, (ent.unit == e.unit) & (ent.id == e.dst_id)),
    ).where(
        e.unit == table.c.unit, e.src_id == table.c.id, e.type == "about", e.state == "live",
        ent.pointer_kind.is_(None),
    ).scalar_subquery()


def _select(table: sa.Table, id_column: str, until: datetime | None) -> sa.Select:
    visibility = (graph_visible(table) if id_column == "graph_id"
                  else ~sa.func.nora_graph_revoked(table.c.unit, table.c.id))
    current: sa.ColumnElement[bool] | None = None
    if table.name in AGGREGATE_FAMILIES and "build_id" in table.c:
        visibility &= ~aggregate_unavailable(table)
        current = sa.func.coalesce(table.c.build_id == current_build_id(), sa.false())
    lineage: sa.ColumnElement = table.c.lineage
    if table.name in AGGREGATE_FAMILIES and "build_lineage" in table.c:
        lineage = sa.case(
            (lineage == sa.cast(sa.literal("{}"), JSONB), table.c.build_lineage),
            else_=lineage,
        )
    if table.name in SPOKEN:
        lineage = lineage_of_words(table)
    needed = [
        table.c[id_column].label("id"), lineage.label("lineage"),
        *(table.c[name] for name in _PLANES if name != "lineage"),
    ]
    needed.append(table.c[identities_column(table.name)].label("identities"))
    needed.append(sa.func.coalesce(table.c.occurred_at, table.c.asserted_at).label(
        "evidence_at",
    ))
    needed.extend(
        table.c[name]
        for name in ("form", "trigger", "delivery_mode", "pointer_kind", "pointer_ref",
                     "part", "ending", "source_ref_kind", "source_ref_value",
                     "window_end", "deadline", "drop_when_form", "drop_when", "date_moves",
                     *(("event",) if table.name == "intention" else ()),
                     *(("type",) if table.name == "edge" else ()))
        if name in table.c
    )
    if current is not None:
        needed.append(current.label("current"))
    if table.name == "nora_act_outcome":
        needed.append(_document_write(table).label("document_write"))
        needed.append(_finished_job(table).label("finished_job"))
    if table.name == "nora_pass_output":
        needed.append(table.c.output_kind)
    if table.name == "graph_deed":
        needed.append(table.c.revision)
    if table.name in ("intention", "messages"):
        needed.append(table.c["content" if table.name == "intention" else "body"].label("words"))
    if table.name == "intention":
        needed.extend((table.c.done_when, table.c.holds_while,
                       table.c.done_when_form, table.c.holds_while_form))
    if table.name in ("claim", "intention"):
        needed.append(_about_lineages(table).label("about_lineages"))
    if table.name == "claim":
        needed.append(_about_nora_only(table).label("about_nora_only"))
        needed.extend(table.c[name] for name in (*NAMES, *KEPT) if name != "window_end")
    if table.name == "fetched_pages":
        needed.append(table.c.url.label("fetched_url"))
    if table.name == "social_item":
        needed.append(held_place(table).label("has_place_tag"))
    if table.name == "graph_exchange":
        needed.append(table.c.platform.label("source_platform"))
    source: FromClause = table
    if table.name in ITEM_SOURCES:
        stimulus = GRAPH_STIMULUS.c
        source = table.outerjoin(GRAPH_STIMULUS, sa.and_(
            stimulus.unit == table.c.unit, stimulus.graph_id == table.c.graph_id,
            stimulus.kind == "strong_cue", stimulus.occurrence == "",
            stimulus.cues.contains(["addresses_nora"]),
        ))
        aimed = stimulus.graph_id.is_not(None)
        if table.name in _SPEECH:  # What was taken back corrects nothing.
            aimed &= _stands(table.c.get("message_id", table.c.id), until)
        needed.append(aimed.label("aimed_at_nora"))
    if table.name == "message_delete":
        source = source.join(MESSAGES, MESSAGES.c.id == table.c.message_id)
        needed.extend((
            MESSAGES.c.platform.label("source_platform"),
            MESSAGES.c.conversation_type.label("source_room_type"),
            MESSAGES.c.is_nora.label("on_nora_message"),
        ))
    if table.name == "media_item":
        source = source.outerjoin(MESSAGES, MESSAGES.c.id == table.c.message_id)
        needed.append(MESSAGES.c.is_nora.label("on_nora_message"))
    if table.name not in _SPEECH:
        stmt = sa.select(*needed).select_from(source)
        return stmt.where(visibility)
    parent = MESSAGES
    sender = parent if table.name == "message_edit" else table
    stmt = sa.select(
        *needed,
        sender.c.sender_id.label("sender"),
        sender.c.person_id.label("sender_identity"),
        parent.c.platform.label("source_platform"),
        parent.c.conversation_type.label("source_room_type"),
        (parent.c.is_nora if sender is parent else sa.literal(0)).label("source_is_nora"),
    )
    if table is parent:
        return stmt.select_from(source).where(visibility)
    return stmt.select_from(
        source.outerjoin(
            parent,
            (parent.c.id == table.c.message_id) & (parent.c.unit == table.c.unit),
        )
    ).where(visibility, visible_message_parent())
