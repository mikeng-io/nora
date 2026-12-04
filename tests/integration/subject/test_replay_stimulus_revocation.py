"""Recorded replay acquisition obeys current revocations at the source."""

from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url

from evals.case import Anchor, Replay
from evals.replay_stimulus import read_replay
from nora.infra.sql import create_sql_engine
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.schema import MESSAGES
from nora.subject.eval_evidence import EvidenceError
from nora.subject.sandbox import sandbox_database
from tests.integration.subject.eval_runner_support import CUT_MS, ROOM
from tests.integration.subject.test_eval_index_restore import UNIT, _deferred_forget


@pytest.mark.parametrize("refuse", ["replay", "quote", "authority"])
async def test_replay_reads_current_authority_before_releasing_input(pg_url, monkeypatch, refuse):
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
        pg_url, template=name, name=f"{name}_eval", disconnect_template=False,
    ) as clone:
        anchor = Anchor(*ROOM, CUT_MS)
        replay = Replay(2)
        before = await read_replay(clone, anchor, replay)
        assert before.message.body == "generated replay"
        assert before.message.quote and before.message.quote.author_id == "generated"
        if refuse == "authority":
            unreachable = make_url(pg_url).set(database=f"missing_{uuid4().hex}")
            monkeypatch.setattr(
                "evals.replay_stimulus.authority_url",
                lambda _: unreachable.render_as_string(hide_password=False), raising=False,
            )
        else:
            await _deferred_forget(pg_url, refuse)
        with pytest.raises(EvidenceError, match=r"revoked|unavailable"):
            await read_replay(clone, anchor, replay)
