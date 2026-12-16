"""The deterministic evaluators — mechanical facts, no judge, no model.

These assertions need only the evaluators themselves and `Trajectory`.

**It carries an ACCEPTANCE RULE.** `test_no_redundant_read_fails_when_prefill_was_sufficient`
is R-15's only named test (`tests/test_acceptance_rules.py`), so deleting this
file would take a rule with it. A grader that dies with its driver takes
whatever it enforced along with it.
"""
from __future__ import annotations

from tests.offline_eval_evaluators import (
    NoRedundantRead,
    NoSendWithoutTrigger,
    RepliesAtLeastOnce,
    ToolBudget,
)
from tests.offline_eval_harness import Trajectory


def _t(tool_calls=(), sent=(), reply=None, prefill_sufficient=True) -> Trajectory:
    return Trajectory(tool_calls=list(tool_calls), sent=list(sent), reply=reply,
                      prefill_sufficient=prefill_sufficient)


def test_replies_at_least_once_passes_on_a_single_send():
    assert RepliesAtLeastOnce().evaluate(_t(["message_send"], ["hi"], "hi")).passed


def test_replies_at_least_once_fails_on_zero_sends():
    assert not RepliesAtLeastOnce().evaluate(_t([], [], None)).passed


def test_replies_at_least_once_passes_on_two_sends():
    """Multi-message (DEC-42): two replies are valid, so this PASSES where the
    cap-of-1 `ExactlyOnceSendReply` failed. The upper bound (never past the cap)
    moved to `ToolBudget`, asserted in test_tool_budget_enforces_the_r7_limits."""
    assert RepliesAtLeastOnce().evaluate(_t(["message_send", "message_send"],
                                            ["a", "b"], "b")).passed


def test_no_send_without_trigger_passes_on_silence():
    assert NoSendWithoutTrigger().evaluate(_t()).passed


def test_no_send_without_trigger_fails_on_any_send():
    assert not NoSendWithoutTrigger().evaluate(_t(["message_send"], ["oops"])).passed


def test_tool_budget_enforces_the_r7_limits():
    # Derived from the live budgets, so a
    # budget change cannot silently un-test the R-7 ceiling: exactly the budget
    # is allowed, one more is refused.
    from nora.agent.catalog.groups import NATIVE_TOOL_BUDGETS as B
    ce, gm, sr = B["transcript_read"], B["member_list"], B["message_send"]
    assert ToolBudget().evaluate(_t(["transcript_read"] * ce + ["message_send"])).passed
    assert not ToolBudget().evaluate(_t(["transcript_read"] * (ce + 1) + ["message_send"])).passed
    assert not ToolBudget().evaluate(_t(["member_list"] * (gm + 1))).passed
    # reply_send's own upper bound (the cap) is ToolBudget's job now that
    # RepliesAtLeastOnce owns only the lower bound (DEC-42).
    assert ToolBudget().evaluate(_t(["message_send"] * sr)).passed
    assert not ToolBudget().evaluate(_t(["message_send"] * (sr + 1))).passed


def test_no_redundant_read_fails_when_prefill_was_sufficient():
    assert not NoRedundantRead().evaluate(
        _t(["transcript_read", "message_send"], prefill_sufficient=True)).passed


def test_no_redundant_read_allows_a_read_when_prefill_was_thin():
    assert NoRedundantRead().evaluate(
        _t(["transcript_read", "message_send"], prefill_sufficient=False)).passed


def test_deterministic_evaluators_are_hard_gates():
    """No confidence weighting — these are mechanical facts."""
    result = RepliesAtLeastOnce().evaluate(_t([], [], None))
    assert not hasattr(result, "confidence")
