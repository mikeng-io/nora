"""One Nora process on real Postgres for portal turns: the real runner, pipeline and deliverer with
a scripted model, over a record store that writes the graph and every reply's act. A test owes a
turn as the portal's intake does (the person's line and its `turn` row in one write) and lets a
process run it. Generated placeholders throughout."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.delivery_acts import DeliveryActs
from nora.agent.mcp import McpToolGroup
from nora.agent.registry import ToolRegistry
from nora.agent.tool_deps import (
    ConversationDeps,
    LocationDeps,
    MediaDeps,
    MemoryDeps,
    RuntimeDeps,
    ToolCollaborators,
)
from nora.app.bridge_obligations import enqueue_portal_turn, turn_payload
from nora.app.bridge_queue import WorkRunner
from nora.app.portal_turns import PortalTurns
from nora.config import Config
from nora.doctrine.loader import DoctrineStore
from nora.domain.lineage import PORTAL, room_key
from nora.domain.media_join import MediaJoin
from nora.domain.models import DeliveryStatus, NormalizedMessage, PersonRef
from nora.domain.ports import EngageDecision
from nora.domain.tag_trace import TOOL_DELIVERY_OUTCOME, TagTrace
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.cognitive_graph_schema import NORA_ACT, NORA_ACT_OUTCOME
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.media_objects import SqlMediaObjectStore
from nora.infra.sql.owed_readings import SqlOwedReadings
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.room_holds import SqlRoomHolds
from nora.infra.sql.schema import BRIDGE_WORK, MESSAGES, ROOM_HOLD
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.ingest.comprehension import MediaComprehension
from nora.ingest.pipeline import IngestPipeline
from nora.ingest.policy import TriggerTextPolicy
from nora.media.wire import portal_custody
from nora.memory.adapters.act_store import SqlActStore
from nora.memory.app.acts import ActEnvelope
from nora.obs.metrics import Metrics
from nora.people import RoomManagement
from nora.persons import Persons
from nora.platform.portal import PortalSurface
from nora.policy import Conversation, Policy
from nora.testing import FakeAgentRunner, FakeMediaInterpreter, FakeTranscriber
from tests.builders import HONG_KONG, load_example_config, override_config
from tests.fakes import SinkSender
from tests.offline_pipeline import build_offline_pipeline

REPO_ROOT = Path(__file__).resolve().parents[2]
UNIT = "fixture-unit"
PERSON, FORMER, OTHER = "fixture-person", "fixture-person-before", "fixture-other"
GROUP = "fixture-group"
#: The primary unit's `direct_tools`: one tool server, and the one tool it offers.
DIRECT_TOOLS, DIRECT_TOOL = "fixture-direct", "fixture_direct_lookup"


class Echo(FakeAgentRunner):
    """Answers `reply-to-<body>`, or says each of `texts` (a text, or a call's arguments), through
    the real `message_send`. Records what each call was shown and waits on `hold`. Unguarded, it
    skips the reply guard's own check so the deliverer's guards are what refuse."""

    def __init__(self, *, hold: asyncio.Event | None = None,
                 texts: tuple[str | dict[str, Any], ...] = (),
                 guarded: bool = True) -> None:
        super().__init__([])
        self.shown: list[dict[str, Any]] = []
        self.hold, self.texts, self.guarded = hold, texts, guarded
        self.entered = asyncio.Event()  # set once a call has begun

    async def invoke(self, *, tools, guard, ctx, **kwargs):
        self.invocations += 1
        self.shown.append({"tools": {t.tool_name for t in tools}, "prompt": "".join(
            part["text"] for m in kwargs["pre_fill"] for part in m["content"]
        ) + kwargs["tag_message"]})
        self.entered.set()
        if self.hold is not None:
            await self.hold.wait()
        send = {t.tool_name: t for t in tools}["message_send"]
        for said in self.texts or (f"reply-to-{ctx.message.body}",):
            arguments = said if isinstance(said, dict) else {"text": said}
            if self.guarded and guard.evaluate("message_send", arguments) is not None:
                continue
            result = send(**arguments)
            if hasattr(result, "__await__"):
                await result
            guard.record("message_send")
        return "end_turn", "", TagTrace(
            tag_id=ctx.tag_id, conversation_id=ctx.message.conversation_id,
            messages=(), transcript=(), outcome=TOOL_DELIVERY_OUTCOME, created_at=0)


class _McpTool:
    def __init__(self, tool_name: str) -> None:
        self.tool_name = tool_name


def policy(*, direct: frozenset[str] = frozenset({PERSON, OTHER})) -> Policy:
    """A group room of both people in the primary unit, whose `direct` is given to `direct`."""
    group = Conversation("signal", frozenset({GROUP}), frozenset({PERSON, OTHER}),
                         primary_id=GROUP, unit=UNIT)
    return Policy((group,), dm_persons=direct, _primary=UNIT,
                  _by_id={("signal", GROUP): group}, _direct_tools=frozenset({DIRECT_TOOLS}))


@dataclass
class World:
    engine: Any
    cfg: Config
    persons: Persons
    policy: Policy
    doctrine: DoctrineStore
    bridge: SqlBridgeStore
    #: Every process's metrics, and every operation id owed, for the privacy checks.
    metrics: list[Metrics] = field(default_factory=list)
    operations: list[str] = field(default_factory=list)

    def access(self) -> IdentityAccess:
        return IdentityAccess.for_files(self.persons, self.policy)

    def record_store(self, acts: Any = None) -> SqlRecordStore:
        """The record store as composition builds it: graph planes, owners and reply acts. `acts`
        makes the act store from the engine and registration."""
        registration = SqlItemRegistration(
            RegistrationScope(self.policy, self.persons),
            RuntimeRevisions({}, self.policy, self.persons))
        envelope = ActEnvelope((acts or SqlActStore)(self.engine, registration))
        return SqlRecordStore(
            self.engine, registration=registration, direct_owner=self.access().direct_owner,
            delivery_acts=DeliveryActs(envelope, registration.scope, registration.revisions))


async def build_world(clean_pg_url: str, tmp_path: Path) -> World:
    cfg = override_config(load_example_config(tmp_path), {
        "store.data_dir": tmp_path, "doctrine.dir": REPO_ROOT / "nora" / "doctrine",
        # Messages arrive back to back: the debounce a bridged room keeps must not matter here.
        "engagement.trigger.min_interval_seconds": 30,
    })
    people = {pid: PersonRef(pid, f"Fixture {pid}") for pid in (PERSON, OTHER)}
    persons = Persons(people, {}, _subject_aliases={FORMER: PERSON})
    engine = create_sql_engine(clean_pg_url)
    doctrine = DoctrineStore(
        cfg.doctrine.dir, strict=cfg.doctrine.strict, reload=cfg.doctrine.reload,
        canary=cfg.doctrine.canary, display_name=cfg.doctrine.display_name,
        trigger=cfg.engagement.trigger.text, metrics=Metrics())
    return World(engine, cfg, persons, policy(), doctrine, SqlBridgeStore(engine))


@dataclass
class Custody:
    """What reads the files of a portal line: the bytes, and scripted ears and eyes."""

    blobs: Any
    transcriber: FakeTranscriber = field(default_factory=FakeTranscriber)
    eyes: FakeMediaInterpreter = field(default_factory=FakeMediaInterpreter)


@dataclass
class Process:
    runner: WorkRunner
    model: Echo
    sink: SinkSender
    metrics: Metrics
    store: SqlRecordStore
    background: Any

    async def run_next(self) -> Any:
        """Claim the next portal turn this process may run, and run it. None when none is due."""
        await self.runner._store.expire_leases()
        work = await self.runner._claim_next(frozenset({"turn"}))
        if work is not None:
            await self.runner._execute(work)
        return work

    async def close(self) -> None:
        await self.background.cancel_all()


def process(world: World, model: Echo, *, acts: Any = None, bridge: SqlBridgeStore | None = None,
             access: Any = None, lines: SqlTranscriptHistory | None = None, graph: Any = None,
             graph_tools: Any = None, asked_about: Any = None, custody: Custody | None = None,
             cards: Any = None, platform: Any = None, has_model: bool = True,
             looks: Any = None) -> Process:
    """One Nora process over the world's database. `graph` and `graph_tools` are what its pass and
    its registry use of the graph, and `cards` what grounds a card. The group is on `platform`, or
    on a sink. `looks`: what opens a look at the group when it goes quiet."""
    metrics = Metrics()
    world.metrics.append(metrics)
    store = world.record_store(acts)
    sink = SinkSender()
    access = access or world.access()
    bridge = bridge or world.bridge
    extra = dict(graph_tools or {})
    known = {
        "graph_retrieval", "engagement_graph_retrieval", "intention_admission",
        "relay", "observations", "media_join", "map_reads", "lineage",
    }
    if unknown := set(extra) - known:
        raise TypeError(f"unsupported graph_tools keys: {sorted(unknown)}")
    registry = ToolRegistry(
        zone=HONG_KONG,
        collaborators=ToolCollaborators(
            media=MediaDeps(media_join=extra.get("media_join")),
            location=LocationDeps(map_reads=extra.get("map_reads")),
            memory=MemoryDeps(
                graph_retrieval=extra.get("graph_retrieval"),
                engagement_graph_retrieval=extra.get("engagement_graph_retrieval"),
                intention_admission=extra.get("intention_admission"),
                lineage=extra.get("lineage"),
            ),
            conversation=ConversationDeps(
                cards=cards,
                relay=extra.get("relay"),
                observations=extra.get("observations"),
            ),
            runtime=RuntimeDeps(display_name=world.cfg.doctrine.display_name),
        ),
        budget_overrides=world.cfg.llm.budgets,
        mcp_tools={DIRECT_TOOLS: McpToolGroup(budget=1, tools=(_McpTool(DIRECT_TOOL),))},
    )
    media = SqlMediaObjectStore(world.engine) if custody else None
    _, engagement, background = build_offline_pipeline(
        world.cfg, adapter=platform or sink, record_store=store, access=access,
        doctrine_store=world.doctrine, runner=model, metrics=metrics,
        room_policy=world.policy, tool_registry=registry,
        portal_lines=lines or SqlTranscriptHistory(world.engine), graph=graph,
        asked_about=asked_about, holds=SqlRoomHolds(world.engine),
        room_commands=RoomManagement(None),
        media_join=MediaJoin(
            store=media, screen=lambda _: None, metrics=metrics) if media else None)
    ingest = IngestPipeline(
        record_store=store, policy=TriggerTextPolicy(world.cfg.engagement.trigger.text),
        allowlist=world.policy, access=access, metrics=metrics, spawn=background.spawn,
        blobs=custody and custody.blobs, media_store=media,
        transcriber=custody and custody.transcriber,
        comprehension=MediaComprehension(
            blobs=custody.blobs, store=media, interpreter=custody.eyes, metrics=metrics,
            spawn=background.spawn, owed=SqlOwedReadings(world.engine))
        if custody and media else None)
    runner = WorkRunner(
        store=bridge, ingest=ingest, engagement=engagement,
        slots=engagement._slots,
        adapters={sink.platform: platform or sink, PORTAL: PortalSurface(
            hold_files=portal_custody(world.engine, blobs=custody and custody.blobs),
            record_step=bridge.record_step)},
        metrics=metrics,
        allowlist=world.policy, access=access,
        live_platforms=lambda: frozenset({PORTAL, *((sink.platform,) if looks else ())}),
        looks=looks,
        portal=PortalTurns(access=access, policy=world.policy, acts=store.delivery_acts,
                           lines=SqlTranscriptHistory(world.engine), has_model=has_model))
    return Process(runner, model, sink, metrics, store, background)


async def owe(world: World, text: str, *, person: str = PERSON, at_ms: int) -> int:
    """The person's line and the turn it is owed, in one write, as the portal's intake records
    them; the id of the turn row."""
    operation = str(uuid.uuid4())
    world.operations.append(operation)
    return await owe_on(world.record_store(), world.bridge, text, person=person, at_ms=at_ms,
                        operation=operation, unit=UNIT)


async def owe_on(record: SqlRecordStore, bridge: SqlBridgeStore, text: str, *, person: str,
                 at_ms: int, operation: str, unit: str) -> int:
    """`owe` on a given record store and bridge store, a composed app's included."""
    line = NormalizedMessage(
        PORTAL, person, "dm", person, None, at_ms, text, {}, message_id=operation,
        admitted_unit=unit)

    async def turn(conn: Any, row_id: int) -> None:
        await enqueue_portal_turn(conn, line, row_id, store=bridge)

    await record.append(
        message=line, person_id=person, delivery_status=DeliveryStatus.SENT, tx_hook=turn)
    async with bridge._engine.connect() as conn:
        return (await conn.execute(sa.select(sa.func.max(BRIDGE_WORK.c.id)))).scalar_one()


async def owe_on_signal(world: World, text: str, *, at_ms: int) -> int:
    """A tag in the group and its turn, as the bridge's ingest leaves them; the turn row's id."""
    message = NormalizedMessage("signal", GROUP, "group", PERSON, None, at_ms, text, {},
                                message_id=uuid.uuid4().hex, admitted_unit=UNIT)

    async def turn(conn: Any, row_id: int) -> None:
        await world.bridge.enqueue_work(
            conn, event_id=None, kind="turn", ordinal=1, platform="signal", account_key="generated",
            conversation_id=GROUP, payload=turn_payload(
                tag_id=uuid.uuid4().hex[:12], message=message, row_id=row_id, occasion="tag",
                decision=EngageDecision(engage=True, reason="tag")))

    await world.record_store().append(message=message, person_id=PERSON, tx_hook=turn)
    async with world.engine.connect() as conn:
        return (await conn.execute(sa.select(sa.func.max(BRIDGE_WORK.c.id)))).scalar_one()


def leaks(world: World, logs: str, spans: Any) -> list[str]:
    """What logs, span names and attributes, and metric labels say of a person, a room, an id or
    a text: their ids, the bodies and replies (every one says `Fixture`), her lines' handles and
    the operation ids."""
    secrets = (PERSON, FORMER, OTHER, "Fixture", "reply-to-", "turn:", *world.operations)
    said = [logs]
    for span in spans:
        said += [span.name, *map(str, (span.attributes or {}).values())]
        said += [str(value) for event in span.events for value in (event.attributes or {}).values()]
    said += [str(labels) for metrics in world.metrics for _, labels in metrics.snapshot()]
    return sorted({secret for secret in secrets for text in said if secret in text})


async def died(world: World, dead: Process, work_id: int, *, person: str = PERSON) -> None:
    """`dead` stopped where it stood: its hold on the room and its lease have both run out."""
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(ROOM_HOLD).where(
            ROOM_HOLD.c.room == room_key(PORTAL, person),
        ).values(held_until=sa.func.now() - sa.text("interval '1 second'")))
    await due(world, work_id, lease=True)


async def due(world: World, work_id: int, *, lease: bool = False) -> None:
    """Time is a value: the row's wait, or its lease, is over now."""
    column = BRIDGE_WORK.c.leased_until if lease else BRIDGE_WORK.c.due_at
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(BRIDGE_WORK).where(BRIDGE_WORK.c.id == work_id).values({
            column: sa.func.now() - sa.text("interval '1 second'")}))


async def portal_lines(world: World, person: str = PERSON) -> list[dict[str, Any]]:
    async with world.engine.connect() as conn:
        rows = await conn.execute(sa.select(MESSAGES).where(
            MESSAGES.c.platform == PORTAL, MESSAGES.c.conversation_id == person,
        ).order_by(MESSAGES.c.id))
        return [dict(row) for row in rows.mappings()]


async def turn_row(world: World, work_id: int) -> dict[str, Any]:
    async with world.engine.connect() as conn:
        return dict((await conn.execute(sa.select(BRIDGE_WORK).where(
            BRIDGE_WORK.c.id == work_id))).mappings().one())


async def reply_acts(world: World, tag_id: str) -> list[str | None]:
    """The latest outcome of each reply act the turn `tag_id` declared."""
    act, outcome = NORA_ACT.c, NORA_ACT_OUTCOME.c
    latest = (sa.select(outcome.verdict).where(outcome.act_id == act.id)
              .order_by(outcome.id.desc()).limit(1).scalar_subquery())
    async with world.engine.connect() as conn:
        rows = await conn.execute(sa.select(latest).where(
            act.executor == "platform.reply", act.trigger_id == tag_id).order_by(act.id))
        return list(rows.scalars())
