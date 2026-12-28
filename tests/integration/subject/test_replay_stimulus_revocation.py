"""Recorded replay acquisition obeys current revocations at the source."""

from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url

from evals.case import Anchor, Replay, Stimulus
from evals.outcome import PASS
from evals.replay_stimulus import read_replay
from nora.domain.models import NormalizedMessage
from nora.infra.sql import create_sql_engine
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.graph_revocations import capture_restore_revocations
from nora.infra.sql.schema import BRIDGE_EVENT, MESSAGES
from nora.subject.eval_evidence import EvidenceError
from nora.subject.journey import Envelope, message_to_dict
from nora.subject.sandbox import sandbox_database
from tests.integration.eval_clone_support import seed_hidden_message
from tests.integration.subject.eval_runner_support import CUT_MS, ROOM
from tests.integration.subject.test_eval_index_restore import UNIT, _deferred_forget


@pytest.mark.parametrize("refuse", ["replay", "quote", "authority"])
async def test_replay_reads_current_authority_before_releasing_input(pg_url, refuse):
    engine = create_sql_engine(pg_url)
    try:
        async with engine.begin() as conn:
            for number, graph_id in enumerate(("quote", "replay"), start=1):
                await conn.execute(sa.insert(REGISTRY).values(
                    unit=UNIT, id=graph_id, kind="item", table_name="messages",
                ))
                await conn.execute(sa.insert(MESSAGES).values(
                    id=number, unit=UNIT, graph_id=graph_id, platform=ROOM[0],
                    conversation_id=ROOM[1], conversation_type="group", sender_id="generated",
                    sender_name="Generated", body="generated " + graph_id, ts=CUT_MS + number,
                    quoted_ts=CUT_MS + 1 if number == 2 else None,
                ))
    finally:
        await engine.dispose()
    name = make_url(pg_url).database
    async with sandbox_database(
        pg_url, template=name, name=f"{name}_history", disconnect_template=False,
    ) as clone:
        anchor = Anchor(*ROOM, CUT_MS)
        replay = Replay(2)
        authority = pg_url
        before = await read_replay(clone, anchor, replay, revocation_authority_url=authority)
        assert before.message.body == "generated replay"
        assert before.message.quote and before.message.quote.author_id == "generated"
        if refuse == "authority":
            unreachable = make_url(pg_url).set(database=f"missing_{uuid4().hex}")
            authority = unreachable.render_as_string(hide_password=False)
        else:
            await _deferred_forget(pg_url, refuse)
        with pytest.raises(EvidenceError, match=r"revoked|unavailable"):
            await read_replay(clone, anchor, replay, revocation_authority_url=authority)


async def test_replay_refuses_an_attachment_withdrawn_with_a_message_of_no_unit(
    pg_url, empty_pg_url,
):
    digest = "b" * 64
    ts = CUT_MS + 1
    message = NormalizedMessage(
        *ROOM, "group", "generated", "Generated", ts, "fixture attachment", {},
    )
    envelope = Envelope(
        platform=ROOM[0], account_key="generated", kind="message", source_key="generated-source",
        event_id="generated-event", conversation_id=ROOM[1], conversation_type="group",
        sender_id=message.sender_id, sender_name=message.sender_name, sent_ms=ts,
        received_ms=ts, queued_ms=ts, time_quality="upstream",
        message=message_to_dict(message), attachments=({"sha256": digest},),
    )
    engine = create_sql_engine(pg_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.insert(REGISTRY).values(
                unit=UNIT, id="replay", kind="item", table_name="messages",
            ))
            await conn.execute(sa.insert(MESSAGES).values(
                id=2, unit=UNIT, graph_id="replay", platform=ROOM[0],
                conversation_id=ROOM[1], conversation_type="group", sender_id=message.sender_id,
                sender_name=message.sender_name, body=message.body, ts=ts,
            ))
            await conn.execute(sa.insert(BRIDGE_EVENT).values(
                id=envelope.event_id, platform=envelope.platform, account_key=envelope.account_key,
                source_key=envelope.source_key, source_digest="generated-digest",
                kind="message", stream="generated-stream", stream_id="1-0", state="done",
                conversation_id=ROOM[1], conversation_type="group", sender_id=message.sender_id,
                received_ms=ts, queued_ms=ts, time_quality="upstream",
                payload={"envelope": envelope.to_fields()},
            ))
    finally:
        await engine.dispose()

    anchor, replay = Anchor(*ROOM, CUT_MS), Replay(2)
    before = await read_replay(pg_url, anchor, replay, revocation_authority_url=pg_url)
    assert before.attachments == ({"sha256": digest},)
    await seed_hidden_message(empty_pg_url, 1, attachment=digest)
    overlay = await capture_restore_revocations(empty_pg_url)
    assert ("", "media_objects", digest) in overlay.keys
    assert not overlay.revokes_native("messages", "2", unit=UNIT)
    with pytest.raises(EvidenceError, match="replay attachment is revoked"):
        await read_replay(pg_url, anchor, replay, revocation_authority_url=empty_pg_url)


@pytest.mark.parametrize(("mentioned", "expected"), [("nora-recorded", True), ("someone", False)])
async def test_replay_knows_when_the_source_mentioned_noras_own_account(
    pg_url, mentioned, expected,
):
    # The subject answers to its own account, so a recorded mention of the source's Nora
    # is what lets a replayed called turn reach her at all.
    engine = create_sql_engine(pg_url)
    try:
        async with engine.begin() as conn:
            for graph_id in ("nora-said", "asked"):
                await conn.execute(sa.insert(REGISTRY).values(
                    unit=UNIT, id=graph_id, kind="item", table_name="messages",
                ))
            await conn.execute(sa.insert(MESSAGES).values(
                id=1, unit=UNIT, graph_id="nora-said", platform=ROOM[0], conversation_id=ROOM[1],
                conversation_type="group", sender_id="nora-recorded", sender_name="Nora",
                body="generated answer", ts=CUT_MS - 1, is_nora=1,
            ))
            await conn.execute(sa.insert(MESSAGES).values(
                id=2, unit=UNIT, graph_id="asked", platform=ROOM[0], conversation_id=ROOM[1],
                conversation_type="group", sender_id="generated", sender_name="Generated",
                body="generated question", ts=CUT_MS + 1, mentions_json=f'["{mentioned}"]',
            ))
    finally:
        await engine.dispose()
    recorded = await read_replay(pg_url, Anchor(*ROOM, CUT_MS), Replay(2),
                                 revocation_authority_url=pg_url)
    assert recorded.mentions_self is expected


@pytest.mark.parametrize("own", [True, False], ids=["nora", "other"])
async def test_called_replay_preserves_who_was_quoted(
    clean_pg_url, pg_template, tmp_path, monkeypatch, own,
):
    from tests.integration.subject.eval_runner_support import (
        GeneratedModel,
        case,
        check,
        evidence_run,
        runner,
    )

    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.begin() as conn:
            room = {"platform": ROOM[0], "conversation_id": ROOM[1], "conversation_type": "group"}
            await conn.execute(sa.insert(MESSAGES).values(
                **room, sender_id="recorded-author", sender_name="Author", ts=CUT_MS + 1,
                body="Generated original.", is_nora=int(own), delivery_status="sent",
            ))
            request = await conn.scalar(sa.insert(MESSAGES).values(
                **room, sender_id="+852111", sender_name="Miles", ts=CUT_MS + 60_000,
                quoted_ts=CUT_MS + 1, body="Generated follow-up.",
            ).returning(MESSAGES.c.id))
    finally:
        await engine.dispose()

    model = GeneratedModel()
    replay = case((Stimulus("ask", message=Replay(request)),), (
        check("ask", "outcome", **{"is": "delivered" if own else "silent:no_trigger"}),
    ))
    with evidence_run(tmp_path):
        trial = await runner(clean_pg_url, pg_template, model, tmp_path, overrides={
            "engagement.trigger.enabled": False,
        }).run(replay)
    assert trial.verdict == PASS, trial.error or trial.checks
    assert bool(model.requests) is own
