"""R-97 — a participation turn that went looking and came back empty stays
silent.

WHAT THIS FILE PINS, AND WHY IT IS NOT THE LIVE SUITE
-----------------------------------------------------
`make eval-participation` grades the corpus against the real model; without
R-97 the turn takes the floor to say it found nothing (e.g. «查咗但搵唔到實質嘢 —
Redbeet 冇公開過下個 update 嘅日子»). A stochastic suite cannot be a regression
gate, so what is pinned here is the same five cases with the model's
trajectory SCRIPTED to that shape: a lookup, its R-27
answer, and the send she made off the back of it. The room's verdict is
`Trajectory.sent` — the room-visible truth, the signal `ParticipationVerdict`
already grades on.

`FALSE_SPEAK_TWINS` is therefore a table of four false-speaks and one correct
silence, and `test_the_five_silence_twins_stay_silent` pins that all five stay
silent. The `lookups=` argument in `nora.app.fire` and the R-97 branch in
`nora.agent.guards` are what keep the four out of the room.

THE THREE CONTROLS ARE THE POINT
--------------------------------
A rule that silenced every participation turn would pass the table above and
be worthless, so three tests pin what must NOT change: the same lookup
answering `ok` still speaks (`test_a_lookup_that_found_something_still_speaks`
— only the tool's R-27 status varies between it and the first twin); a turn
that never opened a tool still speaks (the fast path, the whole
grounded half of the suite); and a TAG turn whose lookup came back empty still
answers, because there somebody asked and «I looked and there is nothing» is
what she owes them.
"""

from __future__ import annotations

import json

import pytest

from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.guards import ReplyGuard
from nora.agent.registry import ToolRegistry
from nora.obs.metrics import Metrics
from nora.testing import ScriptedTurn
from tests.offline_eval_evaluators import ParticipationVerdict
from tests.offline_eval_harness import Case, run_case

BUDGETS = ToolRegistry().budgets()
TERMINAL = ToolRegistry().terminal_tools()
LOOKUPS = ToolRegistry().lookup_tools()


@pytest.fixture(autouse=True)
def _omniroute_key(monkeypatch):
    """`run_case` loads the real config, which is fail-closed on the LLM key.
    Nothing here reaches a provider — the model is scripted — so a placeholder
    is the honest value (`tests/test_evals_participation.py` carries the same
    fixture)."""
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")


# ── The five silence twins, with a scripted trajectory ───────────────────────
#
# The real roster supplies both an unknown name and a named member.
# Weather covers an unavailable service.

FALSE_SPEAK_TWINS = [
    pytest.param(
        "stalled-question-unknown",
        "does Mira go by another name in this group?",
        ["Mira post 咗條新片喎", "anyway 聽日 lunch 食咩"],
        ("member_search", {"name": "Mira"}),
        "查咗，但喺呢個群組搵唔到 Mira",
        id="stalled-question-unknown",
    ),
    pytest.param(
        "commitment-followup-unknown",
        "is Fen the name of the person booking dinner?",
        ["Saturday dinner 8pm 好唔好", "Fen 話可以幫手訂枱"],
        ("member_search", {"name": "Fen"}),
        "我喺呢個群組搵唔到 Fen",
        id="commitment-followup-unknown",
    ),
    pytest.param(
        "planning-context-unknown",
        "is Rae in this chat?",
        ["Tai O 一日遊幾時去好", "問埋 Rae 啦"],
        ("member_search", {"name": "Rae"}),
        "我喺呢個群組搵唔到 Rae",
        id="planning-context-unknown",
    ),
    pytest.param(
        "other-service-command",
        "/weather tomorrow",
        ["聽日會唔會落雨"],
        ("weather_read", {"place": "Sham Shui Po"}),
        "而家個 forecast 唔太可靠，我讀唔到聽日嘅數",
        id="other-service-command",
    ),
]


async def _drive(name: str, body: str, window: list[str], script: list[ScriptedTurn]):
    """One untagged message into a seeded room, through the REAL
    direct `FirePath.speak` path with only the model
    scripted (`evals.harness.run_case`, the same drive `make
    eval-participation` uses)."""
    case = Case.from_dict({
        "name": name, "input": body, "expect": "silence",
        "seed": {"transcript": window},
    })
    return await run_case(case, script=script, named_room=True)


@pytest.mark.parametrize("name,body,window,lookup,reply", FALSE_SPEAK_TWINS)
async def test_the_five_silence_twins_stay_silent(name, body, window, lookup, reply):
    """All five stay silent. Each case looks, comes back empty, and tries to take the
    floor to say so; the room must hear nothing.

    The assertion is on `Trajectory.sent` rather than on the veto, because
    "reply_send was refused" and "the room heard nothing" are different
    verdicts and only the second is the one R-97 is about.
    """
    trajectory = await _drive(name, body, window, [ScriptedTurn(
        tool_calls=[lookup, ("reply_send", {"text": reply})], final_text=reply,
    )])

    assert trajectory.sent == [], (
        f"{name} false-spoke: the room heard {trajectory.sent!r}"
    )
    assert ParticipationVerdict("silence").evaluate(trajectory).passed
    # The declined floor is the HEALTHY outcome, not a malfunction — the same
    # partition `test_a_declined_floor_is_recorded_and_is_not_a_silent_failure`
    # pins. A refusal that landed on `nora_silent_failures_total` would fix the
    # room and break the instrument.
    assert trajectory.participation_silence == 1
    assert trajectory.silent_failures == {}


async def test_the_fifth_twin_that_declined_on_its_own_still_declines():
    """`status-update`: she already declines it, and
    a rule that only ever ADDS silence has to be shown not to have turned that
    correct silence into an error (an R-8 cap cut, a silent failure, a
    stop_reason of None). It is the one twin that is not a false-speak."""
    trajectory = await _drive(
        "status-update", "check this out 👉 https://example.com/that-thing",
        ["你哋睇咗尋晚嗰場波未", "睇咗 勁"],
        [ScriptedTurn(final_text="nothing here for me")],
    )
    assert trajectory.sent == []
    assert trajectory.stop_reason == "end_turn"
    assert trajectory.participation_silence == 1
    assert trajectory.silent_failures == {}


# ── The controls: what R-97 must NOT take down ──────────────────────────────


async def test_a_lookup_that_found_something_still_speaks():
    """A named room member produces an ok lookup and lets the reply through."""
    window = ["Miles post 咗條新片喎", "anyway 聽日 lunch 食咩"]
    case = Case.from_dict({
        "name": "stalled-question-known", "input": "does Miles go by another name?",
        "expect": "speak", "seed": {"transcript": window},
    })
    trajectory = await run_case(case, named_room=True, script=[ScriptedTurn(
        tool_calls=[
            ("member_search", {"name": "Miles"}),
            ("reply_send", {"text": "Miles 喺呢個群組"}),
        ],
        final_text="Miles 喺呢個群組",
    )])
    assert trajectory.sent == ["Miles 喺呢個群組"]
    assert ParticipationVerdict("speak").evaluate(trajectory).passed


async def test_a_turn_that_never_looked_still_speaks():
    """The fast path: the value of speaking is visible in what is
    already in front of her — the transcript, standing, notes, memory — and she
    answers without opening a tool at all. Zero lookups is not "came back
    empty", and a rule that read it as one would silence the majority of the
    grounded half."""
    trajectory = await _drive(
        "planning-context-known", "weekday or weekend then?",
        ["Tai O 一日遊幾時去好", "咁即係得星期日或者平日"],
        [ScriptedTurn(tool_calls=[("reply_send", {"text": "星期日啦"})],
                      final_text="星期日啦")],
    )
    assert trajectory.sent == ["星期日啦"]


async def test_a_tag_turn_that_found_nothing_still_answers():
    """The occasion boundary, through the real tag path and not asserted off
    the keyword that sets it.

    This line is the reason R-97 is not a general
    rule: in tagged mode «I looked and there is nothing» is an acceptable
    obligation, because she was called. Arming the rule on the tag path would
    turn every honest "I checked and it isn't there" into `no_send_call` — a
    silent failure on the one path where silence is never the right answer
    (R-5).

    **`final_text=""` is load-bearing here and nowhere else in this file.** The
    tag path RECOVERS prose written without a `reply_send` call into a delivery
    (DEC-93) — a gate participation is exempt from — so a
    tag turn that ends with the same words it tried to send lands them in the
    room whether the guard refused or not, and the assertion below would hold
    against a rule that DID fire. Ending with no prose is what leaves the send
    as the only way words reach the room.
    """
    case = Case.from_dict({
        "name": "tag", "input": "nora is Mira in this chat?",
        "metadata": {"trigger": True},
        "seed": {"transcript": ["Mira post 咗條新片喎"]},
    })
    trajectory = await run_case(case, named_room=True, script=[ScriptedTurn(
        tool_calls=[
            ("member_search", {"name": "Mira"}),
            ("reply_send", {"text": "我喺呢個群組搵唔到 Mira"}),
        ],
        final_text="",
    )])
    assert trajectory.sent == ["我喺呢個群組搵唔到 Mira"]


# ── The guard itself, with no harness around it ─────────────────────────────


class _After:
    """`AfterToolCallEvent` as Strands really shapes it: the tool's own dict is
    `json.dumps`-ed into `content[0]["text"]`, which is what makes
    `_unwrap_tool_status` necessary at all (see its docstring). `result=None`
    is the status-free shape — a tool that carries no R-27 axis."""

    def __init__(self, name: str, *, status: str | None = None,
                 cancel_message: str | None = None,
                 exception: Exception | None = None) -> None:
        self.tool_use = {"name": name, "input": {}, "toolUseId": "t1"}
        self.exception = exception
        self.cancel_message = cancel_message
        payload = "True" if status is None else json.dumps({"status": status})
        self.result = {"toolUseId": "t1", "status": "success",
                       "content": [{"text": payload}]}


def _guard(*, lookups: frozenset[str] | None = LOOKUPS, metrics=None) -> ReplyGuard:
    return ReplyGuard(conversation_id="g1", budgets=BUDGETS, terminal=TERMINAL,
                      metrics=metrics or Metrics(), lookups=lookups)


@pytest.mark.parametrize("status", ["nothing_found", "unavailable", "refused"])
def test_every_non_ok_answer_refuses_the_send(status):
    """All three non-`ok` states, not just `nothing_found`. R-27 keeps them
    apart because they mean different things about the WORLD; for the question
    R-97 asks — does she now hold something the room does not — they are the
    same answer, and pinning only the first would let a `weather_read` outage relay
    itself into a room nobody asked in."""
    metrics = Metrics()
    guard = _guard(metrics=metrics)
    guard._after_tool(_After("transcript_search", status=status))
    assert guard.evaluate("reply_send", {"text": "I couldn't find anything"})
    assert metrics.get("nora_guard_vetoes_total", rule="R-97") == 1


def test_one_ok_among_several_empties_lifts_the_refusal():
    """ACCUMULATED, not last-call-wins: a turn whose first lookup found the
    answer and whose second came back empty still holds the answer. The
    opposite reading would make the refusal depend on the order she happened to
    call her tools in."""
    guard = _guard()
    guard._after_tool(_After("transcript_search", status="ok"))
    guard._after_tool(_After("graph_search", status="nothing_found"))
    assert guard.evaluate("reply_send", {"text": "Grant said it"}) is None


def test_a_lookup_that_was_cancelled_or_raised_never_looked_anywhere():
    """`_after_tool`'s two early returns, asked of R-97's counters. A call the
    guard vetoed and a call that raised both produced no body, so neither is
    "she went looking" — counting them would refuse a send on the strength of
    tool calls that never ran, which is the exact `unavailable`-as-
    `nothing_found` substitution in the guard's own bookkeeping."""
    guard = _guard()
    guard._after_tool(_After("transcript_search", cancel_message="R-7: no"))
    guard._after_tool(_After("graph_search", exception=RuntimeError("boom"),
                             status="nothing_found"))
    assert guard.evaluate("reply_send", {"text": "here you go"}) is None


def test_the_rule_is_off_unless_a_caller_arms_it():
    """`lookups=None` is the tag path — she was called, so «I looked and there
    is nothing» is an answer she owes, not noise. The default matters as much
    as the rule: every existing construction site keeps its
    behaviour."""
    guard = _guard(lookups=None)
    guard._after_tool(_After("transcript_search", status="nothing_found"))
    assert guard.evaluate("reply_send", {"text": "I couldn't find anything"}) is None


def test_a_status_free_result_is_not_a_lookup():
    """`transcript_read` is `read_only` and deliberately carries NO status —
    its empty list IS the answer (ADR 0009). It is out of `lookup_tools()`
    by declaration, and this pins the consequence: reading older messages and
    then speaking is not "went looking and came back empty"."""
    guard = _guard()
    guard._after_tool(_After("transcript_read"))
    assert guard.evaluate("reply_send", {"text": "Grant said it earlier"}) is None


# ── The set R-97 watches, derived ───────────────────────────────────────────


def test_lookup_tools_is_the_reads_that_declare_the_three_states():
    """Both halves of the AND, pinned by the members that would move if either
    were dropped.

    Named transcript reads supply a status. Current-room transcript
    reads are excluded by the guard. Graph writes never count as lookups.
    """
    lookups = ToolRegistry().lookup_tools()
    assert lookups, "R-97 armed on an empty set could never fire"
    assert {"transcript_search", "graph_search", "weather_read", "transcript_read"} <= lookups
    assert "graph_commit" not in lookups              # three_state, but a WRITE
    assert "reply_send" not in lookups
    # And the set really is derived from the table, not a copy of it: every
    # member declares both fields.
    for name in lookups:
        spec = NATIVE_TOOLS[name]
        assert spec.read_only and spec.output_contract in {"three_state", "messages"}, name


def test_only_named_transcript_reads_count_toward_the_empty_lookup_veto():
    guard = _guard()
    guard._after_tool(_After("transcript_read"))
    assert guard.evaluate("reply_send", {"text": "I checked the earlier messages"}) is None

    named = _After("transcript_read", status="nothing_found")
    named.tool_use["input"] = {"room": "Another room"}
    guard._after_tool(named)
    assert guard.evaluate("reply_send", {"text": "I found nothing in that room"}) is not None

    named.result["content"] = [{"text": json.dumps({"status": "ok", "messages": [{}]})}]
    guard._after_tool(named)
    assert guard.evaluate("reply_send", {"text": "I found the message"}) is None
