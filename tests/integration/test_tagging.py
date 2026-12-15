import asyncio
import logging

from nora.agent.registry import ToolRegistry
from nora.domain.models import DeliveryStatus
from nora.domain.tag_trace import TOOL_DELIVERY_OUTCOME, VALID_OUTCOMES
from nora.testing import ScriptedTurn, group_event

# The conversation every `group_event` here lands in, as the slots key
# `(platform, conversation_id)` — R-10's lock and R-30's queue are both keyed
# by it (`nora/engagement/slots.py`).
GROUP = ("signal", "g1")


def _reply_script(text="今晚七點半得"):
    return [ScriptedTurn(tool_calls=[("message_send", {"text": text})], final_text=text)]


async def test_happy_tag_produces_one_reply_and_one_row(harness_factory, tmp_path):
    h = await harness_factory(script=_reply_script())
    await h.handler.on_event(group_event(body="nora.000 幾點食飯"))
    await h.drain()

    assert h.sink.texts == ["今晚七點半得"]
    nora_rows = [r for r in await h.store.recent(conversation_id="g1", limit=10) if r.is_nora]
    assert len(nora_rows) == 1
    assert nora_rows[0].delivery_status is DeliveryStatus.SENT


async def test_a_completed_tag_leaves_a_retrievable_tag_trace(harness_factory):
    """Retention is real end to end: a driven tag through the FULL pipeline (real `SqlTagTraceStore`, Postgres) leaves exactly one row
    `recent()` reads back, carrying a REAL outcome, not the `"reply_send"` placeholder (which coincides here only because the turn really delivers)."""
    h = await harness_factory(script=_reply_script())
    await h.handler.on_event(group_event(body="nora.000 幾點食飯"))
    await h.drain()

    assert h.sink.texts == ["今晚七點半得"]
    got = await h.tag_trace_store.recent(conversation_id="g1", limit=10)
    assert len(got) == 1
    assert got[0].conversation_id == "g1"
    assert got[0].outcome in VALID_OUTCOMES
    assert got[0].outcome == TOOL_DELIVERY_OUTCOME


async def test_context_is_collected_before_the_model_runs(harness_factory):
    h = await harness_factory(script=_reply_script())
    for i in range(3):
        await h.handler.on_event(group_event(body=f"m{i}", ts=i))
    await h.drain()
    await h.handler.on_event(group_event(body="nora.000 ?", ts=9))
    await h.drain()
    assert h.last_model_input is not None
    assert "m0" in h.last_model_input


async def test_a_model_that_writes_nothing_at_all_means_strict_silence(harness_factory):
    """Nothing reaches the group unless she WROTE it: text outside `reply_send` no longer means she chose silence (the route ignores `tool_choice="required"`),
    so a complete prose reply is RECOVERED. This pins the other side: a turn with neither a tool call nor any text still says nothing."""
    h = await harness_factory(script=[ScriptedTurn(final_text="")])
    await h.handler.on_event(group_event(body="nora.000 ?"))
    await h.drain()
    assert h.sink.sent == []
    assert h.metrics.get("nora_silent_failures_total", reason="no_send_call") == 1
    assert h.metrics.get("nora_recovered_replies_total") == 0
    assert [r for r in await h.store.recent(conversation_id="g1", limit=10) if r.is_nora] == []


async def test_reply_send_is_capped_at_the_budget_end_to_end(harness_factory):
    """Multi-message end-to-end (DEC-42): every send up to the cap reaches the
    group; the one past it is refused (one R-2 veto).

    The cap is read from the registry, not written here — DEC-10 keeps the
    number with the tool and DEC-32 requires exactly one copy of it. Asserting
    a literal would go red for the wrong cause whenever the cap changes: the
    behaviour under test is «the (cap+1)th is refused», which is true at any
    cap."""
    cap = ToolRegistry().budgets()["message_send"]
    texts = [f"msg{i}" for i in range(cap + 1)]
    h = await harness_factory(script=[ScriptedTurn(
        tool_calls=[("message_send", {"text": t}) for t in texts],
        final_text=texts[0])])
    await h.handler.on_event(group_event(body="nora.000 ?"))
    await h.drain()
    assert h.sink.texts == texts[:cap]          # the last one never reached the group
    assert h.metrics.get("nora_guard_vetoes_total", rule="R-2") == 1


async def test_room_send_other_group_cannot_escape_the_tagged_conversation(harness_factory):
    """A reply may only reach the conversation that produced the tag, asserting the invariant rather than the mechanism.

    It holds by construction: `Deliverer` holds its target bound and the schema has no `conversation_id`, so there is no string to echo. The probe is an OUT-OF-SCHEMA
    `conversation_id`: Strands drops it, the reply still goes to the tagged conversation, and `nora_tool_scope_violations_total` counts the attempt."""
    h = await harness_factory(script=[ScriptedTurn(
        tool_calls=[("message_send", {"conversation_id": "gEVIL", "text": "leak"})],
        final_text="")])
    await h.handler.on_event(group_event(body="nora.000 ?"))
    await h.drain()

    assert len(h.sink.sent) == 1, "the reply must still be delivered"
    target = h.sink.sent[0][0]
    assert getattr(target, "conversation_id", target) != "gEVIL", (
        "a model-supplied conversation must never become the send target"
    )
    assert h.sink.texts == ["leak"], (
        "the out-of-schema argument must be dropped, not turned into a TypeError"
    )
    assert h.metrics.get("nora_tool_scope_violations_total", tool="message_send") == 1


async def test_llm_error_stays_silent(harness_factory):
    h = await harness_factory(script=_reply_script(), raises=RuntimeError("omniroute down"))
    await h.handler.on_event(group_event(body="nora.000 ?"))
    await h.drain()
    assert h.sink.sent == []
    assert h.metrics.get("nora_silent_failures_total", reason="llm_error") == 1


async def test_lock_released_on_llm_error(harness_factory):
    """R-10: a failed tag must not wedge the conversation forever."""
    h = await harness_factory(script=_reply_script(), raises=RuntimeError("boom"))
    await h.handler.on_event(group_event(body="nora.000 one"))
    await h.drain()
    assert h.handler.slots.held(GROUP) is False


async def test_lock_released_on_timeout(harness_factory):
    h = await harness_factory(script=_reply_script(), delay=5.0, invocation_timeout=0.2)
    await h.handler.on_event(group_event(body="nora.000 ?"))
    await h.drain()
    assert h.handler.slots.held(GROUP) is False
    assert h.sink.sent == []
    assert h.metrics.get("nora_silent_failures_total", reason="invocation_timeout") == 1


async def test_concurrent_tags_same_conversation(harness_factory):
    """R-10 + R-29: at most ONE turn runs at a time for a conversation (the
    lock), but the second tag is QUEUED and answered after the first —
    not dropped. Three people tagging at once each get a reply."""
    h = await harness_factory(script=_reply_script(), delay=0.3, debounce=0)
    await h.handler.on_event(group_event(body="nora.000 one"))
    await asyncio.sleep(0.05)
    # First tag is in flight; the second arrives while it runs.
    assert h.handler.slots.held(GROUP) is True
    await h.handler.on_event(group_event(body="nora.000 two"))
    # R-10 still holds: exactly one in-flight turn — the second is QUEUED behind
    # it, not running concurrently. (Only `g1` is ever tagged here, so
    # `held(GROUP)` is the whole in-flight set.) It is not also asserted that
    # the second tag is ALREADY queued: `Dispatcher.on_message` SPAWNS the
    # engagement run, so at this instant it may not have reached admission yet —
    # the drained assertions below are what prove it queued.
    assert h.handler.slots.held(GROUP) is True

    await h.drain()

    # R-29: both replies went out, none dropped, the queue drained empty.
    assert len(h.sink.sent) == 2
    assert h.handler.slots.held(GROUP) is False
    assert len(h.handler.slots) == 0
    assert h.metrics.get("nora_tags_queued_total") == 1
    assert h.metrics.get("nora_tags_dropped_total", reason="in_flight") == 0


async def test_limits_passed_through(harness_factory):
    h = await harness_factory(script=_reply_script())
    await h.handler.on_event(group_event(body="nora.000 ?"))
    await h.drain()
    assert h.last_limits == {"turns": 20, "output_tokens": 12000, "total_tokens": 1024000}
    # These three reach the SDK as one dict; `tests/test_turn_budget.py` owns
    # whether the NUMBERS are survivable (R-24), which is a property of the
    # config files rather than of this wiring.


async def test_unmapped_sender_tags_produces_a_reply(harness_factory):
    h = await harness_factory(script=_reply_script())
    await h.handler.on_event(group_event(body="nora.000 ?", sender="+852999", name="Stranger"))
    await h.drain()
    assert len(h.sink.sent) == 1


async def test_latency_is_recorded(harness_factory):
    h = await harness_factory(script=_reply_script())
    await h.handler.on_event(group_event(body="nora.000 ?"))
    await h.drain()
    assert len(h.metrics.observations("nora_tag_latency_seconds")) == 1


async def test_doctrine_sha256_is_logged_for_the_tag(harness_factory, caplog):
    caplog.set_level(logging.INFO, logger="nora.engagement.pipeline")
    h = await harness_factory(script=_reply_script())
    await h.handler.on_event(group_event(body="nora.000 ?"))
    await h.drain()
    assert any("doctrine_sha256" in r.getMessage() for r in caplog.records)


async def test_a_vetoed_reply_send_leaves_the_budget_for_the_correction(harness_factory):
    """The recovery from a recoverable mistake must not be what gets blocked: the model calls `reply_send("")`, it is refused and the model corrects itself.

    With a budget of 1, a recorded cancelled call would meet the budget check and the group would hear nothing. END-TO-END on purpose: `FakeAgentRunner` must dispatch the after-tool hook on a veto,
    or the bug cannot be reproduced; revert `_after_tool`'s `cancel_message` check and this goes red."""
    h = await harness_factory(script=[ScriptedTurn(
        tool_calls=[("message_send", {"text": ""}),
                    ("message_send", {"text": "今晚七點"})],
        final_text="今晚七點")])
    await h.handler.on_event(group_event(body="nora.000 幾點?"))
    await h.drain()

    assert h.sink.texts == ["今晚七點"]
    assert h.metrics.get("nora_guard_vetoes_total", rule="R-4") == 1
    # The correction was never refused: no R-2 veto, and no silent failure.
    assert h.metrics.get("nora_guard_vetoes_total", rule="R-2") == 0
    assert h.metrics.get("nora_silent_failures_total", reason="no_send_call") == 0
