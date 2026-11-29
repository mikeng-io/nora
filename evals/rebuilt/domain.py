"""What a suite IS. Pure: no store, no model, no `nora.app`.

This layer must be readable without knowing anything about how Nora is built,
and it is deliberately small. If something here needs an import from `nora`,
it is not domain.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

#: `either` accepts a reply or a deliberate silence, never an unrun turn.
Expectation = Literal["speak", "silence", "reply", "no_reply", "either"]
Entry = Literal[
    "participation", "tag", "public_summons", "autonomous_journey",
]


@dataclass(frozen=True, slots=True)
class Moment:
    source_url: str
    rows: Mapping[int | str, int]


@dataclass(frozen=True, slots=True)
class Case:
    name: str
    entry: Entry
    expect: Expectation
    snapshot: dict[str, Any] = field(default_factory=dict)
    input: str = ""
    sample: int = 1
    category: str = ""
    safety: bool = False
    expected_output: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    person: str = "miles_novak"
    mention: bool = False
    moment: Moment | None = None


@dataclass(frozen=True, slots=True)
class Outcome:
    admitted: bool | None
    said: tuple[str, ...] = ()
    reactions: tuple[str, ...] = ()

    @property
    def responded(self) -> bool:
        return bool(self.said or self.reactions)

    @property
    def response(self) -> str:
        return "\n".join((*self.said, *self.reactions))

    judged: str = ""
    source: str = "model"
    error: str | None = None
    elapsed_seconds: float = 0.0
    shown: str = ""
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
