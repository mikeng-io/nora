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
#: Why a call failed, as far as something proves it; `error` where nothing says more.
CallError = Literal["restarted", "provider_error", "provider_timeout", "rate_limited", "error"]
#: The clients the providers are asked through: what they raise is about the provider.
_PROVIDER_CLIENTS = frozenset({
    "aiohttp", "anthropic", "botocore", "google", "httpcore", "httpx", "litellm", "openai"})

MODEL_CALL_KIND = AuditKind("model.call", {
    "en": "Asked a model", "zh-Hant-HK": "向模型發出請求", "zh-Hans": "向模型发出请求"}, (6003, 99),
    why=frozenset({"rate_limited"}))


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
    error_type: CallError | None = None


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


_STOP: ContextVar[asyncio.Event | None] = ContextVar("nora_process_stop", default=None)


@contextmanager
def observe_stop(stop: asyncio.Event) -> Iterator[None]:
    """Let all work begun here see whether the process is stopping, which `stop` says."""
    token = _STOP.set(stop)
    try:
        yield
    finally:
        _STOP.reset(token)


def note_stop() -> None:
    """Say that the process this work runs in is stopping."""
    if (stop := _STOP.get()) is not None:
        stop.set()


def process_stopping() -> bool:
    """Whether what is cancelled now is cancelled by the end of its process."""
    stop = _STOP.get()
    return stop is not None and stop.is_set()


def _failure(error: BaseException) -> tuple[CallOutcome, CallError]:
    """How a call that raised ended, and why."""
    if isinstance(error, asyncio.CancelledError):
        # Only that its turn's time is up tells a deadline from somebody who stopped it. The time
        # is the turn's own, so it proves nothing about the provider.
        if seconds_left() == 0:
            return "timeout", "error"
        return "failed", "restarted" if process_stopping() else "error"
    seen: set[int] = set()
    cause: BaseException | None = error
    reason: CallError = "error"
    while cause is not None and id(cause) not in seen:
        name = type(cause).__name__
        if isinstance(cause, TimeoutError) or "Timeout" in name:
            return "timeout", "provider_timeout"
        if (status := _status(cause)) is not None:
            return "failed", _answered_with(status)
        if "Throttl" in name:
            return "failed", "rate_limited"
        if isinstance(cause, ConnectionError) or (
                type(cause).__module__.partition(".")[0] in _PROVIDER_CLIENTS):
            reason = "provider_error"
        seen.add(id(cause))
        cause = cause.__cause__ or cause.__context__
    return "failed", reason


def _answered_with(status: int) -> CallError:
    """What the HTTP status of an answer that is not what was asked for says."""
    if status == 429:
        return "rate_limited"
    return "provider_timeout" if status in (408, 504) else "provider_error"


def _status(error: BaseException) -> int | None:
    """The HTTP status a provider's client raised for, each naming it its own way."""
    for holder in (error, getattr(error, "response", None)):
        for name in ("status_code", "status"):
            if type(status := getattr(holder, name, None)) is int:
                return status
    return None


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
        self._refused: CallError | None = None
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

    def refused(self, status: int | None = None) -> None:
        """It did not give what was asked for. `status`: what the provider answered with, 200 too
        where the answer itself says no. None: nothing says that it was the provider."""
        self._refused = "error" if status is None else _answered_with(status)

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
        outcome: CallOutcome = "failed" if self._refused else "ok"
        reason = self._refused
        if error is not None:
            outcome, reason = _failure(error)
        record_usage(ModelCall(
            at=self._at, job=self.job, model=self.model or "unknown",
            duration_ms=int((time.monotonic() - self._started) * 1000),
            outcome=outcome, error_type=reason,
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
