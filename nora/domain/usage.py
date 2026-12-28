"""What one call of a model took: when, which job and model, how many tokens, how long and how it
ended. Whoever makes a call measures it here, or beside its span, and the running process says
once where the measurement goes. It never holds words, a person or a room."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from nora.domain.audit_log import AuditKind
from nora.domain.turn_deadline import seconds_left

UsageJob = Literal[
    "talking", "remembering", "reviewing", "checking", "revising", "reacting", "phrasing",
    "helping", "browsing", "looking", "watching", "listening", "speaking", "drawing", "filming",
    "calling", "other",
]
CallOutcome = Literal["ok", "failed", "timeout"]

MODEL_CALL_KIND = AuditKind("model.call", {
    "en": "Asked a model", "zh-Hant-HK": "向模型發出請求", "zh-Hans": "向模型发出请求"}, (6003, 99))


@dataclass(frozen=True, slots=True)
class ModelCall:
    """One call. A count the provider did not tell is None."""

    at: datetime
    job: UsageJob
    model: str
    duration_ms: int
    outcome: CallOutcome
    input_tokens: int | None = None
    cached_tokens: int | None = None
    output_tokens: int | None = None
    trace_id: str | None = None
    span_id: str | None = None
    #: The model that answered, where the provider told one; `model` is the one asked for.
    served_model: str | None = None


_KEEP: ContextVar[Callable[[ModelCall], None] | None] = ContextVar("nora_usage_keep", default=None)
_UNIT: ContextVar[str | None] = ContextVar("nora_usage_unit", default=None)


def keep_usage(keep: Callable[[ModelCall], None]) -> None:
    """Send every later measurement of this context, and of the tasks it starts, to `keep`."""
    _KEEP.set(keep)


@contextmanager
def usage_of_unit(unit: str | None) -> Iterator[None]:
    """Say whose the calls made here are, where no pass says it. None for a private room."""
    token = _UNIT.set(unit)
    try:
        yield
    finally:
        _UNIT.reset(token)


def usage_unit() -> str | None:
    return _UNIT.get()


def record_usage(call: ModelCall) -> None:
    keep = _KEEP.get()
    if keep is not None:
        keep(call)


def outcome_of(error: BaseException) -> CallOutcome:
    """How a call that raised ended. A cancelled one timed out only where its turn's time is up:
    nothing else tells a deadline from somebody who stopped it."""
    if isinstance(error, asyncio.CancelledError):
        return "timeout" if seconds_left() == 0 else "failed"
    seen: set[int] = set()
    cause: BaseException | None = error
    while cause is not None and id(cause) not in seen:
        if isinstance(cause, TimeoutError) or "Timeout" in type(cause).__name__:
            return "timeout"
        seen.add(id(cause))
        cause = cause.__cause__ or cause.__context__
    return "failed"


def told_model(name: object) -> str:
    """The name of a model as somebody outside tells it: empty unless it is short and printable,
    for a database refuses some characters, and with them every row written beside them."""
    return name if isinstance(name, str) and len(name) <= 128 and name.isprintable() else ""


def _told_count(count: int | None) -> int | None:
    """A count as somebody outside tells it, where it can be one."""
    return count if type(count) is int and 0 <= count < 2**53 else None


class Measured:
    """One call under way. `end` counts the first time only."""

    def __init__(self, job: UsageJob, model: str) -> None:
        self.job, self.model = job, model
        self._at, self._started = datetime.now(UTC), time.monotonic()
        self._ended = False
        self._outcome: CallOutcome = "ok"
        self._tokens: tuple[int | None, int | None, int | None] = (None, None, None)
        self._answered: set[str] = set()

    @property
    def served(self) -> str | None:
        """The model that answered. None where none was named, or more than one."""
        return next(iter(self._answered)) if len(self._answered) == 1 else None

    def answered(self, model: object) -> None:
        """Take the name that an answer, or a part of one, says it is from."""
        if len(self._answered) < 2 and (name := told_model(model)):
            self._answered.add(name)

    def tell(self, *, input: int | None, output: int | None, cached: int | None = None) -> None:
        self._tokens = (input, cached, output)

    def read(self, body: bytes, *, input: str, output: tuple[str, ...]) -> None:
        """Take the counts from a JSON answer by their names, without parsing the picture or
        sound that makes up nearly all of it. What stands under several names is added up."""
        found = [_count(body, name) for name in (input, *output)]
        told = [count for count in found[1:] if count is not None]
        self.tell(input=found[0], output=sum(told) if told else None)

    def refused(self) -> None:
        """The provider answered, and not with what was asked for."""
        self._outcome = "failed"

    def never_sent(self) -> None:
        """Nothing was asked of the model after all, so there is no call to tell of."""
        self._ended = True

    def end(
        self, error: BaseException | None = None, *, trace_id: str | None = None,
        span_id: str | None = None,
    ) -> None:
        if self._ended:
            return
        self._ended = True
        used, cached, made = map(_told_count, self._tokens)
        if cached is not None and (used is None or cached > used):
            cached = None
        record_usage(ModelCall(
            at=self._at, job=self.job, model=self.model or "unknown",
            duration_ms=int((time.monotonic() - self._started) * 1000),
            outcome=self._outcome if error is None else outcome_of(error),
            input_tokens=used, cached_tokens=cached, output_tokens=made, trace_id=trace_id,
            span_id=span_id, served_model=self.served))


@contextmanager
def measured(job: UsageJob, model: str) -> Iterator[Measured]:
    """Measure a call that has no span of its own."""
    call = Measured(job, model)
    try:
        yield call
    except BaseException as exc:
        call.end(exc)
        raise
    call.end()


def _count(body: bytes, name: str) -> int | None:
    found = re.search(rb'"' + name.encode() + rb'"\s*:\s*(\d+)', body)
    return int(found[1]) if found else None


def cached_prompt_tokens(usage: Any) -> int | None:
    """How many prompt tokens an OpenAI-shaped answer says were read from a cache."""
    cached = getattr(getattr(usage, "prompt_tokens_details", None), "cached_tokens", None)
    return cached if type(cached) is int else None
