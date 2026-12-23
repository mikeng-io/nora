"""Gate every HTTP attempt on the final wire body and reconcile spend from the response."""

from __future__ import annotations

import asyncio
import functools
import json
from collections.abc import AsyncIterator, Iterable
from contextlib import nullcontext, suppress
from contextvars import ContextVar
from typing import Any, Self

import httpx
import httpx2

from nora.domain.model_spending import Held, ModelSpending, SpendingRefusedError, no_model_ran
from nora.domain.run_budget import (
    RunBudget,
    RunBudgetError,
    active_run_budget,
)

from .eval_span import capture_active
from .replay_capture import WireAttempt, current_attempt, model_attempt, record_served_headers

BOUNDED_RESPONSE_HEADERS = "nora.bounded_response_headers"
#: A request extension: a non-2xx response without usage is charged at its
#: reservation ceiling and returned, instead of latching the whole run spent.
#: The caller must treat that response as a failed call.
CHARGE_ERROR_RESPONSES = "nora.bounded_charge_error_responses"
#: Failures from before the request left, so no model ran.
_NEVER_CONNECTED = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout,
                    httpx2.ConnectError, httpx2.ConnectTimeout, httpx2.PoolTimeout)


def _usage_counts(usage: Any) -> tuple[int, int] | None:
    """Accept strict integer usage from mappings or objects, leaving absent counts unknown."""
    if usage is None:
        return None
    get: Any = (usage.get if isinstance(usage, dict)
                else lambda k, d=None: getattr(usage, k, d))
    inp, out = get("prompt_tokens"), get("completion_tokens")
    if inp is None and out is None:
        return None
    return (inp, out)  # strictness is reconcile's job, not extraction's


def _check_body_shape(body: dict[str, Any], budget: RunBudget) -> None:
    """Reject content shapes the run budget cannot measure before dispatch."""
    messages = body.get("messages")
    if messages is None:
        return
    if not isinstance(messages, list):
        raise budget._fail(
            "run budget: non-list messages — unsupported input shape")
    for msg in messages:
        if not isinstance(msg, dict):
            raise budget._fail(
                "run budget: non-dict message — unsupported input shape")
        content = msg.get("content")
        if content is None or isinstance(content, str):
            continue
        if isinstance(content, list) and all(
                isinstance(p, dict) and (
                    p.get("type") == "text"
                    or (p.get("type") == "image_url"
                        and budget.max_input_tokens is None
                        and isinstance(p.get("image_url"), dict)))
                for p in content):
            continue
        # Latches the budget: a shape that only raised would let the run report success over a
        # request the budget never understood.
        raise budget._fail(
            "run budget: unsupported message part — admitted shapes are "
            "text and, while input is measured not capped, image_url")


def _declared_ceiling(body: dict[str, Any]) -> int | None:
    """Return None for unbounded or conflicting output caps because precedence is ambiguous."""
    ceilings = [v for k in ("max_tokens", "max_completion_tokens")
                if type(v := body.get(k)) is int and v > 0]
    return ceilings[0] if len(ceilings) == 1 else None


class _BoundedStream:
    """An `aiter_bytes` source that bounds each chunk by the remaining
    deadline, reconciles terminal SSE usage, and releases the attempt's
    reservation exactly once on any ending — success or not."""

    def __init__(self, inner: Any, budget: RunBudget, reservation: int) -> None:
        self._inner, self._budget, self._reservation = inner, budget, reservation
        self._done = False
        self._usage: tuple[int, int] | None = None

    async def __aiter__(self) -> AsyncIterator[bytes]:
        if self._done:
            # OpenAI 3 drains SSE responses a second time. Skip settled bodies to avoid charging
            # twice.
            return
        budget = self._budget
        saw_done = False
        pending = b""
        try:
            if hasattr(self._inner, "__aiter__"):
                it = self._inner.__aiter__()
            else:
                sync_it = iter(self._inner)

                async def _adapted() -> AsyncIterator[bytes]:
                    for item in sync_it:
                        yield item
                it = _adapted()
            while True:
                left = budget.remaining()
                if left is not None and left <= 0:
                    raise budget._fail(
                        "run budget: deadline during stream")
                try:
                    if left is not None:
                        chunk = await asyncio.wait_for(it.__anext__(), left)
                    else:
                        chunk = await it.__anext__()
                except StopAsyncIteration:
                    if pending.strip():
                        for line in pending.splitlines():
                            if line.startswith(b"data:"):
                                line = line[len(b"data:"):].strip()
                                if line == b"[DONE]":
                                    saw_done = True
                    break
                pending += chunk
                while b"\n\n" in pending:
                    event, pending = pending.split(b"\n\n", 1)
                    for line in event.splitlines():
                        if not line.startswith(b"data:"):
                            continue
                        line = line[len(b"data:"):].strip()
                        if not line:
                            continue
                        if line == b"[DONE]":
                            saw_done = True
                            continue
                        try:
                            parsed = json.loads(line)
                        except ValueError:
                            continue
                        found = _usage_counts(parsed.get("usage"))
                        if found is not None:
                            self._usage = found
                if saw_done:
                    # The consumer may never ask for another chunk once it
                    # sees [DONE] in these bytes — reconcile and release
                    # BEFORE this yield, not after it.
                    self._settle()
                yield chunk
                if saw_done:
                    return
            self._settle()
        finally:
            with suppress(RunBudgetError):
                self._settle(interrupted=True)
            close = getattr(self._inner, "aclose", None)
            if close is not None:
                with suppress(Exception):
                    await close()

    def _settle(self, *, interrupted: bool = False) -> None:
        if self._done:
            return
        self._done = True
        budget = self._budget
        try:
            if self._usage is not None:
                budget.reconcile(input_tokens=self._usage[0], output_tokens=self._usage[1])
            elif interrupted:
                budget.charge_indeterminate(self._reservation)
            else:
                raise budget._fail("run budget: stream ended without usage")
        finally:
            budget.release(self._reservation)

    async def aclose(self) -> None:
        with suppress(RunBudgetError):
            self._settle(interrupted=True)
        close = getattr(self._inner, "aclose", None)
        if close is not None:
            await close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class _CapturedStream:
    def __init__(self, response: Any, attempt: WireAttempt | _ChargedStream) -> None:
        self.inner = response.stream
        self.iterator = aiter(self.inner)
        self.attempt = attempt
        self.body = bytearray()
        # A stream prevents HTTPX from decoding and flushing an empty body here.
        decoder_response = type(response)(
            response.status_code, headers=response.headers, stream=self.inner,
        )
        self.decoder = decoder_response._get_content_decoder()
        self.done = False
        self.closed = False
        self.decoder_flushed = False

    def _record_decoded(self, chunks: bytes | Iterable[bytes]) -> None:
        # HTTPX returns bytes. HTTPX2 yields decoded chunks.
        for chunk in (chunks,) if isinstance(chunks, bytes) else chunks:
            self.body.extend(chunk)

    def _flush_decoder(self) -> None:
        if not self.decoder_flushed:
            self.decoder_flushed = True
            self._record_decoded(self.decoder.flush())

    async def __aiter__(self) -> AsyncIterator[bytes]:
        if self.done or self.closed:
            return
        try:
            async for chunk in self.iterator:
                self._record_decoded(self.decoder.decode(chunk))
                yield chunk
            self._flush_decoder()
            self.done = True
            self.attempt.finish(bytes(self.body))
        except GeneratorExit:
            raise
        except BaseException as exc:
            self.attempt.finish(bytes(self.body), error=exc)
            raise

    async def aclose(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            await self.inner.aclose()
            if not self.attempt.finished:
                self._flush_decoder()
        except BaseException as exc:
            self.attempt.finish(bytes(self.body), error=exc)
            raise
        self.attempt.finish(bytes(self.body), complete=self.done)


def _output_tokens(usage: dict[str, Any]) -> Any:
    """Every token the model wrote, the larger of two readings."""
    # Some providers leave reasoning out of `completion_tokens` and show it only in the total or
    # in a field of its own.
    written, details = usage.get("completion_tokens"), usage.get("completion_tokens_details")
    if type(written) is not int:
        return None
    reasoning = details.get("reasoning_tokens") if isinstance(details, dict) else None
    apart = written + reasoning if type(reasoning) is int and reasoning > written else written
    total, prompt = usage.get("total_tokens"), usage.get("prompt_tokens")
    if type(total) is int and type(prompt) is int:
        return max(apart, total - prompt)
    return apart


def _spent_tokens(body: bytes) -> dict[str, Any] | None:
    """The usage an answer reports: a stream's last `data:` line holding one, or the JSON body's."""
    lines = [line[len(b"data:"):] for line in body.splitlines() if line.startswith(b"data:")]
    for raw in reversed(lines or [body]):
        try:
            parsed = json.loads(raw)
        except ValueError:
            continue
        usage = parsed.get("usage") if isinstance(parsed, dict) else None
        if isinstance(usage, dict):
            details = usage.get("prompt_tokens_details")
            cached = details.get("cached_tokens") if isinstance(details, dict) else None
            return {"input_tokens": usage.get("prompt_tokens"),
                    "output_tokens": _output_tokens(usage), "cached_tokens": cached or 0}
    return None


class _ChargedStream:
    """Passes an answer on and, once it is whole, settles its cost from its usage. A stream may
    report running usage, so one cut short stays at its largest cost."""

    def __init__(self, response: Any, spending: ModelSpending, held: Held) -> None:
        self._spending, self._held = spending, held
        self._body: bytes | None = None
        self._whole = self._settled = False
        self._read = _CapturedStream(response, self)

    @property
    def finished(self) -> bool:
        return self._body is not None

    def finish(self, body: bytes = b"", *, error: BaseException | None = None,
               complete: bool = True) -> None:
        self._body = body
        self._whole = (error is None and complete) or any(
            line.startswith(b"data:") and line[len(b"data:"):].strip() == b"[DONE]"
            for line in body.splitlines())

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for chunk in self._read:
            yield chunk
        await self._settle()

    async def aclose(self) -> None:
        try:
            await self._read.aclose()
        finally:
            await self._settle()

    async def _settle(self) -> None:
        if self._settled or self._body is None:
            return
        self._settled = True
        if self._whole and (tokens := _spent_tokens(self._body)) is not None:
            await self._spending.settle(self._held, **tokens)


async def _send(inner: Any, request: Any, spending: ModelSpending | None) -> Any:
    """Send one attempt, first admitted by the month's spending limit when there is one."""
    if spending is None:
        return await inner.handle_async_request(request)
    raw = await request.aread()
    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    body = body if isinstance(body, dict) else {}
    held = await spending.admit(
        model=body.get("model"), input_bytes=len(raw), output_ceiling=_declared_ceiling(body))
    if held is None:
        return await inner.handle_async_request(request)
    try:
        response = await inner.handle_async_request(request)
    except _NEVER_CONNECTED:
        await spending.give_back(held)
        raise
    if no_model_ran(response.status_code):
        await spending.give_back(held)
    elif hasattr(response, "_content"):
        if (tokens := _spent_tokens(response.content)) is not None:
            await spending.settle(held, **tokens)
    else:
        response.stream = _as_stream(response, _ChargedStream(response, spending, held))
    return response


async def _dispatch(inner: Any, request: Any, spending: ModelSpending | None) -> Any:
    if not capture_active():
        response = await _send(inner, request, spending)
        record_served_headers(response)
        return response
    body = await request.aread()
    with model_attempt() if current_attempt() is None else nullcontext():
        attempt = WireAttempt(request, body)
    try:
        response = await _send(inner, request, spending)
    except BaseException as exc:
        attempt.finish(error=exc)
        raise
    attempt.received(response, record_served_headers(response))
    if hasattr(response, "_content"):
        attempt.finish(response.content)
    else:
        response.stream = _as_stream(response, _CapturedStream(response, attempt))
    return response


def _as_stream(response: Any, source: _CapturedStream | _ChargedStream) -> Any:
    """`source` as the stream type of the library the response came from."""
    return type("_Observed", (_async_stream_base(response),), {
        "__aiter__": lambda _: source.__aiter__(),
        "aclose": lambda _: source.aclose(),
    })()


def _async_stream_base(response: Any) -> type:
    if isinstance(response, httpx2.Response):
        return httpx2.AsyncByteStream
    return httpx.AsyncByteStream


class _CaptureTransport:
    def __init__(self, inner: Any, spending: ModelSpending | None = None) -> None:
        self._inner, self._spending = inner, spending

    async def handle_async_request(self, request: Any) -> Any:
        return await _dispatch(self._inner, request, self._spending)

    async def aclose(self) -> None:
        await self._inner.aclose()

    async def __aenter__(self) -> Self:
        await self._inner.__aenter__()
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self._inner.__aexit__(*args)


class _HttpxCaptureTransport(_CaptureTransport, httpx.AsyncBaseTransport):
    pass


class _Httpx2CaptureTransport(_CaptureTransport, httpx2.AsyncBaseTransport):
    pass


class _BoundedTransport(httpx.AsyncBaseTransport):
    """`httpx` transport wrapper: one admission per HTTP attempt,
    measured on the FINAL wire body; usage reconciled from the real
    response, with a reservation charge for interrupted attempts."""

    def __init__(
        self, inner: Any, budget: RunBudget, spending: ModelSpending | None = None,
    ) -> None:
        self._inner, self._budget, self._spending = inner, budget, spending

    async def handle_async_request(self, request: Any) -> Any:
        budget = self._budget
        raw = request.content or b""
        try:
            body = json.loads(raw) if raw else {}
        except ValueError as exc:
            raise budget._fail(
                "run budget: non-JSON request body — unsupported shape"
            ) from exc
        if not isinstance(body, dict):
            raise budget._fail("run budget: non-object request body — unsupported shape")
        _check_body_shape(body, budget)
        ceiling = _declared_ceiling(body)
        if ceiling is None:
            raise budget._fail(
                "run budget: request declares no valid output ceiling — "
                "max_tokens/max_completion_tokens must be a positive "
                "integer on the final wire body")
        reservation = budget.admit(
            input_bytes=len(raw),
            declared_output_tokens=ceiling)
        left = budget.remaining()
        try:
            if left is not None:
                response = await asyncio.wait_for(
                    _dispatch(self._inner, request, self._spending), left)
            else:
                response = await _dispatch(self._inner, request, self._spending)
        except SpendingRefusedError:
            budget.release(reservation)  # it never left, so it wrote nothing
            raise
        except BaseException:
            budget.charge_indeterminate(reservation)
            budget.release(reservation)
            raise
        # Response provenance remains available if reading or reconciling fails.
        request.extensions[BOUNDED_RESPONSE_HEADERS] = response.headers
        content_type = response.headers.get("content-type", "")
        if "event-stream" in content_type:
            stream = getattr(response, "stream", None)
            if stream is None:
                budget.charge_indeterminate(reservation)
                budget.release(reservation)
                raise RunBudgetError("run budget: stream without a body")
            # The bound stream subclasses whichever base the inner
            # transport answered with — the SDK's default client is
            # httpx2, an injected client httpx.
            wrap = _BoundedStream(stream, budget, reservation)

            async def _aiter(_self: Any) -> AsyncIterator[bytes]:
                async for chunk in wrap:
                    yield chunk

            async def _aclose(_self: Any) -> None:
                await wrap.aclose()

            bound = type("_Bound", (_async_stream_base(response),),
                         {"__aiter__": _aiter, "aclose": _aclose})
            try:
                # A fresh response carrying only the bounded stream: a
                # buffered `._content` would let `aiter_bytes` skip the
                # stream — and the reconcile — entirely.
                return type(response)(
                    status_code=response.status_code,
                    headers=response.headers,
                    stream=bound(),
                    request=request)
            except (AttributeError, TypeError) as exc:
                budget.charge_indeterminate(reservation)
                budget.release(reservation)
                raise RunBudgetError(
                    "run budget: unwrappable stream response") from exc
        return await self._read_bounded_response(
            response, reservation,
            charge_errors=bool(request.extensions.get(CHARGE_ERROR_RESPONSES)))

    async def _read_bounded_response(self, response: Any,
                                     reservation: int, *, charge_errors: bool = False) -> Any:
        budget = self._budget
        try:
            try:
                left = budget.remaining()
                if left is not None and left <= 0:
                    raise budget._fail("run budget: deadline during response")
                if left is not None:
                    raw_body = await asyncio.wait_for(response.aread(), left)
                else:
                    raw_body = await response.aread()
            except BaseException:
                budget.charge_indeterminate(reservation)
                raise
            try:
                parsed = json.loads(raw_body)
            except ValueError:
                parsed = None
            usage = _usage_counts(
                parsed.get("usage") if isinstance(parsed, dict) else None)
            status = getattr(response, "status_code", None)
            if usage is None and charge_errors and not (
                    isinstance(status, int) and 200 <= status < 300):
                budget.charge_indeterminate(reservation)
                return response
            if usage is None:
                # a non-2xx/error or non-JSON body must surface its real
                # diagnosis in the latched reason — never pretend the
                # spend measured tokens it never received
                status = getattr(response, "status_code", "?")
                ctype = response.headers.get("content-type", "?")
                snippet = raw_body[:160].decode("utf-8", "replace")
                raise budget._fail(
                    "run budget: response carried no usage"
                    f" (status={status} content-type={ctype}"
                    f" body={snippet!r})")
            budget.reconcile(input_tokens=usage[0], output_tokens=usage[1])
        finally:
            budget.release(reservation)
        return response

    async def aclose(self) -> None:
        close = getattr(self._inner, "aclose", None)
        if close is not None:
            await close()

    async def __aenter__(self) -> Any:
        enter = getattr(self._inner, "__aenter__", None)
        if enter is not None:
            await enter()
        return self

    async def __aexit__(self, *args: Any) -> None:
        exit_ = getattr(self._inner, "__aexit__", None)
        if exit_ is not None:
            await exit_(*args)


# Share the run's transport with SDK-created clients and clear it with the budget so no request
# escapes accounting.
injected_transport_client: ContextVar[Any] = ContextVar(
    "injected_transport_client", default=None)


def _wrap(inner: Any, budget: RunBudget | None, spending: ModelSpending | None = None) -> Any:
    """One wrapper per transport. A spending limit it already asks stays when none is given."""
    if isinstance(inner, _BoundedTransport | _CaptureTransport):
        spending = spending or inner._spending
        if getattr(inner, "_budget", None) is budget and inner._spending is spending:
            return inner
        inner = inner._inner
    if budget is not None:
        return _BoundedTransport(inner, budget, spending)
    wrapper = (_Httpx2CaptureTransport if isinstance(inner, httpx2.AsyncBaseTransport)
               else _HttpxCaptureTransport)
    return wrapper(inner, spending)


def _wrap_transports(
    client: Any, budget: RunBudget | None, spending: ModelSpending | None = None,
) -> None:
    client._transport = _wrap(client._transport, budget, spending)
    for pattern, transport in client._mounts.items():
        if transport is not None:
            client._mounts[pattern] = _wrap(transport, budget, spending)


def bounded_http_client(existing: Any = None) -> Any:
    """Resolve an SDK-owned pool and wrap its actual transport selection."""
    budget = active_run_budget.get()
    if budget is None and not capture_active():
        return existing
    if existing is None:
        injected = injected_transport_client.get()
        if injected is None and budget is None:
            from openai import DefaultAsyncHttpxClient

            existing = DefaultAsyncHttpxClient()
        elif injected is None:
            existing = httpx.AsyncClient(transport=httpx.AsyncHTTPTransport())
        else:
            existing = type(injected)(
                transport=injected._transport,
                mounts={key.pattern: value for key, value in injected._mounts.items()},
                follow_redirects=injected.follow_redirects,
            )
    _wrap_transports(existing, budget)
    return existing


async def gated_create(budget: RunBudget, create: Any,
                       *args: Any, **kwargs: Any) -> Any:
    """Refuse spent or expired runs before the SDK constructs a request."""
    budget.would_admit()
    _check_body_shape(kwargs, budget)
    return await create(*args, **kwargs)


def gate_client(client: Any, spending: ModelSpending | None = None) -> Any:
    """Wrap every HTTP attempt in the run budget and the month's spending limit. A run budget also
    disables SDK retries so one call costs one attempt. Refuse clients whose transport cannot be
    reached."""
    budget = active_run_budget.get()
    inner_client = getattr(client, "_client", None)
    if inner_client is None or getattr(inner_client, "_transport", None) is None:
        if budget is None and spending is None:
            return client
        raise RunBudgetError(
            "run budget: client transport unreachable — refusing "
            "to leave an SDK client ungated")
    if (budget is None and spending is None
            and isinstance(inner_client._transport, _BoundedTransport)):
        return client
    already_bounded = (budget is not None
                       and getattr(inner_client._transport, "_budget", None) is budget)
    _wrap_transports(inner_client, budget, spending)
    if budget is None or already_bounded:
        return client
    client.max_retries = 0
    for resource in (client.chat.completions, client.beta.chat.completions):
        for method in ("create", "parse"):
            fn = getattr(resource, method, None)
            if fn is not None:
                setattr(resource, method, functools.partial(gated_create, budget, fn))
    return client
