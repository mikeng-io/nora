"""Which verbs END A TURN is a property of the TOOL, not of the guard, tested in two layers.

Unit half: `ReplyGuard` cancels the model call once a terminal tool has used its cap. SDK half:
that cancellation stops the Strands loop, the only way a turn ends under `required`. Synthetic
budgets of one and two, with `clock_read` marked terminal: a second terminal verb is a table
edit."""

from __future__ import annotations

import json
from collections.abc import AsyncIterable
from typing import Any

import pytest
from strands.models.model import Model

from nora.agent import factory
from nora.agent.guards import Deliverer, ReplyGuard
from nora.agent.ports import ToolSpec, adapt
from nora.agent.registry import ToolRegistry
from nora.app.agent_runner import LiveAgentRunner
from nora.doctrine.loader import Doctrine
from nora.domain.models import ConversationTarget, NormalizedMessage, TagContext
from nora.obs.metrics import Metrics
from tests.builders import HONG_KONG
from tests.fakes import FixedModelSource, SinkSender

RETRY = factory.build_retry_policy(timeout_seconds=30.0)
TARGET = ConversationTarget("signal", "g1", "group")

# The terminal verb's budget IS the message cap: the turn ends when no terminal verb can be called
# AGAIN. Synthetic budgets of one and two separate exhaustion from first use.
BUDGETS = {"clock_read": 1}
BUDGETS_TWICE = {"clock_read": 2}


# ---- the shapes the SDK really passes -------------------------------------
#
# `_after_tool` reads three fields and the difference between two of them is
# load-bearing, so the doubles below carry all three exactly as
# `strands.tools.executors._executor` builds them: a call that RAN gets a
# success `ToolResult` and `cancel_message=None`; a call `_before_tool`
# cancelled gets an ERROR result, `cancel_message` set — and `exception` still
# None, which is why `exception` alone cannot tell them apart.


class _AfterToolCall:
    def __init__(self, name: str, *, cancel_message: str | None = None,
                 exception: Exception | None = None) -> None:
        self.tool_use = {"name": name, "input": {}, "toolUseId": "t1"}
        self.exception = exception
        self.cancel_message = cancel_message
        self.result = (
            {"toolUseId": "t1", "status": "error", "content": [{"text": cancel_message}]}
            if cancel_message is not None
            else {"toolUseId": "t1", "status": "success", "content": [{"text": "True"}]}
        )


class _BeforeModelCall:
    """`cancel` starts False and is a `bool | str`, exactly as the SDK declares."""

    def __init__(self) -> None:
        self.cancel: bool | str = False


class _NeverLatches:
    """A `Deliverer` that delivered nothing — the control for the probe.

    Not a stand-in for the real class: `delivered`/`attempted`/`exhausted` are
    the properties `ReplyGuard` reads, and all answer False here because
    nothing was ever sent and nothing was therefore spent. A test whose
    deliverer claimed delivery would make the reverted implementation pass and
    the probe worthless.
    """

    delivered = False
    attempted = False
    exhausted = False


def _guard(*, terminal, deliverer=None, metrics=None, budgets=None) -> ReplyGuard:
    return ReplyGuard(
        conversation_id="g1", budgets=budgets or BUDGETS, terminal=terminal,
        deliverer=deliverer, metrics=metrics or Metrics(),
    )


# ---- the unit half ---------------------------------------------------------


def test_the_turn_is_not_over_before_anything_has_run():
    event = _BeforeModelCall()
    _guard(terminal={"clock_read"})._before_model(event)
    assert event.cancel is False


def test_a_terminal_tool_that_ran_ends_the_turn():
    guard = _guard(terminal={"clock_read"})
    guard._after_tool(_AfterToolCall("clock_read"))
    event = _BeforeModelCall()
    guard._before_model(event)
    assert event.cancel == "Reply already sent — the turn is finished."


def test_a_tool_that_is_not_terminal_leaves_the_turn_running():
    """The same call, the same guard, one different declaration."""
    guard = _guard(terminal={"message_send"})
    guard._after_tool(_AfterToolCall("clock_read"))
    event = _BeforeModelCall()
    guard._before_model(event)
    assert event.cancel is False


def test_a_terminal_call_the_guard_cancelled_does_not_end_the_turn():
    """A vetoed `message_send` never ran, so it cannot have ended anything.

    Strands fires `AfterToolCallEvent` for a cancelled call too, so a latch checking only
    `exception` would count an empty-text reply as delivered; `cancel_message` separates them."""
    guard = _guard(terminal={"clock_read"})
    guard._after_tool(_AfterToolCall("clock_read", cancel_message="Your reply text is empty."))
    event = _BeforeModelCall()
    guard._before_model(event)
    assert event.cancel is False


def test_a_terminal_call_that_raised_does_not_end_the_turn():
    guard = _guard(terminal={"clock_read"})
    guard._after_tool(_AfterToolCall("clock_read", exception=RuntimeError("boom")))
    event = _BeforeModelCall()
    guard._before_model(event)
    assert event.cancel is False


def test_replies_end_the_turn_at_the_cap_not_before():
    """The turn ends when `message_send`'s BUDGET is spent, not on the first reply.

    A delivery refusal the call recorded spends one; a pre-tool veto spends none. The (cap+1)th
    call is refused. The cap is READ from the registry, the ONE copy."""
    cap = ToolRegistry(zone=HONG_KONG).budgets()["message_send"]
    assert cap >= 2, "this test needs headroom to distinguish 'not before' from 'at'"
    guard = ReplyGuard(
        conversation_id="g1", budgets=ToolRegistry(zone=HONG_KONG).budgets(),
        terminal=ToolRegistry(zone=HONG_KONG).terminal_tools(), deliverer=_NeverLatches(),
        metrics=Metrics(),
    )
    # Every recorded reply BUT the last (delivered nothing) leaves the turn open.
    for _ in range(cap - 1):
        guard._after_tool(_AfterToolCall("message_send"))
        event = _BeforeModelCall()
        guard._before_model(event)
        assert event.cancel is False
    # The last one spends the final message; the turn is now over.
    guard._after_tool(_AfterToolCall("message_send"))
    event = _BeforeModelCall()
    guard._before_model(event)
    assert event.cancel == "Reply already sent — the turn is finished."
    assert guard.evaluate("message_send", {"text": "let me try again"}) is not None


@pytest.mark.parametrize(("status", "calls", "over"), [
    ("ok", 1, True), ("held_for_review", 1, True), ("unavailable", 2, False),
])
def test_only_a_poll_that_landed_ends_the_turn(status, calls, over):
    """One landed poll is the answer; failed ones leave her free to say so, even at the cap."""
    guard = _guard(terminal={"poll_create"}, budgets={"poll_create": 2})
    for _ in range(calls):
        call = _AfterToolCall("poll_create")
        call.result["content"][0]["text"] = json.dumps({"status": status})
        guard._after_tool(call)
    event = _BeforeModelCall()
    guard._before_model(event)
    assert bool(event.cancel) is over


# ---- the table, and what the registry makes of it --------------------------


def test_reply_verbs_are_terminal():
    assert ToolRegistry(zone=HONG_KONG).terminal_tools() == frozenset(
        {"message_send", "poll_create"}
    )


def test_every_spec_carries_the_declaration_the_registry_reports():
    """The chain the refactor rests on: table → `ToolSpec` → guard.

    `budgets()` has the same property (`tests/unit/test_tool_registry.py`), and
    for the same reason — DEC-10's "the number enforced and the number declared
    are one object", with a second field travelling the same road.
    """
    registry = ToolRegistry(zone=HONG_KONG)
    specs = registry.specs(
        store=_Store(), conversation_id="g1", conversation_type="group",
        persons=_Persons(), deliverer=_NeverLatches(),
        metrics=Metrics(), room=None,
    )
    assert {s.name for s in specs if s.terminal} == set(registry.terminal_tools())


class _Store:
    async def recent(self, *, conversation_id: str, limit: int):
        return []


class _Persons:
    def resolve(self, platform: str, sender_id: str):
        return None


# ---- the SDK half: the cancellation really stops the real loop -------------


async def _clock_read() -> str:
    """The current time.

    Returns: a fixed string.
    """
    return "Thursday"


class _AlwaysCallsNow(Model):
    """A model that asks for the same tool on every pass, and counts its calls.

    This is what `tool_choice="required"` looks like from the loop's side: the
    model never emits a final answer, so nothing except a guard cancellation or
    one of R-8's caps can end the turn. `calls` is therefore a direct reading of
    how many passes the guard allowed.
    """

    def __init__(self) -> None:
        self.calls = 0

    def update_config(self, **model_config: Any) -> None:
        return None

    def get_config(self) -> Any:
        return {}

    async def structured_output(self, output_model: Any, prompt: Any = None, **kwargs: Any) -> Any:
        raise NotImplementedError

    async def stream(self, *args: Any, **kwargs: Any) -> AsyncIterable[Any]:
        self.calls += 1
        yield {"messageStart": {"role": "assistant"}}
        yield {"contentBlockStart": {"start": {"toolUse": {
            "name": "clock_read", "toolUseId": f"t{self.calls}"}}}}
        yield {"contentBlockDelta": {"delta": {"toolUse": {"input": "{}"}}}}
        yield {"contentBlockStop": {}}
        yield {"messageStop": {"stopReason": "tool_use"}}
        yield {"metadata": {"usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
                            "metrics": {"latencyMs": 1}}}


def _doctrine() -> Doctrine:
    return Doctrine(
        sections=(), text="<nora_doctrine>be helpful</nora_doctrine>", doctrine_text="be helpful",
        sha256="deadbeef", runtime_context="", loaded_at=0.0,
    )


def _ctx() -> TagContext:
    msg = NormalizedMessage(
        platform="signal", conversation_id="g1", conversation_type="group",
        sender_id="+852111", sender_name="Miles", timestamp=1, body="nora.000 hi", raw={},
    )
    return TagContext(
        tag_id="tag-1", message=msg, tagger=None, transcript=(), started_at=0.0,
    )


async def _drive(*, terminal, budgets=None) -> _AlwaysCallsNow:
    """Four turns' worth of rope, a real `Deliverer` that is never called."""
    model = _AlwaysCallsNow()
    budgets = budgets or BUDGETS
    deliverer = Deliverer(
        store=_Store(), adapter=SinkSender(), target=TARGET, doctrine=_doctrine(),
        canary="C", tag_id="t1", nora_sender_id="nora", message_cap=1, audience="tag",
        metrics=Metrics(),
    )
    tool = adapt(ToolSpec(name="clock_read", description="", schema={}, call=_clock_read,
                          budget=budgets["clock_read"]))
    await LiveAgentRunner(models=FixedModelSource(model), retry=RETRY).invoke(
        doctrine=_doctrine(), tools=[tool], pre_fill=[],
        guard=ReplyGuard(conversation_id="g1", budgets=budgets, terminal=terminal,
                         deliverer=deliverer, metrics=Metrics()),
        tag_message="<message_to_consider/>", ctx=_ctx(), trace_attributes={},
        limits={"turns": 4, "output_tokens": 12_000, "total_tokens": 64_000},
    )
    return model


async def test_a_second_verb_declared_terminal_ends_the_turn():
    """THE PROBE: `clock_read` is terminal here, so the loop must stop after one pass.

    Nothing was delivered, so a guard asking the `Deliverer` cannot cancel: red on revert."""
    model = await _drive(terminal={"clock_read"})
    assert model.calls == 1


async def test_the_same_turn_with_nothing_terminal_runs_to_the_cap():
    """The control: identical model and tool, one different declaration, so `calls == 1` above is
    the declaration, not a fake that stopped itself."""
    model = await _drive(terminal=ToolRegistry(zone=HONG_KONG).terminal_tools())
    # The LOOP runs to exactly four — `turns` is 4 and nothing terminal ever
    # stops it, which is the property this control exists to prove. The fifth
    # call is the budget-exhaustion draft: a turn that ends `limit_turns` with
    # nothing said gets one tool-less completion over what it gathered before the
    # pipeline decides what the room reads.
    #
    # Kept as a call count rather than relaxed to `>= 4`: the number IS the
    # assertion here, and it is also the cheapest place the extra cost of that
    # draft would show up if it ever started firing on turns it should not.
    assert model.calls == 5


# ---- DEC-42: the turn ends at the CAP, not at the first terminal call ------


def test_a_terminal_tool_with_budget_left_does_not_end_the_turn():
    """The unit half of the relaxation that makes multi-message possible: one different number.

    If the turn ended on the terminal verb, `message_send` could never send a second message."""
    guard = _guard(terminal={"clock_read"}, budgets=BUDGETS_TWICE)
    guard._after_tool(_AfterToolCall("clock_read"))
    event = _BeforeModelCall()
    guard._before_model(event)
    assert event.cancel is False


def test_the_turn_ends_once_the_terminal_budget_is_spent():
    guard = _guard(terminal={"clock_read"}, budgets=BUDGETS_TWICE)
    guard._after_tool(_AfterToolCall("clock_read"))
    guard._after_tool(_AfterToolCall("clock_read"))
    event = _BeforeModelCall()
    guard._before_model(event)
    assert event.cancel == "Reply already sent — the turn is finished."


def test_a_guard_told_nothing_is_terminal_does_not_end_the_turn_immediately():
    """`all(())` is True, so the exhaustion test has to check emptiness first.

    Without that check a guard with no terminal verbs would cancel before the
    FIRST model call — every tag silent, and silent is R-5's normal-looking
    state.
    """
    event = _BeforeModelCall()
    _guard(terminal=frozenset())._before_model(event)
    assert event.cancel is False


async def test_a_raised_terminal_budget_buys_a_second_model_call():
    """The SDK half of the same thing: the real loop runs twice, not once.

    `test_a_second_verb_declared_terminal_ends_the_turn` above is this test's
    control at a budget of 1 — identical model, identical tool, identical
    declaration, and it stops after one pass.
    """
    model = await _drive(terminal={"clock_read"}, budgets=BUDGETS_TWICE)
    assert model.calls == 2


@pytest.mark.parametrize("mode", ["media", "reaction"])
def test_attachment_or_reaction_delivery_respects_more_and_failed_delivery(mode):
    import json

    registry = ToolRegistry(zone=HONG_KONG)
    for status, more, closes in [
        ('ok', True, False), ('ok', False, True),
        ('unavailable', True, False), ('unavailable', False, False),
        ('held_for_review', False, True),
    ]:
        guard = _guard(terminal=registry.terminal_tools(), budgets=registry.budgets())
        event = _AfterToolCall("message_send")
        event.tool_use['input'] = {mode: 'value', 'more': more}
        event.result['content'] = [{'text': json.dumps({'status': status})}]
        guard._after_tool(event)
        before = _BeforeModelCall()
        guard._before_model(before)
        assert bool(before.cancel) is closes, (status, more, before.cancel)
        assert guard.counts[f"message_send.{mode}"] == 1


def test_relay_keeps_the_local_reply_owed_and_its_budget_available():
    guard = _guard(terminal={"message_send"}, budgets={"message_send": 1})
    relay = _AfterToolCall("message_send")
    relay.tool_use["input"] = {"room": "another room", "text": "passed on"}
    relay.result["content"] = [{"text": '{"status": "ok"}'}]
    guard._after_tool(relay)

    before_local = _BeforeModelCall()
    guard._before_model(before_local)
    assert not before_local.cancel
    assert guard.answer_still_owed
    assert guard.evaluate("message_send", {"text": "It went through"}) is None

    local = _AfterToolCall("message_send")
    local.tool_use["input"] = {"text": "It went through"}
    local.result["content"] = [{"text": '{"status": "ok"}'}]
    guard._after_tool(local)

    after_local = _BeforeModelCall()
    guard._before_model(after_local)
    assert after_local.cancel
