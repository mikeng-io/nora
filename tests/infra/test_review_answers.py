"""What the judge is told about the grades it proposed, and which of them are stored."""

import asyncio

import pytest

from nora.memory.app.admission import AdmissionService
from nora.testing.scripted_agent import ScriptedTurn
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_review_admission import grade_rows, guess
from tests.infra.test_review_pass import _bind_review_subject, _grade, _proposed, _review
from tests.infra.test_wake_runner import WakeModel


class _AllCallsInOneTurn(WakeModel):
    async def stream(self, *args, **kwargs):
        calls = max(1, len(self._script) - 1 - self.turn)
        turns = [[event async for event in super(_AllCallsInOneTurn, self).stream(*args, **kwargs)]
                 for _ in range(calls)]
        blocks = [event for turn in turns for event in turn[1:-2]]
        for event in [turns[0][0], *blocks, *turns[0][-2:]]:
            yield event


@pytest.mark.parametrize("turns", [2, 8], ids=["at-the-turn-limit", "at-a-normal-end"])
@pytest.mark.parametrize(("second", "kept"), [
    (_grade("guess", "expired", "later"), []),
    (_grade("guess", "confirmed", "later", op="grade"), []),
    (_grade("other", "confirmed", "later"), ["refuted"]),
], ids=["refused", "unreadable", "for-another-row"])
async def test_a_judge_that_changed_its_mind_leaves_no_old_grade_behind(
    scenario, second, kept, turns,
):
    await guess(scenario)
    await _bind_review_subject(scenario, "guess")
    await scenario.item("later")
    model = WakeModel([ScriptedTurn(tool_calls=[_grade("guess", "refuted", "later"), second])])
    await _review(scenario, model, turns=turns)()

    assert [answer["status"] for answer in _proposed(model)] == (
        ["ok"] if turns == 2 else ["ok", "refused"])
    assert model.turn == min(turns, 3)
    assert [row.grade for row in await grade_rows(scenario)] == kept


_NONE_KEPT = "No earlier grade for this claim is kept. Send the grade again to have one stored."


@pytest.mark.parametrize("together", [True, False], ids=["one-call", "two-calls"])
@pytest.mark.parametrize("second", [
    _grade("guess", "expired", "later"), _grade("guess", "confirmed", "later", op="grade"),
], ids=["refused", "unreadable"])
async def test_the_judge_is_told_when_its_earlier_grade_is_dropped(scenario, second, together):
    await guess(scenario)
    await _bind_review_subject(scenario, "guess")
    await scenario.item("later")
    first, again = _grade("guess", "refuted", "later"), _grade("guess", "confirmed", "later")
    name, (one, two) = first[0], (call[1]["operations"] for call in (first, second))
    calls = [(name, {"operations": [*one, *two]})] if together else [first, second]
    model = WakeModel([ScriptedTurn(tool_calls=[*calls, again])])
    await _review(scenario, model, turns=8)()

    earlier, refusal, last = _proposed(model)
    kept = {"status": "ok", "note": "Kept for admission when the review ends."}
    assert refusal["status"] == "refused" and refusal["note"].endswith(_NONE_KEPT)
    if together:
        assert earlier["status"] == "refused" and earlier["note"].endswith(_NONE_KEPT)
    else:
        assert earlier == kept
    assert last == kept
    assert [row.grade for row in await grade_rows(scenario)] == ["confirmed"]


async def test_two_calls_in_one_turn_are_staged_one_after_the_other(scenario, monkeypatch):
    await guess(scenario)
    await _bind_review_subject(scenario, "guess")
    await scenario.item("later")
    check, order = AdmissionService.check_grade, []

    async def slow_when_good(self, grade, *args):
        order.append(grade.grade)
        problem = await check(self, grade, *args)
        if grade.grade == "refuted":
            await asyncio.sleep(0.2)
        return problem

    monkeypatch.setattr(AdmissionService, "check_grade", slow_when_good)
    model = _AllCallsInOneTurn([ScriptedTurn(tool_calls=[
        _grade("guess", "refuted", "later"), _grade("guess", "expired", "later"),
    ])])
    await _review(scenario, model)()

    assert order == ["refuted", "expired"]
    good, refusal = _proposed(model)
    assert good["note"] == "Kept for admission when the review ends."
    assert refusal["status"] == "refused" and refusal["note"].endswith(_NONE_KEPT)
    assert not await grade_rows(scenario)


async def test_the_judge_is_told_of_the_grade_its_call_ends_with(scenario):
    await guess(scenario)
    await _bind_review_subject(scenario, "guess")
    await scenario.item("later")
    operations = [operation for grade, op in (
        ("refuted", "create_claim"), ("refuted", "grade"), ("confirmed", "create_claim"),
    ) for operation in _grade("guess", grade, "later", op=op)[1]["operations"]]
    model = WakeModel([ScriptedTurn(tool_calls=[("graph_propose", {"operations": operations})])])
    await _review(scenario, model)()

    replaced, refusal, last = _proposed(model)
    assert replaced == {"status": "ok", "note": "Replaced by the later grade in this call."}
    assert refusal["status"] == "refused" and _NONE_KEPT not in refusal["note"]
    assert last["note"] == "Kept for admission when the review ends."
    assert [row.grade for row in await grade_rows(scenario)] == ["confirmed"]
