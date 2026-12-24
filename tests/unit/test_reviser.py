"""The reviser: which claims are asked about together, what is kept, and what is left alone."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from types import SimpleNamespace

from nora.memory.app.reviser import (
    BATCH,
    INSTRUCTION,
    ClaimToRevise,
    batches,
    render_revision,
    revise_claims,
)
from nora.memory.domain.claim_parts import ClaimParts

ROOM, DIRECT = ("external", "room"), ("external", "direct")


class _Claims:
    def __init__(self, *claims: ClaimToRevise) -> None:
        self.claims, self.stored = claims, {}

    async def to_revise(self, limit: int) -> Sequence[ClaimToRevise]:
        return [c for c in self.claims if c.id not in self.stored][:limit]

    async def fill(self, unit: str, looked_at: Mapping[str, ClaimParts]) -> int:
        self.stored.update(looked_at)
        return sum(not parts.empty for parts in looked_at.values())


class _Model:
    """Answers each prompt with the next reply, the last one again and again."""

    def __init__(self, *replies: object) -> None:
        self.replies, self.prompts = list(replies), []

    async def complete(self, *, system: str, prompt: str) -> SimpleNamespace:
        assert system == INSTRUCTION
        self.prompts.append(prompt)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        content, finish = reply if isinstance(reply, tuple) else (reply, "stop")
        return SimpleNamespace(content=content, finish_reason=finish)


def _claim(n: int, audience=ROOM, part="fact", unit="u") -> ClaimToRevise:
    return ClaimToRevise(unit, f"claim-{n}", part, f"Generated note {n}", audience)


def _said(*entries: dict) -> str:
    return "```json\n" + json.dumps({"claims": list(entries)}) + "\n```"


async def _run(claims, model, *, screen=lambda _: None):
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    return await revise_claims(claims, model, screen, per_minute=12, limit=100, sleep=sleep), waits


def test_claims_different_people_may_read_are_never_asked_about_together():
    found = batches([_claim(1), _claim(2, DIRECT), _claim(3), _claim(4, unit="other")])
    assert [[c.id for c in batch] for batch in found] == [
        ["claim-1", "claim-3"], ["claim-2"], ["claim-4"]]
    assert [len(b) for b in batches(_claim(n) for n in range(BATCH + 1))] == [BATCH, 1]


async def test_a_dry_run_asks_and_writes_nothing_and_tells_only_counts():
    claims = _Claims(_claim(1), _claim(2, DIRECT, "situation"))
    report, _ = await _run(claims, None)
    text = "\n".join(render_revision(report))
    assert (report.found, report.calls, claims.stored) == (2, 2, {})
    assert "2 (1 fact, 1 situation)" in text and "Generated note" not in text


async def test_each_claim_gets_its_own_parts_and_the_calls_are_spaced():
    claims = _Claims(_claim(1), _claim(2, part="trait"), _claim(3, DIRECT))
    model = _Model(
        _said({"n": 2, "title": "Early riser"},
              {"n": 1, "title": "Release 8.0.3", "summary": "Built.", "attribute": "status",
               "value": "Built"},
              {"n": 9, "title": "Nobody's"}, {"n": True, "title": "Not a number"}),
        _said())
    report, waits = await _run(claims, model)
    assert claims.stored == {
        "claim-1": ClaimParts("Release 8.0.3", "Built.", "status", "Built"),
        "claim-2": ClaimParts("Early riser"), "claim-3": ClaimParts()}
    assert (report.filled, report.left, report.failed_calls, waits) == (2, 1, 0, [5.0])


async def test_an_answer_nobody_can_read_is_asked_for_claim_by_claim():
    claims = _Claims(_claim(1), _claim(2))
    whole = _said({"n": 1, "title": "Named"})
    report, _ = await _run(claims, _Model((whole, "length"), whole, "no object"))
    assert claims.stored == {"claim-1": ClaimParts("Named"), "claim-2": ClaimParts()}
    assert (report.calls, report.filled, report.left) == (3, 1, 1)


async def test_a_call_that_failed_leaves_its_claims_due_and_a_second_run_goes_on():
    claims = _Claims(_claim(1), _claim(2, DIRECT))
    whole = _said({"n": 1, "title": "Named"})
    first, _ = await _run(claims, _Model(TimeoutError(), whole))
    assert (list(claims.stored), first.failed_calls) == (["claim-2"], 1)
    second, _ = await _run(claims, _Model(whole))
    assert (sorted(claims.stored), second.calls) == (["claim-1", "claim-2"], 1)


async def test_a_run_ends_when_nothing_answers():
    claims = _Claims(*(_claim(n, ("external", n)) for n in range(5)))
    report, _ = await _run(claims, _Model(TimeoutError()))
    assert (report.calls, report.failed_calls, report.stopped) == (3, 3, True)


async def test_what_the_screen_refuses_is_not_stored():
    claims = _Claims(_claim(1), _claim(2))
    said = _said({"n": 1, "title": "secret", "summary": "Fine."},
                 {"n": 2, "title": "Home", "attribute": "home", "value": "secret"})
    await _run(claims, _Model(said), screen=lambda text: "x" if text == "secret" else None)
    assert claims.stored == {"claim-1": ClaimParts(None, "Fine."), "claim-2": ClaimParts("Home")}
