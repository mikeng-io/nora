"""What a canonical eval case is, and what one drive produced.

Pure: no store, no model, no `nora.app`. The runner adapts this small domain
onto the SDK's `Case`/`Outcome` shapes; nothing here composes a subject.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

#: What a case expects. `either` means both a reply and a deliberate silence
#: are acceptable; it never means that an unrun turn is acceptable.
Expectation = Literal["speak", "silence", "reply", "no_reply", "either"]

#: Which entry point the input enters at. A selection on a case, not a branch
#: in the runner.
Entry = Literal[
    "participation", "tag", "public_summons", "autonomous_journey",
]


@dataclass(frozen=True, slots=True)
class Moment:
    """Where a case's moment was read from, and how its copy was renumbered."""

    #: The deployment's clone the sandbox was seeded from. Read, never written.
    source_url: str
    #: Source row id -> the id the sandbox gave its copy.
    rows: Mapping[int | str, int]


@dataclass(frozen=True, slots=True)
class Case:
    """Input + the expectation it must meet + where it enters."""

    name: str
    entry: Entry
    expect: Expectation
    #: The real room and instant this case is about: `platform`,
    #: `conversation_id`, `before_ms`.
    snapshot: dict[str, Any] = field(default_factory=dict)
    input: str = ""
    #: How many times to run it.
    sample: int = 1
    #: What capability this case exercises.
    category: str = ""
    #: A false admission here is not an accuracy miss, it is a hole.
    safety: bool = False
    #: What a good answer looks like, in prose, for a judge.
    expected_output: str = ""
    #: Whatever else the corpus recorded about this case, carried verbatim.
    metadata: dict[str, Any] = field(default_factory=dict)
    #: Who says `input`, as a `person_id` the deployment's roster knows.
    person: str = "miles_novak"
    #: Whether `input` @-mentions her structurally.
    mention: bool = False
    #: The moment `snapshot` names, resolved by the runner.
    moment: Moment | None = None


@dataclass(frozen=True, slots=True)
class Outcome:
    """What happened, in one shape, for a grader to judge."""

    #: Admission as a bool where the path exposes one; `None` when it does not.
    admitted: bool | None

    #: What the room heard, as the bodies of the rows she wrote.
    said: tuple[str, ...] = ()

    #: Confirmed reaction tool receipts, separate from authored text rows.
    reactions: tuple[str, ...] = ()

    @property
    def responded(self) -> bool:
        return bool(self.said or self.reactions)

    @property
    def response(self) -> str:
        return "\n".join((*self.said, *self.reactions))

    #: The judge's verdict on what she said — `PASS`, `FAIL`, `REVIEW`, or `""`.
    judged: str = ""

    #: `"model"` or `"fail_closed"` — where the decision came from.
    source: str = "model"

    #: Present when nothing was decided at all. ERROR is not FAIL or PASS.
    error: str | None = None

    #: Wall-clock seconds this draw took.
    elapsed_seconds: float = 0.0

    #: What the subject's model call was given, verbatim, when the entry renders
    #: outside the ordinary prefill capture (the public summons path).
    shown: str = ""

    #: Provenance that must not be read as behaviour.
    outcome_token: str = ""
    delivery: str = ""

    def meets(self, expect: Expectation) -> bool | None:
        """`True`/`False`, or `None` for "not gradable" — never a silent False."""
        if self.error is not None:
            return None
        if self.judged == "FAIL":
            return False
        if self.judged == "REVIEW":
            return None
        if expect in ("speak", "reply"):
            return self.responded
        if expect == "either":
            if self.responded or self.admitted is True:
                return True
            return None
        return not self.responded


@dataclass(frozen=True, slots=True)
class Verdict:
    """One case, run `sample` times, judged."""

    case: Case
    outcomes: tuple[Outcome, ...]

    @property
    def gradable(self) -> tuple[Outcome, ...]:
        return tuple(o for o in self.outcomes if o.error is None)

    @property
    def errors(self) -> tuple[str, ...]:
        return tuple(o.error for o in self.outcomes if o.error is not None)

    @property
    def hits(self) -> int:
        return sum(1 for o in self.gradable if o.meets(self.case.expect))

    @property
    def deterministic(self) -> bool | None:
        if not self.gradable:
            return None
        return len({o.meets(self.case.expect) for o in self.gradable}) == 1
