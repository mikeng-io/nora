"""What a voice in a live call asked for stays limited when it comes due: nobody but the caller
notices it, now or later (docs/design/voice/live-call.md «Call requests»)."""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from nora.domain.spoken import spoken_envelope
from nora.infra.sql.schema import BRIDGE_WORK
from tests.infra.test_proactive_claims import seed_due
from tests.infra.test_proactive_pass import ScriptedRunner, setup
from tests.infra.test_retrieval_scope import PERSON
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import intention


@pytest.mark.parametrize("asked", ["aloud", "in writing"])
async def test_a_promise_a_voice_asked_for_is_kept_with_what_that_request_could_use(
        scenario, asked):
    """Also once a later pass has revised it."""
    await intention(scenario, "opened", state="superseded", **{"pass": "asking-turn"})
    await seed_due(scenario, replaces="opened", **{"pass": "revising-turn"})
    raw = spoken_envelope("generated-call", 0) if asked == "aloud" else {}
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(BRIDGE_WORK).values(
            kind="turn", ordinal=0, platform="portal", account_key="nora",
            conversation_id=PERSON, state="done",
            payload={"tag_id": "asking-turn", "message": {"raw": raw}}))
    runner = ScriptedRunner(())
    poller, _, _ = setup(scenario, runner)
    await poller.poll()
    [request] = runner.calls
    tools = {tool.tool_name for tool in request["tools"]}
    assert {"message_send", "graph_commit", "graph_search"} <= tools
    assert ("poll_create" in tools) is (asked == "in writing")
