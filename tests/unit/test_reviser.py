"""The reviser: which claims are asked about together, what is kept, and what is left alone."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from types import SimpleNamespace

from nora.domain.written_language import AS_WRITTEN
from nora.memory.app.reviser import (
    BATCH,
    INSTRUCTION,
    ClaimToRevise,
    RevisionReport,
    batches,
    render_revision,
    revise_batch,
    revise_claims,
)
from nora.memory.domain.claim_parts import ClaimParts
from tests.builders import HONG_KONG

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
        return SimpleNamespace(content=content, finish_reason=finish, input_tokens=None,
                               output_tokens=None)


def _claim(n: int, audience=ROOM, part="fact", unit="u") -> ClaimToRevise:
    return ClaimToRevise(unit, f"claim-{n}", part, f"Generated note {n}", audience)


def _said(*entries: dict) -> str:
    return "```json\n" + json.dumps({"claims": list(entries)}) + "\n```"


async def _run(claims, model, *, screen=lambda _: None, language="en"):
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    async def spoken(_unit: str, _room: str | None) -> str:
        return language

    return await revise_claims(claims, model, screen, language=spoken, per_minute=12, limit=100,
                               sleep=sleep, zone=HONG_KONG), waits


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


async def test_what_comes_back_in_the_wrong_language_is_asked_for_once_more_by_itself():
    whole = _said({"n": 1, "title": "Saturday dinner", "summary": "No table yet."},
                  {"n": 2, "title": "Sample Game", "summary": "大家在玩。"},
                  {"n": 3, "title": "Meeting", "summary": "It is on Friday."})
    replies = (whole, _said({"n": 1, "title": "星期六晚飯", "summary": "未訂位。"}),
               _said({"n": 1, "title": "Meeting", "summary": "Friday.", "attribute": "status",
                      "value": "Friday"}))
    claims, model = _Claims(*map(_claim, (1, 2, 3))), _Model(*replies)
    report, _ = await _run(claims, model, language="yue-Hant-HK")
    assert claims.stored == {
        "claim-1": ClaimParts("星期六晚飯", "未訂位。"),
        "claim-2": ClaimParts("Sample Game", "大家在玩。"),
        "claim-3": ClaimParts(attribute="status", value="Friday")}
    assert (report.calls, report.filled, report.left) == (3, 3, 0)
    assert all('language="yue-Hant-HK"' in prompt for prompt in model.prompts)
    claims = _Claims(*map(_claim, (1, 2, 3)))
    assert (await _run(claims, _Model(whole)))[0].calls == 1


async def test_a_claim_whose_second_call_fails_stays_due():
    claims = _Claims(_claim(1), _claim(2))
    wrong = _said({"n": 1, "title": "Dinner", "summary": "No table yet."},
                  {"n": 2, "title": "Dinner", "summary": "No table yet."})
    report, model = RevisionReport(applied=True), _Model(wrong, TimeoutError())
    assert not await revise_batch(
        claims, model, lambda _: None, claims.claims, report, language="zh-Hant", zone=HONG_KONG)
    assert (claims.stored, report.calls, report.failed_calls) == ({}, 3, 2)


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


class _Slow(_Model):
    """Holds every call until so many are under way, and counts its own tokens."""

    def __init__(self, together: int) -> None:
        super().__init__(_said({"n": 1, "title": "Release 8.0.3"}))
        self.under_way, self.most, self.gate = 0, 0, asyncio.Event()
        self.together = together

    async def complete(self, *, system: str, prompt: str) -> SimpleNamespace:
        self.under_way += 1
        self.most = max(self.most, self.under_way)
        if self.under_way == self.together:
            self.gate.set()
        await asyncio.wait_for(self.gate.wait(), 5)
        self.under_way -= 1
        answer = await super().complete(system=system, prompt=prompt)
        answer.input_tokens, answer.output_tokens = 100, 7
        return answer


async def test_no_more_calls_than_allowed_are_under_way_and_each_claim_is_asked_about_once():
    claims = _Claims(*(_claim(n, (n,)) for n in range(9)))
    model, waits = _Slow(4), []

    async def spoken(_unit: str, _room: str | None) -> str:
        return "en"

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    report = await revise_claims(
        claims, model, lambda _: None, language=spoken, per_minute=60, limit=100, parallel=4,
        sleep=sleep, zone=HONG_KONG)
    assert (model.most, len(model.prompts), len(claims.stored)) == (4, 9, 9)
    assert (report.input_tokens, report.output_tokens, report.estimated) == (900, 63, False)
    assert set(waits) == {1.0} and "900 tokens in and 63 out" in "\n".join(render_revision(report))


async def test_a_run_that_is_cut_short_goes_on_with_what_is_left():
    claims = _Claims(*(_claim(n, (n,)) for n in range(5)))
    first = _Model(_said({"n": 1, "title": "Told"}), ConnectionError("generated"))
    report, _ = await _run(claims, first)
    assert (report.stopped, len(claims.stored)) == (True, 1)
    second = _Model(_said({"n": 1, "title": "Told"}))
    report, _ = await _run(claims, second)
    assert (report.found, len(second.prompts), len(claims.stored)) == (4, 4, 5)


async def test_each_place_is_asked_for_its_own_language_and_an_unnamed_one_is_the_notes_own():
    group, direct = _claim(1), replace(_claim(2, DIRECT), room="signal:direct")
    model = _Model(_said({"n": 1, "title": "Told"}), _said({"n": 1, "title": "Told"}))

    async def spoken(_unit: str, room: str | None) -> str:
        return "en" if room else AS_WRITTEN

    async def sleep(_seconds: float) -> None: ...

    await revise_claims(_Claims(group, direct), model, lambda _: None, language=spoken,
                        per_minute=60, limit=9, sleep=sleep, zone=HONG_KONG)
    assert ['language="the one each note is in"' in p for p in model.prompts] == [True, False]
    assert 'language="en"' in model.prompts[1]
