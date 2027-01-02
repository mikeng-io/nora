"""Read in-unit witnesses and close intentions through the graph transaction."""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.graph_registration import InputScope, inherited_scope
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.lineage import ROW, Lineage
from nora.domain.source_coverage import HEALTHY_OUTCOMES
from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    INTENTION,
    NORA_ACT,
    NORA_ACT_OUTCOME,
)
from nora.infra.sql.cognitive_graph_store import RowData, SqlCognitiveGraph
from nora.infra.sql.engine import sql_clock
from nora.infra.sql.graph_revocations import graph_visible, visible_message_parent
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.history import HISTORY_TABLES
from nora.infra.sql.item_retention import expired_between
from nora.infra.sql.schema import (
    MESSAGE_DELETE,
    MESSAGE_REACTION,
    MESSAGES,
    PLATFORM_OBSERVATION,
    ROW_HISTORY,
)
from nora.infra.sql.source_coverage import latest_outcome
from nora.memory.adapters.condition_sources import ConditionSources, Source
from nora.memory.adapters.intention_lineage import intention_lineages
from nora.memory.adapters.query_engine import SqlGraphQueryEngine
from nora.memory.adapters.query_engine_items import ITEM_FAMILIES, ItemKey, item_keys
from nora.memory.adapters.query_engine_ranges import never_sent
from nora.memory.app.condition_matcher import (
    ConditionMatcher,
    DeliveryAudiences,
    Evaluation,
    Witness,
)
from nora.memory.domain.admission_ports import AdmissionUnavailableError
from nora.memory.domain.conditions import (
    ActEvent,
    ConditionValue,
    Ending,
    IdentityEvent,
    ItemMatch,
    OwnDelivery,
    Predicate,
)
from nora.memory.domain.query_engine import (
    GraphReadBudget,
    GraphReadTime,
    GraphRow,
)
from nora.memory.domain.retrieval import RetrievalUnavailableError
from nora.memory.domain.time_trigger import decode_time_trigger

_FORMS = ("act_event", "identity_event", "predicate")
#: Items one item match opens at a time, each with up to two rows it matches through.
_ITEM_PAGE = 64
_ITEM_READ = GraphReadBudget(256, 256, 256, 256, 10)
#: The row states an opened row counts in: a live item or edge, an admitted entity.
_OPEN_STATES = frozenset({"live", "admitted"})
_ACT, _OUTCOME = NORA_ACT.c, NORA_ACT_OUTCOME.c
_INTENT = INTENTION.c


class SqlConditionMatcher:
    def __init__(
        self, engine: AsyncEngine, graph: SqlCognitiveGraph, *,
        queries: SqlGraphQueryEngine | None = None, rooms: DeliveryAudiences | None = None,
    ) -> None:
        self._engine = engine
        self._graph = graph
        self._matcher = ConditionMatcher()
        self._queries = queries
        self._rooms = rooms

    async def run_once(self, *, unit: str | None = None) -> None:
        async with self._engine.begin() as conn:
            await self._matcher.observe(batch=SqlIntentionBatch(
                conn, self._graph, unit=unit, queries=self._queries, rooms=self._rooms))


class SqlIntentionBatch:
    def __init__(
        self, conn: AsyncConnection, graph: SqlCognitiveGraph, *, pass_id: str | None = None,
        unit: str | None = None, queries: SqlGraphQueryEngine | None = None,
        rooms: DeliveryAudiences | None = None,
    ) -> None:
        self._conn = conn
        self._graph = graph
        # The audience read an item match opens its items through; without it none can fire.
        self._queries = queries
        self._rooms = rooms
        # Observe one unit only: its open intentions are the only ones this batch matches.
        self._unit = unit
        # The pass closing intentions in this batch, if a pass is: its edges carry the id.
        self._pass_id = pass_id
        self._sources = ConditionSources(conn)
        self._health: dict[tuple[str, Source], bool] = {}

    async def one(self, unit: str, intention: str) -> Mapping[str, object] | None:
        row = (await self._conn.execute(sa.select(INTENTION).where(
            _INTENT.unit == unit, _INTENT.id == intention,
        ).with_for_update())).mappings().one_or_none()
        return dict(row) if row is not None else None

    async def open(self) -> list[Mapping[str, object]]:
        table = INTENTION
        stmt = sa.select(table).where(
            _INTENT.state == "open",
            sa.or_(sa.and_(
                _INTENT.delivery_mode == "choose_moment",
                _INTENT.trigger["kind"].astext == "condition",
            ), *(
                _INTENT[f"{role}_form"].in_(_FORMS)
                for role in ("done_when", "holds_while", "drop_when")
            )),
        ).order_by(_INTENT.unit, _INTENT.id).with_for_update(skip_locked=True)
        if self._unit is not None:
            stmt = stmt.where(_INTENT.unit == self._unit)
        return [dict(row) for row in (await self._conn.execute(stmt)).mappings()]

    async def evaluate(
        self, intention: Mapping[str, Any], condition: ConditionValue, *, trigger: bool = False,
    ) -> Evaluation:
        if isinstance(condition, (ActEvent, OwnDelivery)):
            return await self._act(intention, condition, trigger=trigger)
        if isinstance(condition, ItemMatch):
            return await self._item_match(intention, condition)
        if isinstance(condition, IdentityEvent):
            if condition.text is None:
                return Evaluation("unknown")
            return await self._identity_event(intention, condition, trigger=trigger)
        return await self._predicate(intention, condition)

    def _semantic_now(self) -> datetime | None:
        return sql_clock(self._conn, None)

    async def _healthy(self, unit: str, source: Source) -> bool:
        key = unit, source
        if key not in self._health:
            now = self._semantic_now()
            ceiling = (
                int(now.timestamp() * 1000)
                if now is not None
                else sa.extract("epoch", sa.func.clock_timestamp()) * 1000
            )
            self._health[key] = await latest_outcome(
                self._conn, unit, *source, through_ms=ceiling, recorded_by=now,
            ) in HEALTHY_OUTCOMES
        return self._health[key]

    async def _sources_healthy(self, unit: str, sources: set[Source]) -> bool:
        return bool(sources) and all([await self._healthy(unit, source) for source in sources])

    async def _act(
        self, intention: Mapping[str, Any], condition: ActEvent | OwnDelivery, *, trigger: bool,
    ) -> Evaluation:
        unit = intention["unit"]
        stmt = (
            sa.select(NORA_ACT_OUTCOME, _ACT.executor, _ACT.destination, _ACT.act_kind)
            .join(NORA_ACT, sa.and_(_ACT.id == _OUTCOME.act_id, _ACT.unit == _OUTCOME.unit))
            .where(
                _OUTCOME.unit == unit, self._sources.act_match(intention, condition),
                _OUTCOME.graph_id.is_not(None), _OUTCOME.state == "live",
                _ACT.state == "live",
                graph_visible(NORA_ACT), graph_visible(NORA_ACT_OUTCOME),
            )
            .order_by(_OUTCOME.id.desc()).limit(1)
        )
        row = (await self._conn.execute(stmt)).mappings().one_or_none()
        if row is None or row["verdict"] == "uncertain":
            return Evaluation("unknown")
        done = row["verdict"] == "done"
        # The recorded success is the witness for the intention's own delivery.
        recorded_delivery = done and isinstance(condition, OwnDelivery) and not trigger
        if not recorded_delivery and not await self._sources_healthy(
            unit, self._sources.act_source(row),
        ):
            return Evaluation("unknown")
        return Evaluation(
            "true" if done else "false",
            _witness(row, row["asserted_at"], source=NORA_ACT_OUTCOME.name),
        )

    async def _series_pending(self, intention: Mapping[str, Any]) -> bool:
        """A closed claim counts only if its pass delivered; silence also closes one."""
        schedule = decode_time_trigger(intention["trigger"])
        if schedule is None or schedule.recurrence is None or schedule.stop_after_delivery:
            return False
        stimulus, claim = GRAPH_STIMULUS.c, GRAPH_STIMULUS_CLAIM.c
        # The act read's own filters, then its latest outcome: done, not uncertain or failed.
        latest = sa.select(_OUTCOME.verdict).where(
            _OUTCOME.unit == _ACT.unit, _OUTCOME.act_id == _ACT.id,
            _OUTCOME.graph_id.is_not(None), _OUTCOME.state == "live",
            graph_visible(NORA_ACT_OUTCOME),
        ).order_by(_OUTCOME.id.desc()).limit(1).scalar_subquery()
        delivered = sa.exists().where(
            _ACT.unit == claim.unit, _ACT["pass"] == claim.pass_id, _ACT.state == "live",
            graph_visible(NORA_ACT), self._sources.act_match(intention, OwnDelivery()),
            latest == "done",
        )
        published, completed = (await self._conn.execute(sa.select(
            sa.func.count(stimulus.occurrence), sa.func.count(claim.occurrence),
        ).select_from(GRAPH_STIMULUS.outerjoin(GRAPH_STIMULUS_CLAIM, sa.and_(
            claim.unit == stimulus.unit, claim.graph_id == stimulus.graph_id,
            claim.kind == stimulus.kind, claim.occurrence == stimulus.occurrence,
            claim.claimant == "proactive", claim.state == "closed", delivered,
        ))).where(
            stimulus.unit == intention["unit"], stimulus.graph_id == intention["id"],
            stimulus.kind == "intention_due",
        ))).one()
        return completed != published or schedule.occurrence(published) is not None

    async def _identity_event(
        self, intention: Mapping[str, Any], condition: IdentityEvent, *, trigger: bool,
    ) -> Evaluation:
        unit = intention["unit"]
        if not await self._sources_healthy(unit, await self._sources.resolve(intention, condition)):
            return Evaluation("unknown")
        now = self._semantic_now()
        m = MESSAGES.c
        stmt = sa.select(MESSAGES).where(
            m.unit == unit, m.person_id == condition.identity_id, m.platform == condition.platform,
            m.conversation_id == condition.room, m.is_nora == 0, visible_message_parent(),
            m.graph_id.is_not(None), m.asserted_at >= intention["asserted_at"],
            m.body == condition.text,
        )
        if now is not None:
            stmt = stmt.where(m.asserted_at <= now, m.ts <= int(now.timestamp() * 1000))
        if trigger:
            stimulus = GRAPH_STIMULUS.c
            stmt = stmt.where(~sa.exists().where(
                stimulus.unit == unit, stimulus.graph_id == intention["id"],
                stimulus.kind == "intention_due", stimulus.occurrence == m.graph_id,
            ))
        stmt = stmt.order_by(m.asserted_at, m.id).limit(1).with_for_update(read=True)
        row = (await self._conn.execute(stmt)).mappings().one_or_none()
        if row is None:
            clock = self._conn.sync_connection.get_execution_options().get("semantic_clock")
            expired = await self._conn.scalar(sa.select(expired_between(
                unit, intention["asserted_at"],
                clock() if clock is not None else sa.func.clock_timestamp(),
                sources=("messages",), identities=(condition.identity_id,),
            )))
            return Evaluation("unknown" if expired else "false")
        return Evaluation("true", _witness(row, row["asserted_at"]))

    async def _item_match(
        self, intention: Mapping[str, Any], condition: ItemMatch,
    ) -> Evaluation:
        # The first new matching item that is proved and the delivery room's audience read
        # opens: that read alone decides what the room may be shown.
        sources = await self._sources.items(intention, condition)
        if not await self._sources_healthy(intention["unit"], sources):
            return Evaluation("unknown")
        family = ITEM_FAMILIES[condition.family]
        now = self._semantic_now()
        unproved, page, last = False, True, None
        while page:
            keys = await item_keys(self._conn, intention, condition, now, _ITEM_PAGE, after=last)
            rows = await self._open(intention, keys, now) if keys else {}
            if rows is None:
                return Evaluation("unknown")
            for key in keys:
                row = rows.get(key.graph_id)
                if row is None or not all(required in rows for required in key.requires):
                    continue
                if not key.proved:
                    unproved = True  # An unproved event proves nothing either way.
                    continue
                return Evaluation("true", Witness(
                    key.graph_id, key.asserted_at, {}, family.table.name))
            # Items this room may not show stay unfired, so the next page looks past them.
            page = len(keys) == _ITEM_PAGE
            last = keys[-1] if keys else None
        expired = unproved or await self._expired_since(
            intention, sources=(family.table.name,),
            identities=(condition.about,) if family.by_subject else None,
        )
        return Evaluation("unknown" if expired else "false")

    async def _open(
        self, intention: Mapping[str, Any], keys: tuple[ItemKey, ...], now: datetime | None,
    ) -> dict[str, GraphRow] | None:
        # The rows the delivery room's audience read opens; None when that read cannot be made.
        room, unit = intention["origin_room"], intention["unit"]
        if self._queries is None or self._rooms is None or room is None:
            return None
        ids = tuple(dict.fromkeys(
            row for key in keys for row in (key.graph_id, *key.requires)
        ))
        time = GraphReadTime(now or datetime.now(UTC), event_ceiling=now)
        try:
            audience = await self._rooms.audience(unit, room)
            if audience is None:
                return None
            # Its own snapshot: the engine reads only at repeatable read, and sees no less than
            # this transaction does.
            async with self._queries.open_audience(
                audience, frozenset(), time, _ITEM_READ,
            ) as read:
                result = await read.open_rows(ids)
        except (AdmissionUnavailableError, RetrievalUnavailableError):
            return None
        if result.stop or (result.cause and not result.rows_withheld):
            return None
        return {
            row.graph_id: row for row in result.values
            if row.state in _OPEN_STATES and row.image is not None
            and not row.revoked and not row.deleted_source
        }

    async def _expired_since(
        self, intention: Mapping[str, Any], *, sources: tuple[str, ...],
        identities: tuple[str, ...] | None,
    ) -> bool:
        """Whether retention removed any of these sources' items since the intention opened."""
        sync = self._conn.sync_connection
        clock = sync.get_execution_options().get("semantic_clock") if sync is not None else None
        return bool(await self._conn.scalar(sa.select(expired_between(
            intention["unit"], intention["asserted_at"],
            clock() if clock is not None else sa.func.clock_timestamp(),
            sources=sources, identities=identities,
        ))))

    async def named_record(
        self, intention: Mapping[str, Any], witness_id: str, *, own: bool,
    ) -> Witness | None:
        unit, room, opened = intention["unit"], intention["origin_room"], _opened(intention)
        m = MESSAGES.c
        said = sa.select(MESSAGES).where(
            m.unit == unit, m.graph_id == witness_id, m.asserted_at > opened,
            visible_message_parent(), sa.not_(never_sent(m)),
            ~sa.exists().where(MESSAGE_DELETE.c.message_id == m.id),
        )
        later = NORA_ACT_OUTCOME.alias("later_outcome").c
        sent = sa.select(NORA_ACT_OUTCOME, _ACT.destination, _ACT.act_kind).join(
            NORA_ACT, sa.and_(_ACT.id == _OUTCOME.act_id, _ACT.unit == _OUTCOME.unit),
        ).where(
            _OUTCOME.unit == unit, _OUTCOME.graph_id == witness_id, ~sa.exists().where(
                later.unit == unit, later.act_id == _ACT.id, later.id > _OUTCOME.id),
            _OUTCOME.verdict == "done", _OUTCOME.state == "live", _ACT.state == "live",
            _ACT.act_kind == "delivery", _ACT.asserted_at > opened,
            graph_visible(NORA_ACT), graph_visible(NORA_ACT_OUTCOME),
        )
        if own:
            said = said.where(m.is_nora == 1)
            if room is not None:
                said = said.where(m.origin_room == room)
                sent = sent.where(_ACT.destination == room)
        message = (await self._conn.execute(
            said.with_for_update(read=True))).mappings().one_or_none()
        if message is not None:
            return _witness(message, message["asserted_at"])
        outcome = (await self._conn.execute(sent)).mappings().one_or_none()
        if outcome is None:
            return None
        return _witness(outcome, outcome["asserted_at"], source=NORA_ACT_OUTCOME.name)

    async def named_answer(
        self, intention: Mapping[str, Any], condition: IdentityEvent, witness_id: str,
    ) -> Witness | None:
        unit = intention["unit"]
        opened = _opened(intention)
        m, d, r = MESSAGES.c, MESSAGE_DELETE.c, MESSAGE_REACTION.c
        parent = (
            m.unit == unit, m.platform == condition.platform, m.conversation_id == condition.room,
            visible_message_parent(), ~sa.exists().where(d.message_id == m.id),
        )
        message = (await self._conn.execute(sa.select(MESSAGES).where(
            *parent, m.graph_id == witness_id, m.person_id == condition.identity_id,
            m.is_nora == 0, m.asserted_at > opened,
        ).with_for_update(read=True))).mappings().one_or_none()
        if message is not None:
            return _witness(message, message["asserted_at"])
        newer = MESSAGE_REACTION.alias("later_reaction").c
        clear = PLATFORM_OBSERVATION.c
        reaction = (await self._conn.execute(sa.select(
            MESSAGE_REACTION, m.platform, m.conversation_type, m.conversation_id,
            m.origin_room.label("parent_origin"), m.lineage.label("parent_lineage"),
            m.exposure.label("parent_exposure"),
        ).join(
            MESSAGES, m.id == r.message_id,
        ).where(
            *parent, r.unit == unit, r.graph_id == witness_id, r.person_id == condition.identity_id,
            r.state == "live", r.removed == 0, r.asserted_at > opened,
            graph_visible(MESSAGE_REACTION),
            ~sa.exists().where(
                newer.message_id == r.message_id,
                sa.or_(newer.sender_id == r.sender_id, newer.person_id == r.person_id),
                newer.emoji == r.emoji, newer.id > r.id, newer.removed != 0,
            ),
            ~sa.exists().where(
                clear.unit == unit, clear.target_message_id == r.message_id,
                clear.source_kind == "reaction", clear.operation == "clear",
                clear.recorded_at >= sa.cast(r.created_at, sa.DateTime(timezone=True)),
                _covers(clear.payload["covered_emojis"], r.emoji),
                _covers(clear.payload["covered_actors"], r.sender_id),
            ),
        ).with_for_update(read=True))).mappings().one_or_none()
        if reaction is None:
            return None
        scope = inherited_scope((
            InputScope(reaction["exposure"], Lineage.from_json(reaction["lineage"])),
            InputScope(reaction["parent_exposure"], Lineage.from_json(reaction["parent_lineage"])),
        ), build_lineage=Lineage(), minimum="external")
        return _witness({
            **reaction, "origin_room": reaction["parent_origin"], "exposure": scope.exposure,
            "lineage": scope.lineage.to_json(),
        }, reaction["asserted_at"], source=MESSAGE_REACTION.name)

    async def _predicate(self, intention: Mapping[str, Any], condition: Predicate) -> Evaluation:
        unit = intention["unit"]
        aggregate = await self._sources.aggregate(unit, condition.graph_id)
        if aggregate is None:
            return Evaluation("unknown")
        table, row = aggregate
        # A pick is recorded here as it is made: no source could have missed one.
        if row.get("source_kind") != "offer" and not await self._sources_healthy(
            unit, await self._sources.aggregate_sources(table, row),
        ):
            return Evaluation("unknown")
        if await self._has_expired_inputs(table, row):
            return Evaluation("unknown")
        # The edge pins the history version by graph id and recorded time.
        stamp = await self._revision_time(table, row)
        now = self._semantic_now()
        if stamp is None or (now is not None and stamp > now):
            return Evaluation("unknown")
        return Evaluation(condition.measure(dict(row)), _witness(row, stamp, source=table.name))

    async def _has_expired_inputs(self, table: sa.Table, row: RowData) -> bool:
        at = row["occurred_at"] or row["asserted_at"]
        start = row["valid_from"] or at
        end = row["valid_to"] or at
        if table.name == "platform_object_state":
            sources: tuple[str, ...] = ("platform_observation",)
        elif table.name.startswith("presence_"):
            sources = ("presence_fixes",)
        else:
            item_sources = {
                "message": ("messages", "message_edit", "message_reaction"),
                "presence": ("presence_fixes",),
                "social": ("social_item",),
            }
            lineage = Lineage.from_json(row["build_lineage"])
            sources = tuple({source for entry in lineage.section(ROW)
                             for source in item_sources.get(entry.kind, ())})
        return bool(await self._conn.scalar(sa.select(expired_between(
            row["unit"], min(start, end), max(start, end),
            sources=sources, identities=row["identities"] or None,
        ))))

    async def _revision_time(self, table: sa.Table, row: RowData) -> datetime | None:
        key = {column: row[column] for column in HISTORY_TABLES[table.name]}
        h = ROW_HISTORY.c
        return await self._conn.scalar(sa.select(h.recorded_at).where(
            h.table_name == table.name, h.row_key == key, h.op != "delete",
            h.superseded_at.is_(None),
        ).order_by(h.id.desc()).limit(1))

    async def end(
        self, intention: Mapping[str, Any], ending: Ending, witness: Witness,
    ) -> bool:
        # Every achieved ending passes here: a recurring series with an owed occurrence stays open.
        if ending == "achieved" and await self._series_pending(intention):
            return False
        await self._graph.end_intention_in(
            self._conn, intention, ending,
            witness_id=witness.graph_id, witness_at=witness.recorded_at,
            witness_scope=witness.scope, witness_source=witness.source, pass_id=self._pass_id,
        )
        return True

    async def publish_due(self, intention: Mapping[str, Any], witness: Witness) -> None:
        await SqlGraphStimuli.append_in(self._conn, GraphStimulus(
            intention["unit"], "intention_due", intention["id"], witness.recorded_at,
            "condition_matcher", intention["origin_room"], intention["owed_to"],
            occurrence=witness.graph_id,
        ))


def _opened(intention: Mapping[str, Any]) -> sa.ScalarSelect[datetime]:
    """When the first version of the intention was opened."""
    i, unit = INTENTION.c, intention["unit"]
    lineage = intention_lineages(unit, sa.select(
        i.id.label("head"), i.replaces, i.asserted_at,
    ).where(i.unit == unit, i.id == intention["id"]))
    return sa.select(lineage.c.asserted_at).where(lineage.c.replaces.is_(None)).scalar_subquery()


def _covers(scope: Any, value: Any) -> sa.ColumnElement[bool]:
    return sa.or_(sa.func.jsonb_array_length(scope) == 0,
                  scope.contains(sa.func.jsonb_build_array(value)))


def _witness(row: RowData, recorded_at: datetime, *, source: str = MESSAGES.name) -> Witness:
    return Witness(row["graph_id"], recorded_at, dict(row), source)
