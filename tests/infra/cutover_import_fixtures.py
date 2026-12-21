"""Generated two-database fixtures for testing cutover graph import."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.graph_registration import aggregate_graph_id
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    CLAIM_SUPPORT,
    DISPUTE,
    EDGE,
    ENTITY,
    EXPIRED_COVERAGE,
    FORGET_REQUEST,
    GRAPH_DEED,
    GRAPH_EXCHANGE,
    GRAPH_REPLAY_RECEIPT,
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    INTENTION,
    INTENTION_VERDICT,
    LESSON_TALLY,
    MEDIA_ITEM,
    NORA_ACT,
    NORA_ACT_OUTCOME,
    NORA_PASS_OUTPUT,
    PENDING_PASS_STIMULUS,
    PRESENCE_EVENT,
    REGISTRY,
    WATCH_RESULT,
)
from nora.infra.sql.cognitive_graph_store import pointer_id
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import item_graph_id
from nora.infra.sql.presence_event_schema import PRESENCE_MEMBER_STATE
from nora.infra.sql.room_roster import ROOM_ROSTER
from nora.infra.sql.schema import (
    COMPUTER_EVENTS,
    MESSAGES,
    METADATA,
    SOCIAL_ITEM,
    SOCIAL_ITEM_COUNT,
    SOCIAL_ITEM_STATE,
    SOCIAL_POLL,
    TOOL_CALL_LOG,
)
from nora.memory.domain.cutover_rules import item_about_edge_id
from tests.conftest import _pg_database

UNIT_A = "generated-unit-alpha"
UNIT_B = "generated-unit-beta"
PERSON_A = "generated-person-alpha"
PERSON_SHARED = "generated-person-shared"
ROOM_A = "generated-room-alpha"
T0 = datetime(2026, 6, 1, 10, 0, tzinfo=UTC)
T1 = T0 + timedelta(minutes=5)
T2 = T0 + timedelta(minutes=10)
T_IMPORT = T0 + timedelta(hours=1)


@dataclass(frozen=True, slots=True)
class CutoverIds:
    msg_shared: str
    msg_expired: str
    msg_prod_only: str
    social_item_src: str
    social_item_tgt: str
    social_count_src: str
    social_count_tgt: str
    social_state_src: str
    social_state_tgt: str
    social_poll_src: str
    social_poll_tgt: str
    social_about_src: str
    social_about_tgt: str
    shared_pointer: str
    source_only_pointer: str
    shared_about_edge: str
    topic_id: str
    claim_base: str
    claim_rev: str
    claim_tombstoned: str
    intention_open: str
    intention_ended: str
    act_id: str
    act_graph_id: str
    pass_output_id: str
    pass_output_graph_id: str
    tool_named_gid: str
    tool_unnamed_gid: str
    comp_named_gid: str
    comp_unnamed_gid: str
    media_gid: str
    media_missing_gid: str
    exchange_gid: str
    watch_edge_id: str


def _plane(
    unit: str, kind: str, basis: str, state: str, writer: str, at: datetime, **extra: Any,
) -> dict[str, Any]:
    return {
        "unit": unit, "kind": kind, "basis": basis, "state": state,
        "exposure": "internal", "writer": writer, "identities": [],
        "lineage": {}, "occurred_at": at, "asserted_at": at, **extra,
    }


async def _reg(
    conn: AsyncConnection, gid: str, unit: str, kind: str, table: str, at: datetime,
    *, state: str = "live", content_hash: str | None = None,
) -> None:
    await conn.execute(sa.insert(REGISTRY).values(
        id=gid, unit=unit, kind=kind, table_name=table, state=state,
        registered_at=at, content_hash=content_hash,
        tombstoned_at=at if state == "tombstoned" else None,
        occurred_at=at if state == "tombstoned" else None,
    ))


async def _insert_message(
    conn: AsyncConnection, msg_id: int, unit: str, body: str, ts_ms: int, at: datetime,
) -> str:
    gid = item_graph_id("messages", (msg_id,), unit)
    await _reg(conn, gid, unit, "item", "messages", at)
    await conn.execute(sa.insert(MESSAGES).values(
        id=msg_id, platform="signal", conversation_id=ROOM_A, conversation_type="group",
        sender_id=PERSON_A, sender_name="Generated Alpha", ts=ts_ms, body=body,
        raw_json="{}", created_at=at.isoformat(), person_id=PERSON_A,
        graph_id=gid, **_plane(unit, "item", "observed", "live", "SqlRecordStore", at,
                               exposure="external", origin_room=ROOM_A, identities=[PERSON_A]),
    ))
    return gid


async def _insert_social_set(
    conn: AsyncConnection, unit: str, uuids: tuple[UUID, UUID, UUID, UUID], at: datetime,
) -> tuple[str, str, str, str]:
    item_uid, count_uid, state_uid, poll_uid = uuids
    item_gid = item_graph_id("social_item", (str(item_uid),), unit)
    count_gid = item_graph_id("social_item_count", (str(count_uid),), unit)
    state_gid = item_graph_id("social_item_state", (str(state_uid),), unit)
    poll_gid = item_graph_id("social_poll", (str(poll_uid),), unit)

    await _reg(conn, item_gid, unit, "item", "social_item", at)
    await conn.execute(sa.insert(SOCIAL_ITEM).values(
        id=item_uid, network="instagram", item_id="post-generated-1", person=PERSON_SHARED,
        account="generated_shared", source_kind="post", taken_at=at, caption="Generated caption",
        seen_at=at, origin="poll", collab=False, recorded_at=at, graph_id=item_gid,
        **_plane(unit, "item", "observed", "live", "SqlSocialStreamStore", at,
                 exposure="external", identities=[PERSON_SHARED]),
    ))
    await _reg(conn, count_gid, unit, "item", "social_item_count", at)
    await conn.execute(sa.insert(SOCIAL_ITEM_COUNT).values(
        id=count_uid, network="instagram", item_id="post-generated-1", likes=7, comments=2,
        reposts=0, likes_hidden=False, recorded_at=T0, graph_id=count_gid,
        **_plane(unit, "item", "observed", "live", "SqlSocialStreamStore", at,
                 exposure="external", identities=[PERSON_SHARED]),
    ))
    await _reg(conn, state_gid, unit, "item", "social_item_state", at)
    await conn.execute(sa.insert(SOCIAL_ITEM_STATE).values(
        id=state_uid, network="instagram", item_id="post-generated-1", source_state="place",
        place="generated-cafe", recorded_at=T0, graph_id=state_gid,
        **_plane(unit, "item", "observed", "live", "SqlSocialStreamStore", at,
                 exposure="external", identities=[PERSON_SHARED]),
    ))
    await _reg(conn, poll_gid, unit, "item", "social_poll", at)
    await conn.execute(sa.insert(SOCIAL_POLL).values(
        id=poll_uid, network="instagram", person=PERSON_SHARED, stage="items", outcome="read_ok",
        advanced_marker=True, advanced_counts=True, recorded_at=T0, graph_id=poll_gid,
        **_plane(unit, "item", "observed", "live", "SqlSocialStreamStore", at,
                 exposure="external", identities=[PERSON_SHARED]),
    ))
    return item_gid, count_gid, state_gid, poll_gid


async def _insert_pointer(
    conn: AsyncConnection, unit: str, kind: str, ref: str, at: datetime,
) -> str:
    pid = pointer_id(unit, kind, ref)
    await _reg(conn, pid, unit, "entity", "entity", at)
    await conn.execute(sa.insert(ENTITY).values(
        id=pid, name=ref, pointer_kind=kind, pointer_ref=ref,
        **_plane(unit, "entity", "computed", "admitted", "SqlCognitiveGraph", at,
                 identities=[ref] if kind == "identity" else []),
    ))
    return pid


async def _insert_about(
    conn: AsyncConnection, unit: str, src_id: str, dst_id: str, at: datetime,
) -> str:
    eid = item_about_edge_id(src_id, dst_id)
    await _reg(conn, eid, unit, "edge", "edge", at)
    await conn.execute(sa.insert(EDGE).values(
        id=eid, type="about", src_id=src_id, dst_id=dst_id,
        **_plane(unit, "edge", "computed", "live", "SqlCognitiveGraph", at),
    ))
    return eid


async def _seed_target(
    conn: AsyncConnection, uuids: tuple[UUID, UUID, UUID, UUID],
) -> tuple[str, str, tuple[str, str, str, str], str, str, str]:
    msg_shared = await _insert_message(conn, 101, UNIT_A, "Shared production message", 1000, T0)
    msg_prod_only = await _insert_message(conn, 103, UNIT_A, "Post-snapshot message", 3000, T2)
    social_tgt = await _insert_social_set(conn, UNIT_B, uuids, T1)
    shared_ptr = await _insert_pointer(conn, UNIT_A, "identity", PERSON_A, T2)
    ptr_b = await _insert_pointer(conn, UNIT_B, "identity", PERSON_SHARED, T2)
    shared_about = await _insert_about(conn, UNIT_A, msg_shared, shared_ptr, T2)
    social_about_tgt = await _insert_about(conn, UNIT_B, social_tgt[0], ptr_b, T2)

    media_gid = item_graph_id("media_item", (101, "b" * 64), UNIT_A)
    await _reg(conn, media_gid, UNIT_A, "item", "media_item", T2)
    await conn.execute(sa.insert(MEDIA_ITEM).values(
        message_id=101, sha256="b" * 64, media_type="image/png", size=64,
        filename="gen.png", role="attachment", graph_id=media_gid,
        **_plane(UNIT_A, "item", "observed", "live", "SqlRecordStore", T2, exposure="external"),
    ))
    carries_id = "item-edge:" + "c" * 64
    await _reg(conn, carries_id, UNIT_A, "edge", "edge", T2)
    await conn.execute(sa.insert(EDGE).values(
        id=carries_id, type="carries", src_id=msg_shared, dst_id=media_gid,
        **_plane(UNIT_A, "edge", "observed", "live", "SqlRecordStore", T2, exposure="external"),
    ))
    exchange_gid = aggregate_graph_id(
        "graph_exchange", (UNIT_A, "signal", ROOM_A, msg_shared), None,
    )
    await _reg(conn, exchange_gid, UNIT_A, "aggregate", "graph_exchange", T2)
    await conn.execute(sa.insert(GRAPH_EXCHANGE).values(
        platform="signal", conversation_id=ROOM_A, first_ts=1000, first_id=101,
        last_ts=1000, last_id=101, text="Generated Alpha: Shared production message",
        members=[msg_shared], graph_id=exchange_gid,
        **_plane(UNIT_A, "aggregate", "computed", "live", "SqlExchanges", T2, exposure="external"),
    ))
    exch_edge = aggregate_graph_id("exchange_edge", (exchange_gid, "cites", msg_shared), None)
    await _reg(conn, exch_edge, UNIT_A, "edge", "edge", T2)
    await conn.execute(sa.insert(EDGE).values(
        id=exch_edge, type="cites", src_id=exchange_gid, dst_id=msg_shared,
        **_plane(UNIT_A, "edge", "computed", "live", "SqlExchanges", T2, exposure="external"),
    ))

    await conn.execute(sa.insert(TOOL_CALL_LOG).values(
        id=UUID("30000000-0000-0000-0000-000000000001"),
        conversation_id=ROOM_A, conversation_type="group", tag_id="prod-tag-1",
        tool_name="generated_tool", tool_input={"q": "prod"}, tool_result={"ok": True},
        created_at=T0,
    ))
    await conn.execute(sa.insert(COMPUTER_EVENTS).values(
        id=UUID("30000000-0000-0000-0000-000000000002"),
        operation_id=UUID("31000000-0000-0000-0000-000000000001"),
        phase="finished", created_at=T0, started_at=T0, finished_at=T0, actor="tag",
        platform="signal", conversation_id=ROOM_A, conversation_type="group",
        tag_id="prod-tag-1", scope="generated-scope", tool="shell", path="direct",
        trace_id="trace-1", span_id="span-1", status="ok",
        request={}, result={}, output_ref={},
    ))
    return msg_shared, msg_prod_only, social_tgt, shared_ptr, shared_about, social_about_tgt


async def _seed_source_entities_claims_intentions(
    conn: AsyncConnection, msg_shared: str, social_src: tuple[str, str, str, str],
) -> dict[str, str]:
    topic_id = "entity:" + "a" * 32
    await _reg(conn, topic_id, UNIT_A, "entity", "entity", T0)
    await conn.execute(sa.insert(ENTITY).values(
        id=topic_id, name="Generated Topic", aliases=["Topic One"],
        **_plane(UNIT_A, "entity", "inferred", "admitted", "Admission", T0,
                 reasoning="told", confidence="high"),
    ))
    claim_base, claim_rev = "claim:" + "1" * 32, "claim:" + "2" * 32
    claim_tomb, claim_social = "claim:" + "3" * 32, "claim:" + "4" * 32
    await _reg(conn, claim_base, UNIT_A, "claim", "claim", T0)
    await conn.execute(sa.insert(CLAIM).values(
        id=claim_base, part="fact", content={"text": "Alpha likes tea", "ref": msg_shared},
        **_plane(UNIT_A, "claim", "inferred", "live", "Admission", T0,
                 reasoning="told", confidence="high", **{"pass": "pass-1"}),
    ))
    await conn.execute(sa.update(CLAIM).where(
        CLAIM.c.id == claim_base, CLAIM.c.unit == UNIT_A,
    ).values(state="superseded"))
    await _reg(conn, claim_rev, UNIT_A, "claim", "claim", T1)
    await conn.execute(sa.insert(CLAIM).values(
        id=claim_rev, part="fact", replaces=claim_base,
        content={"text": "Alpha prefers green tea", "ref": msg_shared},
        **_plane(UNIT_A, "claim", "inferred", "live", "Admission", T1,
                 reasoning="told", confidence="high", **{"pass": "pass-2"}),
    ))
    await _reg(conn, claim_tomb, UNIT_B, "claim", "claim", T0,
               state="tombstoned", content_hash="deadbeef" * 8)
    await conn.execute(sa.insert(CLAIM).values(
        id=claim_tomb, part="fact", content=None,
        **_plane(UNIT_B, "claim", "inferred", "tombstoned", "Admission", T0,
                 reasoning="told", confidence="medium"),
    ))
    await _reg(conn, claim_social, UNIT_B, "claim", "claim", T1)
    await conn.execute(sa.insert(CLAIM).values(
        id=claim_social, part="fact",
        content=f"Shared posted {social_src[0]} and claim:not-a-real-ref",
        **_plane(UNIT_B, "claim", "inferred", "live", "Admission", T1,
                 reasoning="told", confidence="high"),
    ))
    int_open, int_ended = "intention:" + "1" * 32, "intention:" + "2" * 32
    await _reg(conn, int_open, UNIT_B, "intention", "intention", T1)
    await conn.execute(sa.insert(INTENTION).values(
        id=int_open, owner="nora", owed_to=PERSON_SHARED, form="achieve",
        content="Check social count", done_when_form="predicate",
        done_when={"graph_id": social_src[1], "path": ["likes"], "equals": 10},
        delivery_mode="choose_moment",
        trigger={"kind": "condition", "form": "predicate",
                 "value": {"graph_id": social_src[2], "path": ["source_state"], "equals": "live"}},
        **_plane(UNIT_B, "intention", "committed", "open", "Admission", T1),
    ))
    await _reg(conn, int_ended, UNIT_A, "intention", "intention", T0)
    await conn.execute(sa.insert(INTENTION).values(
        id=int_ended, owner="nora", owed_to=PERSON_A, form="achieve",
        content="Send greeting", done_when_form="act_event",
        done_when={"own_delivery": True}, delivery_mode="when_it_comes_up",
        ending="achieved", ended_at=T1,
        **_plane(UNIT_A, "intention", "committed", "ended", "Admission", T0),
    ))
    return {
        "topic_id": topic_id, "claim_base": claim_base, "claim_rev": claim_rev,
        "claim_tomb": claim_tomb, "claim_social": claim_social,
        "int_open": int_open, "int_ended": int_ended,
    }


async def _seed_source_rebuilt_and_acts(
    conn: AsyncConnection, msg_shared: str, claim_rev: str, int_open: str,
    social_src: tuple[str, str, str, str],
) -> dict[str, str]:
    media_gid = item_graph_id("media_item", (101, "b" * 64), UNIT_A)
    await _reg(conn, media_gid, UNIT_A, "item", "media_item", T0)
    await conn.execute(sa.insert(MEDIA_ITEM).values(
        message_id=101, sha256="b" * 64, media_type="image/png", size=64,
        filename="gen.png", role="attachment", graph_id=media_gid,
        **_plane(UNIT_A, "item", "observed", "live", "SqlRecordStore", T0, exposure="external"),
    ))
    media_missing_gid = item_graph_id("media_item", (102, "d" * 64), UNIT_A)
    await _reg(conn, media_missing_gid, UNIT_A, "item", "media_item", T0)
    await conn.execute(sa.insert(MEDIA_ITEM).values(
        message_id=102, sha256="d" * 64, media_type="image/png", size=32,
        filename="hidden.png", role="attachment", graph_id=media_missing_gid,
        **_plane(UNIT_A, "item", "observed", "live", "SqlRecordStore", T0, exposure="external"),
    ))
    carries_id = "item-edge:" + "c" * 64
    await _reg(conn, carries_id, UNIT_A, "edge", "edge", T0)
    await conn.execute(sa.insert(EDGE).values(
        id=carries_id, type="carries", src_id=msg_shared, dst_id=media_gid,
        **_plane(UNIT_A, "edge", "observed", "live", "SqlRecordStore", T0, exposure="external"),
    ))
    exchange_gid = aggregate_graph_id(
        "graph_exchange", (UNIT_A, "signal", ROOM_A, msg_shared), None,
    )
    await _reg(conn, exchange_gid, UNIT_A, "aggregate", "graph_exchange", T0)
    await conn.execute(sa.insert(GRAPH_EXCHANGE).values(
        platform="signal", conversation_id=ROOM_A, first_ts=1000, first_id=101,
        last_ts=1000, last_id=101, text="Generated Alpha: Shared production message",
        members=[msg_shared], graph_id=exchange_gid,
        **_plane(UNIT_A, "aggregate", "computed", "live", "SqlExchanges", T0, exposure="external"),
    ))
    exch_edge = aggregate_graph_id("exchange_edge", (exchange_gid, "cites", msg_shared), None)
    await _reg(conn, exch_edge, UNIT_A, "edge", "edge", T0)
    await conn.execute(sa.insert(EDGE).values(
        id=exch_edge, type="cites", src_id=exchange_gid, dst_id=msg_shared,
        **_plane(UNIT_A, "edge", "computed", "live", "SqlExchanges", T0, exposure="external"),
    ))

    act_id = "act:generated-1"
    act_gid = item_graph_id("nora_act", (act_id,), UNIT_B)
    await _reg(conn, act_gid, UNIT_B, "item", "nora_act", T1)
    await conn.execute(sa.insert(NORA_ACT).values(
        id=act_id, executor="social.check", trigger_id="pass-b1", ordinal=0,
        act_kind="effect", destination="social", authority_intention=int_open,
        guarantee="unknown", graph_id=act_gid,
        **_plane(UNIT_B, "item", "observed", "live", "SqlActStore", T1),
    ))
    out_gid = item_graph_id("nora_act_outcome", (1,), UNIT_B)
    await _reg(conn, out_gid, UNIT_B, "item", "nora_act_outcome", T1)
    await conn.execute(sa.insert(NORA_ACT_OUTCOME).values(
        id=1, act_id=act_id, verdict="done", result={"poll": social_src[3]},
        graph_id=out_gid, **_plane(UNIT_B, "item", "observed", "live", "SqlActStore", T1),
    ))
    po_id = "pass-out:generated-1"
    po_gid = item_graph_id("nora_pass_output", (po_id,), UNIT_B)
    await _reg(conn, po_gid, UNIT_B, "item", "nora_pass_output", T1)
    await conn.execute(sa.insert(NORA_PASS_OUTPUT).values(
        id=po_id, output_kind="expression", authority_intention=int_open,
        content=[f"Noted {social_src[0]} and edge:prose-only"], graph_id=po_gid,
        **_plane(UNIT_B, "item", "observed", "live", "SqlActStore", T1),
    ))

    t_named, t_unnamed = (
        UUID("40000000-0000-0000-0000-000000000001"),
        UUID("40000000-0000-0000-0000-000000000002"),
    )
    tool_named_gid = item_graph_id("tool_call_log", (str(t_named),), UNIT_B)
    tool_unnamed_gid = item_graph_id("tool_call_log", (str(t_unnamed),), UNIT_B)
    for uid, gid, name in ((t_named, tool_named_gid, "named_tool"),
                           (t_unnamed, tool_unnamed_gid, "unnamed_tool")):
        await _reg(conn, gid, UNIT_B, "item", "tool_call_log", T1)
        await conn.execute(sa.insert(TOOL_CALL_LOG).values(
            id=uid, conversation_id=ROOM_A, conversation_type="group", tag_id="wake-tag",
            tool_name=name, tool_input={}, tool_result={}, created_at=T1,
            act_id=act_id, graph_id=gid,
            **_plane(UNIT_B, "item", "observed", "live", "SqlToolCallLogStore", T1),
        ))
    c_named, c_unnamed = (
        UUID("50000000-0000-0000-0000-000000000001"),
        UUID("50000000-0000-0000-0000-000000000002"),
    )
    comp_named_gid = item_graph_id("computer_events", (str(c_named),), UNIT_B)
    comp_unnamed_gid = item_graph_id("computer_events", (str(c_unnamed),), UNIT_B)
    for uid, gid, op in (
        (c_named, comp_named_gid, UUID("51000000-0000-0000-0000-000000000001")),
        (c_unnamed, comp_unnamed_gid, UUID("51000000-0000-0000-0000-000000000002")),
    ):
        await _reg(conn, gid, UNIT_B, "item", "computer_events", T1)
        await conn.execute(sa.insert(COMPUTER_EVENTS).values(
            id=uid, operation_id=op, phase="finished", created_at=T1, started_at=T1,
            finished_at=T1, actor="cognition", platform="signal", conversation_id=ROOM_A,
            conversation_type="group", tag_id="wake-tag", scope="generated-scope",
            tool="shell", path="direct", trace_id="trace-2", span_id="span-2", status="ok",
            request={}, result={}, output_ref={}, act_id=act_id, graph_id=gid,
            **_plane(UNIT_B, "item", "observed", "live", "SqlComputerEventStore", T1),
        ))
    return {
        "media_gid": media_gid, "media_missing_gid": media_missing_gid,
        "exchange_gid": exchange_gid,
        "act_id": act_id, "act_gid": act_gid, "po_id": po_id, "po_gid": po_gid,
        "tool_named_gid": tool_named_gid, "tool_unnamed_gid": tool_unnamed_gid,
        "comp_named_gid": comp_named_gid, "comp_unnamed_gid": comp_unnamed_gid,
    }


async def _seed_source_edges_and_tail(
    conn: AsyncConnection, msg_shared: str, msg_expired: str, source_only_ptr: str,
    social_src: tuple[str, str, str, str], core: dict[str, str], acts: dict[str, str],
) -> str:
    watch_edge_id = "edge:" + "9" * 32
    edges = [
        ("edge:" + "1" * 32, UNIT_A, "draws_on", core["claim_rev"], msg_shared),
        ("edge:" + "2" * 32, UNIT_A, "draws_on", core["claim_rev"], msg_expired),
        ("edge:" + "3" * 32, UNIT_A, "draws_on", core["claim_rev"], acts["media_gid"]),
        ("edge:" + "a" * 32, UNIT_A, "draws_on", core["claim_rev"], acts["media_missing_gid"]),
        ("edge:" + "4" * 32, UNIT_A, "draws_on", core["claim_rev"], acts["exchange_gid"]),
        ("edge:" + "5" * 32, UNIT_A, "about", core["claim_rev"], core["topic_id"]),
        ("edge:" + "6" * 32, UNIT_B, "draws_on", core["claim_social"], social_src[0]),
        ("edge:" + "7" * 32, UNIT_B, "draws_on", core["claim_social"], acts["tool_named_gid"]),
        ("edge:" + "8" * 32, UNIT_B, "draws_on", core["claim_social"], acts["comp_named_gid"]),
        (watch_edge_id, UNIT_A, "watches", core["int_ended"], source_only_ptr),
    ]
    for eid, unit, etype, src_id, dst_id in edges:
        await _reg(conn, eid, unit, "edge", "edge", T1)
        await conn.execute(sa.insert(EDGE).values(
            id=eid, type=etype, src_id=src_id, dst_id=dst_id,
            **_plane(unit, "edge", "inferred", "live", "Admission", T1,
                     reasoning="told", confidence="high"),
        ))

    v_gid = aggregate_graph_id("intention_verdict", (core["int_ended"], UNIT_A), None)
    await _reg(conn, v_gid, UNIT_A, "aggregate", "intention_verdict", T1)
    await conn.execute(sa.insert(INTENTION_VERDICT).values(
        intention_id=core["int_ended"], ending="achieved", ended_at=T1, witness_id=msg_shared,
        form="achieve", owed_to=PERSON_A, condition_form="act_event", graph_id=v_gid,
        **_plane(UNIT_A, "aggregate", "computed", "live", "SqlIntentionVerification", T1),
    ))
    lt_gid = aggregate_graph_id("lesson_tally", (core["claim_rev"], UNIT_A), None)
    await _reg(conn, lt_gid, UNIT_A, "aggregate", "lesson_tally", T1)
    await conn.execute(sa.insert(LESSON_TALLY).values(
        claim_id=core["claim_rev"], support=2, contradiction=0, graph_id=lt_gid,
        **_plane(UNIT_A, "aggregate", "computed", "live", "SqlLessonTally", T1),
    ))
    cs_gid = aggregate_graph_id("claim_support", (core["claim_rev"], UNIT_A), None)
    await _reg(conn, cs_gid, UNIT_A, "aggregate", "claim_support", T1)
    await conn.execute(sa.insert(CLAIM_SUPPORT).values(
        claim_id=core["claim_rev"], support_count=1, last_evidenced_at=T1, graph_id=cs_gid,
        **_plane(UNIT_A, "aggregate", "computed", "live", "SqlClaimSupport", T1),
    ))
    deed_gid = aggregate_graph_id("graph_deed", (UNIT_B, "generated-pass", ""), None)
    await _reg(conn, deed_gid, UNIT_B, "aggregate", "graph_deed", T1)
    await conn.execute(sa.insert(GRAPH_DEED).values(
        pass_id="generated-pass", text="Called pass: 1 web search (ok); ended answered.",  # noqa: S106
        outcome="answered", items=[acts["po_gid"]], graph_id=deed_gid,
        **_plane(UNIT_B, "aggregate", "computed", "live", "SqlActStore", T1),
    ))
    d_gid = item_graph_id("dispute", (10,), UNIT_A)
    await _reg(conn, d_gid, UNIT_A, "item", "dispute", T1)
    await conn.execute(sa.insert(DISPUTE).values(
        id=10, author=PERSON_A, claim_id=core["claim_rev"], graph_id=d_gid,
        **_plane(UNIT_A, "item", "observed", "live", "SqlMemoryIntake", T1),
    ))
    f_gid = item_graph_id("forget_request", (20,), UNIT_B)
    await _reg(conn, f_gid, UNIT_B, "item", "forget_request", T1)
    await conn.execute(sa.insert(FORGET_REQUEST).values(
        id=20, author=PERSON_SHARED, targets=[social_src[0], core["claim_tomb"]], delete_now=False,
        blocked=[{"graph_id": social_src[0], "table": "social_item", "reason": "foreign_key"}],
        graph_id=f_gid, **_plane(UNIT_B, "item", "observed", "live", "SqlMemoryIntake", T1),
    ))
    w_gid = item_graph_id("watch_result", (30,), UNIT_A)
    await _reg(conn, w_gid, UNIT_A, "item", "watch_result", T1)
    await conn.execute(sa.insert(WATCH_RESULT).values(
        id=30, watch_edge=watch_edge_id, content_hash="f" * 64, graph_id=w_gid,
        **_plane(UNIT_A, "item", "observed", "live", "SqlWatchResults", T1),
    ))
    await conn.execute(sa.insert(EXPIRED_COVERAGE).values(
        id=40, unit=UNIT_A, source="messages", identity=PERSON_A,
        **{"from": T0, "to": T1},
    ))
    pe_gid = item_graph_id("presence_event", (50,), UNIT_A)
    await _reg(conn, pe_gid, UNIT_A, "item", "presence_event", T1)
    await conn.execute(sa.insert(PRESENCE_EVENT).values(
        id=50, subject_id=PERSON_A, person_id=PERSON_A, circle_id="generated-circle",
        event="stay_began", episode_ts=1000, at_ts=1000, source_healthy=True,
        proof_from_ts=900, proof_to_ts=1100, graph_id=pe_gid,
        **_plane(UNIT_A, "item", "observed", "live", "SqlMobilityStore", T1, exposure="location"),
    ))
    await conn.execute(sa.insert(GRAPH_STIMULUS), [
        {"unit": UNIT_A, "kind": "new_item", "graph_id": msg_shared, "occurrence": "",
         "eligible_at": T0, "recorded_at": T0, "source": "messages", "room": ROOM_A,
         "identity": PERSON_A, "cues": [], "revision_id": None, "dependents": [core["claim_rev"]]},
        {"unit": UNIT_B, "kind": "new_item", "graph_id": social_src[0], "occurrence": "",
         "eligible_at": T0, "recorded_at": T0, "source": "social_item", "room": None,
         "identity": PERSON_SHARED, "cues": [], "revision_id": None,
         "dependents": [core["claim_social"]]},
        {"unit": UNIT_A, "kind": "new_item", "graph_id": acts["media_gid"], "occurrence": "",
         "eligible_at": T0, "recorded_at": T0, "source": "media_item", "room": ROOM_A,
         "identity": PERSON_A, "cues": [], "revision_id": None, "dependents": []},
        {"unit": UNIT_B, "kind": "intention_due", "graph_id": core["int_open"], "occurrence": "1",
         "eligible_at": T1, "recorded_at": T1, "source": "intention", "room": None,
         "identity": PERSON_SHARED, "cues": [], "revision_id": None, "dependents": []},
        {"unit": UNIT_A, "kind": "aggregate_crossing", "graph_id": acts["exchange_gid"],
         "occurrence": "", "eligible_at": T1, "recorded_at": T1, "source": "graph_exchange",
         "room": ROOM_A, "identity": PERSON_A, "cues": [], "revision_id": None, "dependents": []},
    ])
    await conn.execute(sa.insert(GRAPH_STIMULUS_CLAIM), [
        {"unit": UNIT_A, "kind": "new_item", "graph_id": msg_shared, "occurrence": "",
         "claimant": "wake", "pass_id": "pass-1", "state": "closed",
         "claimed": T0, "settled": T1, "attempts": 1},
        {"unit": UNIT_A, "kind": "new_item", "graph_id": acts["media_gid"], "occurrence": "",
         "claimant": "wake", "pass_id": "pass-1", "state": "closed",
         "claimed": T0, "settled": T1, "attempts": 1},
        {"unit": UNIT_B, "kind": "new_item", "graph_id": social_src[0], "occurrence": "",
         "claimant": "wake", "pass_id": "pass-b1", "state": "closed",
         "claimed": T0, "settled": T1, "attempts": 1},
    ])
    await conn.execute(sa.insert(GRAPH_REPLAY_RECEIPT), [{
        "unit": UNIT_B, "pass_id": "pass-b1", "clock": T1,
        "inputs": {social_src[0]: "digest-social"}, "recorded_at": T1,
    }])
    await _seed_source_not_copied_and_partial(conn)
    return watch_edge_id


async def _seed_source_not_copied_and_partial(conn: AsyncConnection) -> None:
    await conn.execute(sa.insert(ROOM_ROSTER).values(
        platform="signal", conversation_id=ROOM_A, status="ok",
        members=[PERSON_A], member_names={}, observed_at=T1, recorded_at=T1,
    ))
    await conn.execute(sa.insert(PRESENCE_MEMBER_STATE).values(
        circle_id="generated-circle", person_id=PERSON_A, state="live",
        at_ms=1000, recorded_at=T1,
    ))
    await conn.execute(sa.insert(PENDING_PASS_STIMULUS), [{
        "unit": UNIT_A, "pass_id": "pass-pending", "proactive": False, "eligible_at": T1,
    }])
    await conn.execute(sa.text("CREATE SCHEMA IF NOT EXISTS nora_eval_clock"))
    await conn.execute(sa.text("""
        CREATE TABLE IF NOT EXISTS nora_eval_clock.backfill_partial (
            unit TEXT NOT NULL, pass_id TEXT NOT NULL, stimuli JSONB NOT NULL,
            cause TEXT NOT NULL, recorded_at TIMESTAMPTZ NOT NULL,
            resolution TEXT, resolved_at TIMESTAMPTZ,
            PRIMARY KEY (unit, pass_id)
        )
    """))
    await conn.execute(sa.text("""
        INSERT INTO nora_eval_clock.backfill_partial
            (unit, pass_id, stimuli, cause, recorded_at, resolution, resolved_at)
        VALUES (:u, 'pass-1', '[]'::jsonb, 'timeout', :t0, 'accepted', :t1)
    """), {"u": UNIT_A, "t0": T0, "t1": T1})


async def seed_cutover_databases(
    source_engine: AsyncEngine, target_engine: AsyncEngine,
) -> CutoverIds:
    """Populate `source` (finished copy) and `target` (registered production copy) at head."""
    src_social_uuids = (
        UUID("10000000-0000-0000-0000-000000000001"),
        UUID("10000000-0000-0000-0000-000000000002"),
        UUID("10000000-0000-0000-0000-000000000003"),
        UUID("10000000-0000-0000-0000-000000000004"),
    )
    tgt_social_uuids = (
        UUID("20000000-0000-0000-0000-000000000001"),
        UUID("20000000-0000-0000-0000-000000000002"),
        UUID("20000000-0000-0000-0000-000000000003"),
        UUID("20000000-0000-0000-0000-000000000004"),
    )
    async with target_engine.begin() as conn:
        (
            msg_shared, msg_prod_only, social_tgt, shared_ptr, shared_about, social_about_tgt,
        ) = await _seed_target(conn, tgt_social_uuids)

    async with source_engine.begin() as conn:
        await _insert_message(conn, 101, UNIT_A, "Shared production message", 1000, T0)
        msg_expired = await _insert_message(conn, 102, UNIT_A, "Expired in production", 2000, T0)
        social_src = await _insert_social_set(conn, UNIT_B, src_social_uuids, T0)
        await _insert_pointer(conn, UNIT_A, "identity", PERSON_A, T0)
        ptr_b_src = await _insert_pointer(conn, UNIT_B, "identity", PERSON_SHARED, T0)
        source_only_ptr = await _insert_pointer(
            conn, UNIT_A, "source", "https://nora.example.test", T0,
        )
        await _insert_about(conn, UNIT_A, msg_shared, shared_ptr, T0)
        social_about_src = await _insert_about(conn, UNIT_B, social_src[0], ptr_b_src, T0)

        core = await _seed_source_entities_claims_intentions(conn, msg_shared, social_src)
        acts = await _seed_source_rebuilt_and_acts(
            conn, msg_shared, core["claim_rev"], core["int_open"], social_src,
        )
        watch_edge_id = await _seed_source_edges_and_tail(
            conn, msg_shared, msg_expired, source_only_ptr, social_src, core, acts,
        )

    return CutoverIds(
        msg_shared=msg_shared, msg_expired=msg_expired, msg_prod_only=msg_prod_only,
        social_item_src=social_src[0], social_item_tgt=social_tgt[0],
        social_count_src=social_src[1], social_count_tgt=social_tgt[1],
        social_state_src=social_src[2], social_state_tgt=social_tgt[2],
        social_poll_src=social_src[3], social_poll_tgt=social_tgt[3],
        social_about_src=social_about_src, social_about_tgt=social_about_tgt,
        shared_pointer=shared_ptr, source_only_pointer=source_only_ptr,
        shared_about_edge=shared_about, topic_id=core["topic_id"],
        claim_base=core["claim_base"], claim_rev=core["claim_rev"],
        claim_tombstoned=core["claim_tomb"], intention_open=core["int_open"],
        intention_ended=core["int_ended"], act_id=acts["act_id"], act_graph_id=acts["act_gid"],
        pass_output_id=acts["po_id"], pass_output_graph_id=acts["po_gid"],
        tool_named_gid=acts["tool_named_gid"], tool_unnamed_gid=acts["tool_unnamed_gid"],
        comp_named_gid=acts["comp_named_gid"], comp_unnamed_gid=acts["comp_unnamed_gid"],
        media_gid=acts["media_gid"], media_missing_gid=acts["media_missing_gid"],
        exchange_gid=acts["exchange_gid"],
        watch_edge_id=watch_edge_id,
    )


@pytest.fixture
async def cutover_dbs(
    pg_admin, pg_template,
) -> AsyncIterator[tuple[AsyncEngine, AsyncEngine, CutoverIds]]:
    with (
        _pg_database(pg_admin, pg_template) as source_url,
        _pg_database(pg_admin, pg_template) as target_url,
    ):
        source = create_sql_engine(source_url)
        target = create_sql_engine(target_url)
        try:
            ids = await seed_cutover_databases(source, target)
            yield source, target, ids
        finally:
            await source.dispose()
            await target.dispose()


async def table_digest(engine: AsyncEngine, tables: tuple[str, ...]) -> dict[str, tuple[int, str]]:
    out: dict[str, tuple[int, str]] = {}
    async with engine.connect() as conn:
        for name in tables:
            table = METADATA.tables[name]
            rows = (await conn.execute(sa.select(table))).mappings().all()
            out[name] = (len(rows), repr(sorted(repr(sorted(r.items())) for r in rows)))
    return out


async def target_snapshot(engine: AsyncEngine) -> dict[str, tuple[int, str]]:
    return await table_digest(engine, (
        "registry", "entity", "claim", "intention", "edge", "row_history",
        "messages", "social_item", "social_item_count", "social_item_state", "social_poll",
        "tool_call_log", "computer_events", "graph_stimulus", "graph_replay_receipt",
    ))
