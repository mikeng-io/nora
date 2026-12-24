"""Naming the claims that were stored without a name: what is asked together, and what is kept."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from types import SimpleNamespace

from nora.memory.app.claim_naming import (
    BATCH,
    INSTRUCTION,
    UnnamedClaim,
    batches,
    name_claims,
    render_naming,
)
from nora.memory.domain.claim_label import ClaimLabel

ROOM, DIRECT = ("external", "room"), ("external", "direct")


class _Claims:
    def __init__(self, *claims: UnnamedClaim) -> None:
        self.claims, self.stored = claims, {}

    async def unnamed(self, limit: int) -> Sequence[UnnamedClaim]:
        return [c for c in self.claims if c.id not in self.stored][:limit]

    async def name(self, unit: str, labels: Mapping[str, ClaimLabel]) -> int:
        self.stored.update(labels)
        return len(labels)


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


def _claim(n: int, audience=ROOM, part="fact", unit="u") -> UnnamedClaim:
    return UnnamedClaim(unit, f"claim-{n}", part, f"Generated note {n}", audience)


def _names(*entries: dict) -> str:
    return "```json\n" + json.dumps({"names": list(entries)}) + "\n```"


async def _run(claims, model, *, screen=lambda _: None):
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    return await name_claims(claims, model, screen, per_minute=12, limit=100, sleep=sleep), waits


def test_notes_different_people_may_read_are_never_asked_about_together():
    found = batches([_claim(1), _claim(2, DIRECT), _claim(3), _claim(4, unit="other")])
    assert [[c.id for c in batch] for batch in found] == [
        ["claim-1", "claim-3"], ["claim-2"], ["claim-4"]]
    assert [len(b) for b in batches(_claim(n) for n in range(BATCH + 1))] == [BATCH, 1]


async def test_a_dry_run_asks_and_writes_nothing_and_tells_only_counts():
    claims = _Claims(_claim(1), _claim(2, DIRECT, "situation"))
    report, _ = await _run(claims, None)
    text = "\n".join(render_naming(report))
    assert (report.found, report.calls, claims.stored) == (2, 2, {})
    assert "2 (1 fact, 1 situation)" in text and "Generated note" not in text


async def test_each_note_gets_its_own_label_and_the_calls_are_spaced():
    claims = _Claims(_claim(1), _claim(2, part="trait"), _claim(3, DIRECT))
    model = _Model(
        _names({"n": 2, "short_name": "Early riser"},
               {"n": 1, "short_name": "Bakery job", "attribute": "work", "value": "A bakery"},
               {"n": 9, "short_name": "Nobody's"}, {"n": True, "short_name": "Not a number"}),
        _names())
    report, waits = await _run(claims, model)
    assert claims.stored == {"claim-1": ClaimLabel("Bakery job", "work", "A bakery"),
                             "claim-2": ClaimLabel("Early riser")}
    assert (report.named, report.unnamed, report.failed_calls, waits) == (2, 1, 0, [5.0])


async def test_a_cut_off_answer_names_nothing_and_a_second_run_goes_on_with_the_rest():
    claims = _Claims(_claim(1), _claim(2, DIRECT))
    whole = _names({"n": 1, "short_name": "Named"})
    first, _ = await _run(claims, _Model((whole, "length"), whole))
    assert (list(claims.stored), first.failed_calls) == (["claim-2"], 1)
    second, _ = await _run(claims, _Model(whole))
    assert (sorted(claims.stored), second.calls) == (["claim-1", "claim-2"], 1)


async def test_a_run_ends_when_nothing_answers():
    claims = _Claims(*(_claim(n, ("external", n)) for n in range(5)))
    report, _ = await _run(claims, _Model(TimeoutError()))
    assert (report.calls, report.failed_calls, report.stopped) == (3, 3, True)


async def test_what_the_screen_refuses_is_not_stored():
    claims = _Claims(_claim(1), _claim(2))
    said = _names({"n": 1, "short_name": "secret"},
                  {"n": 2, "short_name": "Home", "attribute": "home", "value": "secret"})
    await _run(claims, _Model(said), screen=lambda text: "x" if text == "secret" else None)
    assert claims.stored == {"claim-2": ClaimLabel("Home")}
