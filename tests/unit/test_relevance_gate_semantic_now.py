"""The relevance gate renders transcript age against the composed semantic clock."""

import dataclasses
from datetime import UTC, datetime

from tests.unit.test_relevance_gate import _Client, _gate, _row


async def test_the_gate_prompt_uses_the_injected_clock_for_transcript_age():
    semantic_now = datetime(2020, 1, 2, 12, tzinfo=UTC)
    ts = int(semantic_now.timestamp() * 1000) - 3 * 3600_000
    row = dataclasses.replace(_row("the ferry question"), ts=ts)
    client = _Client('{"verdict": "go", "relevance_score": 0.7}')

    class Rows:
        async def recent(self, *, conversation_id, limit):
            return (row,)

    await _gate(client, records=Rows(), clock=lambda: semantic_now).decide(
        platform="discord", conversation_id="g/1")

    assert 'age="3h ago"' in client.prompts[0]
