"""Domain span helpers used during the OpenTelemetry transition."""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from typing import TypeVar

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.trace import Link, Status, StatusCode

log = logging.getLogger("nora.tracing")

TraceCarrier = Context


@contextmanager
def span(name: str, **attributes: object) -> Iterator[None]:
    """Open a named span while preserving the work it measures."""
    with _opened_span(name, links=(), parent=None, attributes=attributes):
        yield


@contextmanager
def root_span(name: str, *, links: Sequence[Link] = (),
              parent: Context | None = None,
              **attributes: object) -> Iterator[None]:
    """A fresh trace root — the same guards as `span`, with the parent and
    links a root needs spelled out because ambient context is WRONG here.

    The queue/generation seam is why this exists: a `queue.attempt` or the
    `engagement` generation root must NOT inherit whichever span happens to be
    current in the consumer's task (a claim span parenting a model trace is
    exactly the nesting docs/design/platform/README.md
    forbids). `parent=None` means an EMPTY
    context — a true root — not ambient; a caller that wants ambient context
    uses `span`. `links` are the W3C `Link`s stamped at start, the only
    relationship a fresh root can hold to a context that is not its parent.
    """
    with _opened_span(name, links=links,
                      parent=parent if parent is not None else Context(),
                      attributes=attributes):
        yield


@contextmanager
def _opened_span(name: str, *, links: Sequence[Link],
                 parent: Context | None,
                 attributes: dict[str, object]) -> Iterator[None]:
    try:
        cm = trace.get_tracer("nora").start_as_current_span(
            name, context=parent, links=list(links),
            attributes=_safe_attributes(attributes),
        )
        sp = cm.__enter__()
    except Exception:
        # ACQUISITION is guarded too, not just recording: a span can be opened
        # inside a `finally` after the tag pipeline's outer
        # `except BaseException` has run, where anything raised escapes `run()`
        # and takes out the whole tag rather than just the trace. The untraced
        # body still runs.
        log.debug("span %s could not start; running untraced", name, exc_info=True)
        yield
        return
    try:
        try:
            yield
        except BaseException as exc:
            try:
                sp.set_attribute("nora.outcome", type(exc).__name__)
                sp.set_status(Status(StatusCode.ERROR, type(exc).__name__))
                if isinstance(exc, Exception):
                    sp.record_exception(exc)
            except Exception:
                log.debug("span error not recorded for %s", name, exc_info=True)
            raise
    finally:
        try:
            cm.__exit__(None, None, None)
        except Exception:
            # Same reason: a failing exporter on span end must not surface as a
            # tag failure. See the acquisition guard above.
            log.debug("span %s did not close cleanly", name, exc_info=True)


def _safe_attributes(attributes: dict[str, object]) -> dict[str, str | bool | int | float]:
    """Coerce to what OTel accepts, PER KEY, and never raise.

    Per key rather than in one `try`, so a value that cannot be rendered costs
    only itself, not the attributes after it. (`tests/test_span_skeleton.py`
    drives this with a `__str__` that raises.)
    """
    out: dict[str, str | bool | int | float] = {}
    for key, value in attributes.items():
        try:
            out[key] = value if isinstance(value, (str, bool, int, float)) else str(value)
        except Exception:  # a broken attribute must not break a turn
            log.debug("span attribute %s not recorded", key, exc_info=True)
    return out


def annotate(**attributes: object) -> None:
    """Add attributes to the span that is CURRENT right now, and never raise.

    `span` takes its attributes at entry; this is for anything a stage only
    learns on the way out — an outcome, a stop reason, a latency. It keeps the
    "a broken tracer must not break a turn" guard in one place instead of at
    every call site.

    **A no-op on a span that has already ended**: the tag path's root span is
    closed when a QUEUED tag is enqueued, so a worker annotating "the root"
    would write into nothing. The OTel SDK logs «Setting attribute on ended
    span» and records neither the value nor an error, which is why
    `EngagementPipeline` annotates the per-turn span it opens itself and never
    the dispatch root.
    """
    try:
        sp = trace.get_current_span()
        for key, value in attributes.items():
            safe = value if isinstance(value, (str, bool, int, float)) else str(value)
            sp.set_attribute(key, safe)
    except Exception:  # a broken tracer must not break a turn
        log.debug("span annotation not recorded", exc_info=True)


def current_span_ids() -> tuple[str, str]:
    """The CURRENT span's `(trace_id, span_id)` as 32 and 16 hex characters,
    or `("", "")` when there is no recording span. Never raises.

    For an audit row that links to its trace as a debug view (the
    `computer_events` table): the row is the record, so an absent trace is an
    empty link, never a guessed one."""
    try:
        context = trace.get_current_span().get_span_context()
        if not context.is_valid:
            return "", ""
        return format(context.trace_id, "032x"), format(context.span_id, "016x")
    except Exception:  # a broken tracer must not break a turn
        log.debug("span ids not read", exc_info=True)
        return "", ""


def current_trace_id() -> str | None:
    """The CURRENT span's trace id as 32 hex characters, or `None` when there
    is no recording span (tracing off, or called outside one). Never raises.

    For a row that must point at the trace that produced it (the summons
    ledger's `trace_id`, `nora.app.summons`): `None` says there is none rather
    than storing the all-zero id of a non-recording span."""
    try:
        context = trace.get_current_span().get_span_context()
        if not context.is_valid:
            return None
        return format(context.trace_id, "032x")
    except Exception:  # a broken tracer must not break a turn
        log.debug("trace id not read", exc_info=True)
        return None


#: `traced_read`'s own generic parameter — whatever the wrapped read returns,
#: unchanged, is what it hands back.
T = TypeVar("T")


def _row_count(value: object) -> int | None:
    """`len(value)` when that means something as a row count, else `None` —
    never a guessed number.

    A store READ answers either a sized collection (`list[TranscriptRow]`,
    `tuple[Note, ...]`, `[]`) — where "how many rows" is `len` — or a scalar
    (`Standing | None`, an `int` watermark, a `bool`) — where a row count
    would be fabricated. `None` means the attribute is left off the span
    (`traced_read` only sets it when this returns a number).
    """
    if value is None:
        return 0
    try:
        return len(value)  # type: ignore[arg-type]
    except TypeError:
        return None


async def traced_read(
    store: str, method: str, coro: Awaitable[T],
    *, count: Callable[[T], int | None] | None = None,
) -> T:
    """Await `coro` — ONE store read — under `store.<store>.<method>`, with
    `nora.store.duration_ms` and (where the result is sized)
    `nora.store.row_count` recorded on success.

    `count`, when given, replaces `_row_count` as how the row count is
    derived from the result, for a result `_row_count` cannot read.
    `MemoryStore.representation` answers a `Recollection`, not a sized
    collection, so a caller passes `count=lambda r: len(r.conclusions)`.

    This is the one timing-and-naming wrapper for store-port reads on a turn's
    critical path (`nora.engagement.context.TranscriptInjection` and
    `nora.app.runtime`'s Dreamer cursor reads), so an unbounded or slow read is
    visible.

    **The failure path is `span`'s, not this function's.** `coro` raising
    propagates out of the `with span(...)` block before `annotate` runs, so
    `span`'s `BaseException` handler (record, `ERROR` status, re-raise) is what
    a failing read produces; this wrapper adds no `except` of its own.

    Read attributes are available when the read completes.
    """
    started = time.perf_counter()
    with span(f"store.{store}.{method}"):
        result = await coro
        attrs: dict[str, object] = {
            "nora.store.duration_ms": round((time.perf_counter() - started) * 1000, 3),
        }
        rows = count(result) if count is not None else _row_count(result)
        if rows is not None:
            attrs["nora.store.row_count"] = rows
        annotate(**attrs)
        return result


def capture_context() -> Context:
    """The current trace context, to be re-`attached` on whatever task picks the
    work up later. Never raises; an empty `Context` is the degraded answer.

    **`asyncio.create_task` copies contextvars.** OTel's context is a
    contextvar, so a task inherits whatever span was current at `create_task`
    time. On the tag path that inheritance is wrong: a QUEUED tag is spawned by
    `ConversationSlots.release_and_dispatch`, which runs in the PREVIOUS turn's
    `finally`, inside that turn's own span. Left alone, the queued tag's spans
    would nest under the tag before it in the queue, reading as a causal
    relation that does not exist.

    So the context is captured where the tag was ADMITTED and attached where it
    RUNS, and `attached` replaces the ambient context wholesale rather than
    adding to it.
    """
    try:
        return otel_context.get_current()
    except Exception:
        log.debug("trace context could not be captured", exc_info=True)
        return Context()


def trace_attributes(ctx, doctrine) -> dict:
    """Provenance only — never message content (see the dedicated test for this).

    `note_index_entries` is a COUNT: how many notes were in front of her on
    this turn, without saying what any of them is. It is the one fact a turn
    with NO notes cannot otherwise report in its trace. It is the per-turn
    counterpart of `nora_note_index_entries`: the gauge says what the notebook
    holds NOW, this says what THIS turn saw.

    Stamped on every span in the turn (Strands applies these to the agent span
    and each tool/model child), so filtering Langfuse to «turns that saw an
    empty notebook» costs no new instrumentation at the call sites.
    """
    return {
        "tag_id": ctx.tag_id,
        "conversation_id": ctx.message.conversation_id,
        "doctrine_sha256": doctrine.sha256,
        "note_index_entries": len(ctx.notes),
    }
