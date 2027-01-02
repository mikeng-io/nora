"""The reviser: gives a stored claim the parts its writer left out.

It reads a claim's content and writes a title, a summary and, for a fact, an attribute with its
value or, for a situation, its sort, only where the claim has none. It changes nothing else,
leaves out what it is unsure of, and looks at each version of a claim once."""

from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Protocol
from zoneinfo import ZoneInfo

from nora.domain.blocks import ContextBlock, assemble, render_elements
from nora.domain.composed import compose_body
from nora.domain.token_estimate import estimate_tokens
from nora.domain.written_language import AS_WRITTEN
from nora.memory.domain.attributes import ATTRIBUTES
from nora.memory.domain.claim_parts import (
    SUMMARY_MAX,
    TITLE_MAX,
    VALUE_MAX,
    ClaimParts,
    claim_parts,
    left_the_language,
    unknown_attribute,
)

log = logging.getLogger("nora.memory.reviser")

BATCH = 10
#: Said where the messages, which this model does not see, are in a language nobody could name.
OF_EACH_NOTE = "the one each note is in"
NOTE_CHARS = 1500
#: What one claim's parts come to in an answer, and the thinking one call may do before it.
ANSWER_TOKENS, THINKING_TOKENS = 115, 700
#: So many failed calls in a row end a run: whatever answers is away.
FAILED_IN_A_ROW = 3

INSTRUCTION = f"""\
Each note is one thing an assistant holds about a subject: a person, a group, a place, a project \
or a thing. Give each note a title and a summary, so that a reader sees at a glance what it is \
about and where it stands. Take every word from the note itself, never from another note.

For every note:
- title: what the matter is called, a few words, at most {TITLE_MAX} characters. No clock times, \
evidence, doubt or full stop. Examples: Christmas dinner on the 27th; Release 8.0.3.
- summary: what holds now and what is still open, one or two plain sentences, at most \
{SUMMARY_MAX} characters. No quotes, no clock times, not who said it. Keep any doubt the note \
states about what holds.

For a note whose part is situation, also:
- sort: plan for an event or a piece of work that is ahead, question for something people still \
have to decide or answer, ongoing for something that goes on over time and that people deal with, \
noticed for everything else: what was shared, recommended, felt, joked or reported, one exchange, \
and what is over by today. Examples: a dinner on Saturday and a release next week are a plan; who \
pays the bill is a question; a move, a job search and a repair are ongoing; a video somebody \
forwarded, an app somebody likes and a story from the news are noticed. When unsure, noticed.

For a note whose part is fact, when it states one attribute of one subject, also:
- attribute: one of {", ".join(ATTRIBUTES)}. role is what somebody or something does for others, \
instruction what somebody asks of the assistant, constraint a limit to keep to. Give none for \
what connects two subjects, such as a relationship or ownership.
- value: that attribute's value alone, a few words, at most {VALUE_MAX} characters. \
Examples: No meat; Waiting for approval.

Write every title, summary and value in the language the block names, whatever language the note \
is in. Names stay as they are written.
Answer with JSON alone: \
{{"claims": [{{"n": 1, "title": "", "summary": "", "sort": "", "attribute": "", "value": ""}}]}}
n is the note's number. Leave out a key you are unsure of, and a note you can say nothing of.
"""


@dataclass(frozen=True, slots=True)
class ClaimToRevise:
    unit: str
    id: str
    part: str
    text: str
    #: Who may read it. Only claims with the same one are ever asked about together, so no part
    #: can hold what stood in a claim its reader may not see.
    audience: tuple[object, ...]
    #: When it was recorded and when it ends, without which nobody can tell what is over.
    told_at: datetime | None = None
    valid_to: datetime | None = None
    #: Where it was said, which has a language of its own when it is a direct room.
    room: str | None = None
    #: Every room it came from, that one included.
    rooms: frozenset[str] = frozenset()


class ClaimsToRevise(Protocol):
    async def to_revise(self, limit: int) -> Sequence[ClaimToRevise]: ...

    async def fill(self, unit: str, looked_at: Mapping[str, ClaimParts]) -> int:
        """Store what each claim lacks, and that it was looked at; how many got something."""
        ...


class _Answer(Protocol):
    @property
    def content(self) -> str: ...

    @property
    def finish_reason(self) -> str: ...

    @property
    def input_tokens(self) -> int | None: ...

    @property
    def output_tokens(self) -> int | None: ...


class Asked(Protocol):
    async def complete(self, *, system: str, prompt: str) -> _Answer: ...


@dataclass
class RevisionReport:
    """Counts alone: nothing a claim says is printed, logged or traced."""

    applied: bool
    parts: Counter[str] = field(default_factory=Counter)
    calls: int = 0
    failed_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    #: Whether some of the tokens are an estimate, for the provider did not count them.
    estimated: bool = False
    filled: int = 0
    left: int = 0
    unknown_attributes: int = 0
    stopped: bool = False

    @property
    def found(self) -> int:
        return self.parts.total()


def batches(claims: Iterable[ClaimToRevise]) -> list[tuple[ClaimToRevise, ...]]:
    together: dict[tuple[object, ...], list[ClaimToRevise]] = {}
    for claim in claims:
        together.setdefault((claim.unit, *claim.audience), []).append(claim)
    return [tuple(held[i:i + BATCH]) for held in together.values()
            for i in range(0, len(held), BATCH)]


def render_claims_to_revise(
    batch: Sequence[ClaimToRevise], language: str, zone: ZoneInfo,
) -> str:
    def attrs(claim: ClaimToRevise, n: int) -> tuple[tuple[str, str], ...]:
        days = (("recorded", claim.told_at), ("until", claim.valid_to))
        return (("n", str(n)), ("part", claim.part), *(
            (name, f"{at.astimezone(zone):%Y-%m-%d %a}") for name, at in days
            if at is not None and claim.part == "situation"))

    return assemble([ContextBlock(
        name="claims_to_revise", order=10, key="turn",
        attrs=(("today", f"{datetime.now(zone):%Y-%m-%d %a}"),
               ("language", OF_EACH_NOTE if language == AS_WRITTEN else language)),
        body=compose_body(render_elements(
            list(batch), tag="note", attrs=attrs, body=lambda c: c.text[:NOTE_CHARS],
        )))], sep="\n\n")


def answer_groups(answer: _Answer, *, key: str = "groups") -> list[dict] | None:
    """The objects of an answer's list; None when it is cut off or is no such list."""
    if answer.finish_reason in ("length", "max_tokens"):
        return None
    text = answer.content
    try:
        said = json.loads(text[text.index("{"):text.rindex("}") + 1])[key]
        return [entry for entry in said if isinstance(entry, dict)]
    except (ValueError, KeyError, TypeError):
        return None


def answer_entries(answer: _Answer, size: int, *, key: str) -> dict[int, dict] | None:
    """An answer's objects by their number."""
    entries = answer_groups(answer, key=key)
    if entries is None:
        return None
    return {entry["n"]: entry for entry in entries
            if type(entry.get("n")) is int and 1 <= entry["n"] <= size}


def screened(parts: ClaimParts, screen: Callable[[str], str | None]) -> ClaimParts:
    """What of them may be stored."""
    def kept(text: str | None) -> str | None:
        return text if text is not None and screen(text) is None else None

    shown = replace(parts, title=kept(parts.title), summary=kept(parts.summary))
    return shown if kept(parts.value) else replace(shown, attribute=None, value=None)


async def revise_batch(
    claims: ClaimsToRevise, asked: Asked, screen: Callable[[str], str | None],
    batch: Sequence[ClaimToRevise], report: RevisionReport, *, language: str, zone: ZoneInfo,
) -> bool:
    """Ask about one batch and store what it gives. False when nothing answered, which leaves
    the claims due. What nobody can read or is in the wrong language is asked for once more, claim
    by claim; what is no better then is left out."""
    prompt = render_claims_to_revise(batch, language, zone)
    report.calls += 1
    try:
        answer = await asked.complete(system=INSTRUCTION, prompt=prompt)
    except Exception as exc:  # noqa: BLE001 — a later call may go through; this one wrote nothing
        log.warning("reviser: a call failed, error=%s", type(exc).__name__)
        report.failed_calls += 1
        return False
    if answer.input_tokens is None or answer.output_tokens is None:
        report.estimated = True
        report.input_tokens += estimate_tokens(INSTRUCTION) + estimate_tokens(prompt)
        report.output_tokens += estimate_tokens(answer.content)
    else:
        report.input_tokens += answer.input_tokens
        report.output_tokens += answer.output_tokens
    entries = answer_entries(answer, len(batch), key="claims")
    if entries is None and len(batch) > 1:
        done = [await revise_batch(claims, asked, screen, (claim,), report, language=language,
                                   zone=zone) for claim in batch]
        return any(done)
    looked_at: dict[str, ClaimParts] = {}
    again: list[ClaimToRevise] = []
    for n, claim in enumerate(batch, 1):
        entry = (entries or {}).get(n, {})
        parts = claim_parts(entry, claim.part, zone)
        if left_the_language(parts.summary, language):
            if len(batch) > 1:
                again.append(claim)
                continue
            parts = replace(parts, title=None, summary=None)
        report.unknown_attributes += claim.part == "fact" and unknown_attribute(entry)
        looked_at[claim.id] = screened(parts, screen)
    filled = await claims.fill(batch[0].unit, looked_at) if looked_at else 0
    report.filled += filled
    report.left += len(looked_at) - filled
    done = [await revise_batch(claims, asked, screen, (claim,), report, language=language,
                               zone=zone) for claim in again]
    return bool(looked_at) or any(done)


async def revise_claims(
    claims: ClaimsToRevise, asked: Asked | None, screen: Callable[[str], str | None], *,
    language: Callable[[str, str | None], Awaitable[str]], zone: ZoneInfo, per_minute: float,
    limit: int, parallel: int = 1,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    progress: Callable[[RevisionReport], None] = lambda _: None,
) -> RevisionReport:
    """Fill what is missing, in small batches of which up to `parallel` are asked about at once;
    without `asked`, only count it. Each batch is stored by itself, so a run that is cut short
    goes on where it stopped when it is run again."""
    held = await claims.to_revise(limit)
    work = batches(held)
    spoken = {place: await language(*place) for place in {(c.unit, c.room) for c in held}}
    report = RevisionReport(asked is not None, Counter(claim.part for claim in held))
    if asked is None:
        report.calls, report.estimated = len(work), True
        report.input_tokens = sum(
            estimate_tokens(INSTRUCTION) + estimate_tokens(
                render_claims_to_revise(
                    batch, spoken[batch[0].unit, batch[0].room], zone))
            for batch in work)
        report.output_tokens = len(work) * THINKING_TOKENS + len(held) * ANSWER_TOKENS
        return report
    waiting = iter(work)
    start, started, in_a_row = asyncio.Lock(), False, 0

    async def worker() -> None:
        nonlocal started, in_a_row
        while True:
            async with start:  # one start at a time, so that the pace is that of the whole run
                batch = None if report.stopped else next(waiting, None)
                if batch is None:
                    return
                if started:
                    await sleep(60.0 / per_minute)
                if report.stopped:
                    return
                started = True
            answered = await revise_batch(
                claims, asked, screen, batch, report, zone=zone,
                language=spoken[batch[0].unit, batch[0].room])
            in_a_row = 0 if answered else in_a_row + 1
            report.stopped |= in_a_row >= FAILED_IN_A_ROW
            progress(report)

    async with asyncio.TaskGroup() as group:
        for _ in range(min(parallel, len(work))):
            group.create_task(worker())
    return report


def render_revision(report: RevisionReport) -> list[str]:
    about = "about " if report.estimated else ""
    head = "APPLIED" if report.applied else "dry run: nothing asked, nothing written"
    parts = ", ".join(f"{count} {part}" for part, count in sorted(report.parts.items()))
    lines = [f"memory revise-claims ({head})",
             f"  claims that lack a part: {report.found}" + (f" ({parts})" if parts else "")]
    if not report.applied:
        return [*lines, f"  would make {report.calls} model call(s), {about}{report.input_tokens} "
                        f"tokens in and {report.output_tokens} out",
                "re-run with --apply to ask the reflection's model and write"]
    lines.append(f"  {report.calls} model call(s), {about}{report.input_tokens} tokens in and "
                 f"{report.output_tokens} out, {report.failed_calls} call(s) FAILED")
    lines.append(f"  {report.filled} claim(s) got a part, {report.left} left as they were, "
                 f"{report.unknown_attributes} attribute(s) outside the vocabulary")
    if report.stopped:
        lines.append(f"  stopped after {FAILED_IN_A_ROW} failed calls in a row; run it again to "
                     "go on")
    return lines
