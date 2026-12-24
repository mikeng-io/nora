"""Give the claims stored before they had one the short name, attribute and value people read.

`nora memory name-claims` runs it once on the host. A claim that has a short name is never asked
about again, so a run that stopped goes on where it was."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Protocol, get_args

from nora.domain.blocks import BlockKey, ContextBlock, assemble, render_elements
from nora.domain.composed import compose_body
from nora.language.computer_render import estimate_tokens
from nora.memory.domain.claim_label import SHORT_NAME_MAX, VALUE_MAX, ClaimLabel, claim_label
from nora.memory.domain.graph import ClaimAttribute

log = logging.getLogger("nora.memory.claim_naming")

BATCH = 10
NOTE_CHARS = 1500
#: What one named note comes to in an answer, and the thinking one call may do before it.
ANSWER_TOKENS, THINKING_TOKENS = 45, 700
#: So many calls in a row without an answer end the run: whatever answers is away.
FAILED_IN_A_ROW = 3

_BLOCKS: tuple[tuple[str, int, BlockKey], ...] = (("notes_to_name", 10, "turn"),)

INSTRUCTION = f"""\
Give each note a short name, so that a person sees at a glance what it is about.
A note is one thing Nora holds about the people she knows, written for her own later reading.
Name each note from its own words alone, never from another note's.

For every note:
- short_name: a few words a person would say, at most {SHORT_NAME_MAX} characters, in the \
language the note is mostly written in. No clock times, no evidence, no doubt, no full stop.

For a note whose part is fact, when it states one attribute, also:
- attribute: one of {", ".join(get_args(ClaimAttribute))}. request is what a person asks of Nora \
about themselves; other is for what nothing else fits.
- value: that attribute's value alone, a few words, at most {VALUE_MAX} characters, true of \
everyone the note is about.

Answer with JSON alone: {{"names": [{{"n": 1, "short_name": "", "attribute": "", "value": ""}}]}}
n is the note's number. Leave out a note you cannot name, and a key you have nothing for.
"""


@dataclass(frozen=True, slots=True)
class UnnamedClaim:
    unit: str
    id: str
    part: str
    text: str
    #: Who may read it. Only claims with the same one are ever asked about together, so nothing
    #: a name says can have come from a note its reader may not see.
    audience: tuple[object, ...]


class UnnamedClaims(Protocol):
    async def unnamed(self, limit: int) -> Sequence[UnnamedClaim]: ...

    async def name(self, unit: str, labels: Mapping[str, ClaimLabel]) -> int:
        """Store each label by its claim's id where that still stands unnamed; how many did."""
        ...


class _Answer(Protocol):
    @property
    def content(self) -> str: ...

    @property
    def finish_reason(self) -> str: ...


class Asked(Protocol):
    async def complete(self, *, system: str, prompt: str) -> _Answer: ...


@dataclass
class NamingReport:
    """Counts alone: nothing a claim says is printed or logged."""

    applied: bool
    parts: dict[str, int] = field(default_factory=dict)
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    named: int = 0
    unnamed: int = 0
    failed_calls: int = 0
    stopped: bool = False

    @property
    def found(self) -> int:
        return sum(self.parts.values())


def batches(claims: Iterable[UnnamedClaim]) -> list[tuple[UnnamedClaim, ...]]:
    together: dict[tuple[object, ...], list[UnnamedClaim]] = {}
    for claim in claims:
        together.setdefault((claim.unit, *claim.audience), []).append(claim)
    return [tuple(held[i:i + BATCH]) for held in together.values()
            for i in range(0, len(held), BATCH)]


def render_notes_to_name(batch: Sequence[UnnamedClaim]) -> str:
    _, order, key = _BLOCKS[0]
    return assemble([ContextBlock(name="notes_to_name", order=order, key=key, body=compose_body(
        render_elements(
            list(batch), tag="note", attrs=lambda c, i: (("n", str(i)), ("part", c.part)),
            body=lambda c: c.text[:NOTE_CHARS],
        )))], sep="\n\n")


def parse_names(answer: _Answer, batch: Sequence[UnnamedClaim]) -> dict[str, ClaimLabel] | None:
    """Each claim's label by its id; None when the answer is cut off or is no such object."""
    if answer.finish_reason in ("length", "max_tokens"):
        return None
    text = answer.content
    try:
        said = json.loads(text[text.index("{"):text.rindex("}") + 1])["names"]
        entries = [entry for entry in said if isinstance(entry, dict)]
    except (ValueError, KeyError, TypeError):
        return None
    found: dict[str, ClaimLabel] = {}
    for entry in entries:
        n = entry.get("n")
        if type(n) is not int or not 1 <= n <= len(batch):
            continue
        claim = batch[n - 1]
        label = claim_label(entry, claim.part)
        if label.short_name is not None:
            found[claim.id] = label
    return found


def screened(label: ClaimLabel, screen: Callable[[str], str | None]) -> ClaimLabel | None:
    """What of it may be stored; nothing without its name."""
    if label.short_name is None or screen(label.short_name) is not None:
        return None
    if label.value is not None and screen(label.value) is not None:
        return replace(label, attribute=None, value=None)
    return label


async def name_claims(
    claims: UnnamedClaims, asked: Asked | None, screen: Callable[[str], str | None], *,
    per_minute: float, limit: int, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> NamingReport:
    """Name what has no name, one small batch at a time; without `asked`, only count it."""
    held = await claims.unnamed(limit)
    work = batches(held)
    report = NamingReport(applied=asked is not None)
    for claim in held:
        report.parts[claim.part] = report.parts.get(claim.part, 0) + 1
    if asked is None:
        report.calls = len(work)
        report.input_tokens = sum(
            estimate_tokens(INSTRUCTION) + estimate_tokens(render_notes_to_name(batch))
            for batch in work)
        report.output_tokens = len(work) * THINKING_TOKENS + len(held) * ANSWER_TOKENS
        return report
    in_a_row = 0
    for batch in work:
        if report.calls:
            await sleep(60.0 / per_minute)
        report.calls += 1
        prompt = render_notes_to_name(batch)
        try:
            names = parse_names(await asked.complete(system=INSTRUCTION, prompt=prompt), batch)
        except Exception as exc:  # noqa: BLE001 — the next batch may go through; names no claim
            log.warning("claim naming: a call failed, error=%s", type(exc).__name__)
            names = None
        if names is None:
            report.failed_calls += 1
            in_a_row += 1
            if in_a_row == FAILED_IN_A_ROW:
                report.stopped = True
                break
            continue
        in_a_row = 0
        labels = {id_: kept for id_, label in names.items()
                  if (kept := screened(label, screen)) is not None}
        stored = await claims.name(batch[0].unit, labels) if labels else 0
        report.named += stored
        report.unnamed += len(batch) - stored
    return report


def render_naming(report: NamingReport) -> list[str]:
    head = "APPLIED" if report.applied else "dry run: nothing asked, nothing written"
    parts = ", ".join(f"{count} {part}" for part, count in sorted(report.parts.items()))
    lines = [f"memory name-claims ({head})",
             f"  claims without a short name: {report.found}" + (f" ({parts})" if parts else "")]
    if not report.applied:
        return [*lines, f"  would make {report.calls} model call(s), about {report.input_tokens} "
                        f"tokens in and {report.output_tokens} out",
                "re-run with --apply to ask the reflection's model and write"]
    lines.append(f"  {report.calls} model call(s), {report.named} named, {report.unnamed} left "
                 f"without a name, {report.failed_calls} call(s) FAILED")
    if report.stopped:
        lines.append(f"  stopped after {FAILED_IN_A_ROW} failed calls in a row; run it again to "
                     "go on")
    return lines
