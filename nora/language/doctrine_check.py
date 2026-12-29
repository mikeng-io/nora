"""Have a separate model check lessons against law visible to the unit. Reload the mounted objective
each call. Failure, timeout, truncation or malformed output means error, refusing the lesson
without recording tension."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from typing import Protocol

from nora.domain.blocks import BlockKey, ContextBlock, assemble, render_elements
from nora.domain.composed import compose_body
from nora.domain.doctrine_check import (
    CHECK_OUTCOMES,
    LAW_SURFACES,
    SKILL_RULES,
    CheckSubject,
    CheckVerdict,
    LawRule,
    parse_verdict,
)
from nora.domain.prompt import escape
from nora.obs.metrics import Metrics

log = logging.getLogger(__name__)

__all__ = ["CHECK_OBJECTIVE", "DoctrineCheck", "render_check_input"]

#: The instruction's objective name (`nora/prompts/reflection/checks/`).
CHECK_OBJECTIVE = "doctrine-check"

#: What the check reads, in order.
_BLOCKS: tuple[tuple[str, int, BlockKey], ...] = (
    ("law_rules", 10, "turn"),
    ("lesson_to_check", 20, "turn"),
    ("skill_to_check", 20, "turn"),
)
_ROW: dict[str, tuple[int, BlockKey]] = {name: (order, key) for name, order, key in _BLOCKS}


class _Completion(Protocol):
    @property
    def content(self) -> str: ...

    @property
    def finish_reason(self) -> str: ...


class _Client(Protocol):
    @property
    def model(self) -> str: ...

    async def complete(self, *, system: str, prompt: str) -> _Completion: ...


class _Rule(Protocol):
    """`nora.doctrine.loader.Rule` (frozen), read-only here."""

    @property
    def file(self) -> str: ...

    @property
    def line(self) -> int: ...

    @property
    def text(self) -> str: ...


def render_check_input(
    *, lesson: str, rules: Sequence[LawRule], subject: CheckSubject = "lesson",
) -> str:
    """The numbered law, then the lesson or skill. A rule's number is its position here,
    which is what the answer names."""
    # Escape model-written text so it cannot close its tag and forge a verdict. The element
    # renderer escapes law.
    text = compose_body(escape(lesson))
    checked = (
        ContextBlock(name="skill_to_check", order=_ROW["skill_to_check"][0],
                     key=_ROW["skill_to_check"][1], body=text) if subject == "skill"
        else ContextBlock(name="lesson_to_check", order=_ROW["lesson_to_check"][0],
                          key=_ROW["lesson_to_check"][1], body=text)
    )
    return assemble([
        ContextBlock(name="law_rules", order=_ROW["law_rules"][0],
                     key=_ROW["law_rules"][1], body=compose_body(render_elements(
            list(rules), tag="rule",
            attrs=lambda r, i: (("n", str(i)), ("file", r.file)),
            body=lambda r: r.text,
        ))),
        checked,
    ], sep="\n\n")


class DoctrineCheck:
    def __init__(
        self, *, client: _Client, law: Callable[[], Sequence[_Rule]],
        instruction: Callable[[], str], timeout_seconds: float,
        metrics: Metrics | None = None,
    ) -> None:
        """`law` is `DoctrineStore.law_rules`; only `LAW_SURFACES` are read.
        `instruction` returns the objective body."""
        self._client = client
        self._law = law
        self._instruction = instruction
        self._timeout = timeout_seconds
        self._metrics = metrics

    @property
    def model(self) -> str:
        return self._client.model

    def rules(self) -> tuple[LawRule, ...]:
        return tuple(
            LawRule(file=r.file, line=r.line, text=r.text) for r in self._law()
            if r.file.startswith(LAW_SURFACES)
        )

    async def judge(
        self, lesson: str, *, subject: CheckSubject = "lesson",
    ) -> tuple[CheckVerdict, tuple[LawRule, ...]]:
        """Return the verdict and the law it was judged against. `subject` skill also holds the
        text to `SKILL_RULES`, numbered after the law."""
        try:
            rules = self.rules()
        except Exception as exc:
            log.exception("doctrine check: could not read the law")
            verdict, rules = CheckVerdict("error", why=type(exc).__name__), ()
        else:
            verdict = await self._judge(lesson, rules, subject)
        if verdict.outcome == "error":
            log.warning("doctrine check: error (%s); the lesson is refused", verdict.why)
        self._count(verdict.outcome)
        return verdict, rules

    async def _judge(
        self, lesson: str, rules: tuple[LawRule, ...], subject: CheckSubject,
    ) -> CheckVerdict:
        try:
            system = self._instruction().strip()
        except Exception as exc:  # a missing or unreadable instruction
            log.exception("doctrine check: could not read its instruction")
            return CheckVerdict("error", why=type(exc).__name__)
        if not rules or not system:
            return CheckVerdict("error", why="no law or no instruction to check against")
        if subject == "skill":
            rules = (*rules, *SKILL_RULES)
        try:
            got = await asyncio.wait_for(
                self._client.complete(
                    system=system,
                    prompt=render_check_input(lesson=lesson, rules=rules, subject=subject)),
                timeout=self._timeout,
            )
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            return CheckVerdict("error", why="timeout")
        except Exception as exc:
            # A provider that refuses this request refuses every other: an error, as Sentry shows.
            status = getattr(exc, "status_code", None) or 0
            refused = 400 <= status < 500 and status not in (408, 409, 429)
            log.log(logging.ERROR if refused else logging.WARNING,
                    "doctrine check: the call failed: %s", exc, exc_info=True)
            return CheckVerdict("error", why=type(exc).__name__)
        return parse_verdict(
            content=(got.content or "").strip(), finish_reason=got.finish_reason or "",
            rules=rules,
        )

    def _count(self, outcome: str) -> None:
        if outcome not in CHECK_OUTCOMES:
            raise ValueError(f"nora_doctrine_check_total{{{outcome}}} is outside its vocabulary")
        if self._metrics is not None:
            self._metrics.inc("nora_doctrine_check_total", outcome=outcome)
