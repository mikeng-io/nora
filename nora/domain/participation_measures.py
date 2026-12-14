"""Evaluate ambient participation against independently observable outcomes because
self-reported success can repeat the decision's own error. Every instant here is in epoch
milliseconds, as messages.ts, decision_log.ts and the note timestamps are.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from nora.domain.notes import anchor_bounds_ms

__all__ = [
    "DecisionLike",
    "Measure",
    "MessageLike",
    "NoteLike",
    "Observation",
    "Refusal",
    "Spoke",
    "Tag",
    "expiry_without_action",
    "holding_refusals",
    "ignored",
    "overrides",
]

class NoteLike(Protocol):
    """Bound the measure's inputs so unrelated changes to stored notes cannot alter its judgment."""

    @property
    def id(self) -> str: ...
    @property
    def established_in(self) -> str: ...
    @property
    def created_at(self) -> int: ...
    @property
    def anchor_date(self) -> int | None: ...
    @property
    def retired_at(self) -> int | None: ...


class DecisionLike(Protocol):
    """The two fields of a `DecisionRow` `expiry_without_action` reads."""

    @property
    def note_id(self) -> str | None: ...
    @property
    def verdict(self) -> str: ...


class MessageLike(Protocol):
    """Match a quote timestamp to the sent message so engagement can be established without
    model inference.
    """

    @property
    def id(self) -> str: ...
    @property
    def conversation_id(self) -> str: ...
    @property
    def ts(self) -> int: ...
    @property
    def quoted_ts(self) -> int | None: ...


#: Keep the window in epoch milliseconds to avoid a second unit conversion.
NEAR_MS = 600_000


@dataclass(frozen=True, slots=True)
class Refusal:
    """Keep refusal provenance explicit because the two sources capture different events. A
    counter delta at `at` means at least one refusal in its scrape interval: a lower bound."""

    conversation_id: str
    at: int
    provenance: Literal["counter", "row"] = "counter"


@dataclass(frozen=True, slots=True)
class Tag:
    """Count human tags even if delivery fails because the measure concerns the human's action."""

    conversation_id: str
    at: int


@dataclass(frozen=True, slots=True)
class Spoke:
    """Use the sent message timestamp because quotes match it exactly. A decision timestamp
    would make every reply look ignored.
    """

    conversation_id: str
    at: int


@dataclass(frozen=True, slots=True)
class Observation:
    """One instance a measure found, with the two facts that make it checkable:
    which room, and when."""

    conversation_id: str
    at: int
    subject: str
    """What was found — a note id, or the id of the thing she said. Never
    room content: these rows are read by an operator and may be pasted."""


@dataclass(frozen=True, slots=True)
class Measure:
    """Carry blind spots with each result so readers can interpret the ratio. A zero denominator
    means the measure did not run.
    """

    name: str
    hits: tuple[Observation, ...]
    considered: int
    ceiling: str

    @property
    def rate(self) -> float | None:
        """`None` when nothing was considered — never 0.0, which would read as
        «measured, and it never happens»."""
        return len(self.hits) / self.considered if self.considered else None


def expiry_without_action(
    notes: Sequence[NoteLike],
    decisions: Sequence[DecisionLike],
    *,
    now: int,
) -> Measure:
    """Count expired, unraised open notes. Exclude dateless notes because they cannot expire by
    this measure.
    """
    reminded = {d.note_id for d in decisions if d.verdict == "remind" and d.note_id}

    hits: list[Observation] = []
    considered = 0
    unreadable = 0
    for n in notes:
        if n.anchor_date is None:
            continue
        bounds = anchor_bounds_ms(n.anchor_date)
        if bounds is None:
            # Report unreadable dates because otherwise they look like anchors still in the
            # future.
            unreadable += 1
            continue
        passed_at = bounds[1]  # the LAST instant of the day; it is not late until the day is over
        if passed_at > now:
            continue
        considered += 1
        if n.retired_at is not None or n.id in reminded:
            continue
        hits.append(Observation(
            conversation_id=n.established_in, at=passed_at, subject=n.id,
        ))
    return Measure(
        name="expiry_without_action",
        hits=tuple(sorted(hits, key=lambda o: (o.at, o.subject))),
        considered=considered,
        ceiling=(
            "Blind to notes with no anchor_date, which are excluded rather than "
            "counted. Says nothing about whether raising it would have helped — "
            "only that the moment passed unremarked."
            + (f" {unreadable} note(s) carry an anchor_date this cannot read as "
               "a date; their anchors can never fire and they are excluded."
               if unreadable else "")
        ),
    )


def holding_refusals(
    refusals: Sequence[Refusal],
    notes: Sequence[NoteLike],
) -> Measure:
    """Count open notes only in their room of origin because a unit may span platforms. Standing
    prose cannot establish an unmet commitment without interpreting free text.
    """
    open_forever = 1 << 62  # a note with no `retired_at` is open, not expired
    by_room: dict[str, list[tuple[int, int, str]]] = {}
    for n in notes:
        if not n.established_in:
            continue
        closed = n.retired_at if n.retired_at is not None else open_forever
        by_room.setdefault(n.established_in, []).append((n.created_at, closed, n.id))

    hits: list[Observation] = []
    for r in refusals:
        for born, closed, note_id in by_room.get(r.conversation_id, ()):
            if born <= r.at < closed:
                hits.append(Observation(
                    conversation_id=r.conversation_id, at=r.at, subject=note_id,
                ))
    approximate = any(r.provenance == "counter" for r in refusals)
    return Measure(
        name="holding_refusals",
        hits=tuple(sorted(hits, key=lambda o: (o.at, o.subject))),
        considered=len(refusals),
        ceiling=(
            "THE NOTE ARM ONLY — the standing arm does not compute (#222), and "
            "it is the arm that carries what she owes a room. Blind to lookupable "
            "world facts, which she does not hold at all and which the one "
            "measured admission in four days happened to be."
            + (
                " Refusals came from a COUNTER: times are accurate only to the "
                "scrape interval, counts are lower bounds, and a refusal never "
                "scraped before a restart left no trace."
                if approximate else ""
            )
        ),
    )


def overrides(
    refusals: Sequence[Refusal],
    tags: Sequence[Tag],
    *,
    near_ms: int = NEAR_MS,
) -> Measure:
    """Count each refusal once if a tag follows soon in the same room. One tag can confirm
    several refusals. This is a lower bound because a room that gives up leaves no tag.
    """
    ordered = sorted(tags, key=lambda t: t.at)
    hits: list[Observation] = []
    for r in refusals:
        for t in ordered:
            if t.conversation_id != r.conversation_id:
                continue
            if r.at <= t.at <= r.at + near_ms:
                hits.append(Observation(
                    conversation_id=r.conversation_id, at=r.at, subject=str(t.at),
                ))
                break
    approximate = any(r.provenance == "counter" for r in refusals)
    return Measure(
        name="overrides",
        hits=tuple(sorted(hits, key=lambda o: (o.at, o.conversation_id))),
        considered=len(refusals),
        ceiling=(
            "A LOWER BOUND, never the true rate: it fires only when someone "
            "cares enough to tag, and is blind to the room silently giving up. "
            f"The {near_ms // 1000}s window is a placeholder and is not measured."
            + (
                " Refusals came from a COUNTER, which gives scrape resolution "
                "and loses everything a restart interrupts — so a refusal may be "
                "timed up to one scrape interval early and some are absent "
                "entirely."
                if approximate else ""
            )
        ),
    )


def ignored(
    spoke: Sequence[Spoke],
    human_messages: Sequence[MessageLike],
    tags: Sequence[Tag] = (),
    *,
    near_ms: int = NEAR_MS,
) -> Measure:
    """Count only a quote or tag in the next human line as engagement, which misses some
    replies. Exclude turns with no next line because a quiet room cannot show that Nora was
    ignored.
    """
    ordered = sorted(human_messages, key=lambda m: m.ts)
    hits: list[Observation] = []
    considered = 0
    for s in spoke:
        following = [
            m for m in ordered
            if m.conversation_id == s.conversation_id
            and s.at < m.ts <= s.at + near_ms
        ]
        if not following:
            continue
        considered += 1
        nxt = following[0]
        tagged = any(
            t.conversation_id == s.conversation_id
            and s.at < t.at <= s.at + near_ms
            for t in tags
        )
        if nxt.quoted_ts == s.at or tagged:
            continue
        hits.append(Observation(
            conversation_id=s.conversation_id, at=s.at, subject=nxt.id,
        ))
    return Measure(
        name="ignored",
        hits=tuple(sorted(hits, key=lambda o: (o.at, o.conversation_id))),
        considered=considered,
        ceiling=(
            "OVER-reports: «engage» means quoted or tagged, so a room that "
            "agrees in plain words without quoting is scored as ignoring her. "
            "A turn with no human line inside the window is excluded rather "
            "than counted — a quiet room is not a rejection. "
            f"The {near_ms // 1000}s window is a placeholder and is not measured."
        ),
    )
