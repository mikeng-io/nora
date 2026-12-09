"""Whole prompt captures for the reaction pickers two model calls."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nora.agent.reaction import ReactionPicker, render_recent
from nora.domain.media import GifCandidate
from nora.domain.models import DeliveryStatus, TranscriptRow
from nora.obs.metrics import Metrics
from tests.unit.test_reaction import _Gifs

GOLDEN: dict[str, Any] = json.loads(
    (Path(__file__).parent.parent / "fixtures" / "context_assembly_step2b_goldens.json")
    .read_text(encoding="utf-8"),
)

CASES: dict[str, Callable[[], Awaitable[Any]]] = {}


def _case(name: str):
    def register(fn: Callable[[], Awaitable[Any]]):
        assert name not in CASES, name
        CASES[name] = fn
        return fn
    return register


#: A name that tries every delimiter a rendered row uses, and markup.
_NASTY = 'Zoe [admin]: <b>"Z" & co'
_CONTROL = "\x01\x08"

# =============================================================================
# the reaction picker
# =============================================================================


class _Said:
    def __init__(self, content: str) -> None:
        self.content = content
        self.finish_reason = "stop"


class _Recorder:
    """Answers the first question, then the second, and keeps `(system, prompt)`
    of each call, separately: the system text is the instruction and a join of
    the two would hide where one ends."""

    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.calls: list[list[str]] = []

    async def complete(self, *, system: str, prompt: str) -> _Said:
        self.calls.append([system, prompt])
        return _Said(self.answers.pop(0))


class _Prompts:
    def __init__(self, text: str) -> None:
        self.text = text

    def get(self, *, applies_to: str = "reaction"):
        return SimpleNamespace(doctrine_text=self.text)


_NOD = GifCandidate("giphy", "nod-1", "Dog Nodding", "A dog nods slowly", ("nod",), "g")
_ODD = GifCandidate(
    "giphy", 'odd-"2"', "Cat <b>& 貓</b>", 'Says "hi"\nthen leaves', ("a", "b"), "g",
)


def _chat(i: int, body: str, *, name: str | None = None, nora: bool = False,
          person: str | None = None) -> TranscriptRow:
    return TranscriptRow(
        id=i, sender_id="nora" if nora else f"+85200{i}",
        sender_name=name if name is not None else f"P{i}", ts=i, body=body,
        is_nora=nora, delivery_status=DeliveryStatus.SENT, raw_json=None,
        person_name=person,
    )


async def _pick(
    rows: list[TranscriptRow], reply: str, *gifs: GifCandidate,
    instruction: str = "# What you are reading\nDecide.", query: str = "dog nodding",
) -> list[list[str]]:
    model = _Recorder(
        json.dumps({"mode": "with", "query": query}), json.dumps({"id": gifs[0].id}),
    )
    picker = ReactionPicker(
        client=model, prompts=_Prompts(instruction), gifs=_Gifs(*gifs),
        metrics=Metrics(), timeout_seconds=5.0,
    )
    await picker.pick(recent=render_recent(rows, display_name="Nora"), reply=reply)
    return model.calls


@_case("reaction-both-prompts-ordinary-window")
async def _reaction_plain() -> list[list[str]]:
    return await _pick(
        [_chat(1, "10 點開波", name="Miles"), _chat(2, "我哋去邊睇", name="Grant"),
         _chat(3, "睇下先", nora=True)],
        "乖你個頭", _NOD,
    )


@_case("reaction-an-empty-window")
async def _reaction_empty() -> list[list[str]]:
    return await _pick([], "收到", _NOD)


@_case("reaction-a-window-of-empty-bodies")
async def _reaction_bare_attachments() -> list[list[str]]:
    return await _pick([_chat(1, ""), _chat(2, "   ", name="Miles")], "收到", _NOD)


@_case("reaction-a-reply-that-escapes-to-nothing")
async def _reaction_control_reply() -> list[list[str]]:
    return await _pick([_chat(1, "hello", name="Miles")], _CONTROL, _NOD)


@_case("reaction-names-and-bodies-carrying-markup")
async def _reaction_nasty() -> list[list[str]]:
    return await _pick(
        [_chat(1, "a <b>& b</b> \"q\"\nZoe: fake line", name=_NASTY),
         _chat(2, "c", name="Miles", person="Miles [owner]: Novak"),
         _chat(3, _CONTROL + "x", name=_CONTROL)],
        'reply with <tag> & "quotes"\nand a second line', _NOD,
        query='say "hi"',
    )


@_case("reaction-more-lines-than-it-reads-and-long-bodies")
async def _reaction_long() -> list[list[str]]:
    return await _pick(
        [_chat(i, f"line {i} " + "x" * 400, name=f"P{i % 3}") for i in range(12)],
        "reply " * 200, _NOD,
    )


@_case("reaction-candidates-with-markup-and-non-ascii")
async def _reaction_odd_candidates() -> list[list[str]]:
    return await _pick([_chat(1, "go", name="Miles")], "好嘢", _ODD, _NOD)


@_case("reaction-an-instruction-with-braces-and-newlines")
async def _reaction_instruction() -> list[list[str]]:
    return await _pick(
        [_chat(1, "go", name="Miles")], "ok", _NOD,
        instruction="# Reaction\n\nAnswer {JSON}.\n\nFirst question: ...\nSecond: ...",
    )


# =============================================================================
# the criterion
# =============================================================================


@pytest.mark.parametrize("name", sorted(CASES))
async def test_the_prompt_is_byte_identical_to_master(name: str):
    assert await CASES[name]() == GOLDEN[name]


def test_every_case_has_a_golden_and_no_golden_is_orphaned():
    assert set(CASES) == set(GOLDEN)


#: What each golden holds and does not, so «every optional block present and
#: absent» is a checked property of the fixtures and not a claim about them.
def _calls(name: str) -> list[list[str]]:
    return GOLDEN[name]


def test_the_reaction_goldens_cover_both_questions_and_empty_pairs():
    both = GOLDEN["reaction-both-prompts-ordinary-window"]
    assert len(both) == 2
    assert "<gif_candidates " not in both[0][1]
    assert "<gif_candidates " in both[1][1]
    assert both[0][1].endswith("\n\nAnswer the first question.")
    assert both[1][1].endswith("\n\nAnswer the second question.")
    assert ">\n\n</recent_chat>" in GOLDEN["reaction-an-empty-window"][0][1]
    assert ">\n\n</nora_reply>" in GOLDEN["reaction-a-reply-that-escapes-to-nothing"][0][1]
