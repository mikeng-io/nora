"""Nora's agent models on Amazon Bedrock's Converse API. The SDK's `BedrockModel` speaks the
protocol; this adds what the chat-completions path guarantees. A model keeps the same neutral
`params` as that path, so the guards that change a tool choice work on either."""

from __future__ import annotations

import asyncio
import functools
import json
import os
import re
import threading
from collections.abc import AsyncGenerator, Mapping
from contextlib import aclosing
from contextvars import ContextVar
from typing import Any

import boto3
import botocore.session
from botocore.config import Config as BotocoreConfig
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    ConnectTimeoutError,
    EndpointConnectionError,
    HTTPClientError,
)
from botocore.exceptions import ConnectionError as BotocoreConnectionError
from strands.models.bedrock import BedrockModel
from strands.types.exceptions import ContextWindowOverflowException, ModelThrottledException

from nora.domain.model_spending import Held, ModelSpending, SpendingRefusedError, no_model_ran
from nora.domain.run_budget import RunBudget, RunBudgetError, active_run_budget

from .bedrock_models import ModelChoiceError, ModelFacts, facts_for
from .punctuation import _clean

CONNECT_TIMEOUT_SECONDS = 5
#: How long a sending thread waits for the event loop to admit its request.
ADMISSION_TIMEOUT_SECONDS = 30


class CallEndedError(RuntimeError):
    """The model call was cancelled before its request was sent."""


class BedrockCallError(RuntimeError):
    """A failed call, in words that hold nothing from the request or the sign-in."""


class _Call:
    """One model call: when it is over, and what its HTTP attempts owe the run budget and the
    month's spending. It stands in for the SDK's cancel signal, which is how the sending thread
    reaches it."""

    def __init__(self, outer: threading.Event | None, *, model_id: str,
                 spending: ModelSpending | None) -> None:
        self._outer = outer
        self._over = threading.Event()
        self._loop = asyncio.get_running_loop()
        self._budget: RunBudget | None = active_run_budget.get()
        self._reservation: int | None = None
        self._model_id, self._spending = model_id, spending
        self._held: Held | None = None

    def is_set(self) -> bool:
        return self._over.is_set() or (self._outer is not None and self._outer.is_set())

    def before_send(self, body: bytes) -> None:
        """Runs in the sending thread, once per HTTP attempt; raising stops the attempt."""
        if self.is_set():
            raise CallEndedError("the model call ended before its request was sent")
        if self._budget is not None or self._spending is not None:
            # The budget is not thread-safe, so its arithmetic stays on the event loop.
            asyncio.run_coroutine_threadsafe(
                self._admit(body), self._loop,
            ).result(ADMISSION_TIMEOUT_SECONDS)

    async def _admit(self, body: bytes) -> None:
        if self.is_set():
            raise CallEndedError("the model call ended before its request was admitted")
        self._charge_unfinished()
        ceiling = (json.loads(body).get("inferenceConfig") or {}).get("maxTokens")
        ceiling = ceiling if type(ceiling) is int and ceiling > 0 else None
        if (budget := self._budget) is not None:
            if ceiling is None:
                raise budget._fail("run budget: request declares no valid output ceiling")
            self._reservation = budget.admit(
                input_bytes=len(body), declared_output_tokens=ceiling)
        if self._spending is not None:
            try:
                self._held = await self._spending.admit(
                    model=self._model_id, input_bytes=len(body), output_ceiling=ceiling)
            except SpendingRefusedError:
                if self._budget is not None and self._reservation is not None:
                    self._budget.release(self._reservation)  # it never left: nothing was written
                    self._reservation = None
                raise
            if self.is_set():
                await self.turned_away()
                raise CallEndedError("the model call ended while its request was admitted")

    async def next_event(self, events: AsyncGenerator[Any, None]) -> Any:
        """The next stream event, or None at the end, inside the run budget's deadline."""
        left = self._budget.remaining() if self._budget is not None else None
        if self._budget is None or left is None:
            return await anext(events, None)
        try:
            return await asyncio.wait_for(anext(events, None), left)
        except TimeoutError:
            raise self._budget._fail("run budget: deadline during stream") from None

    async def settle_spending(self, usage: Mapping[str, Any]) -> None:
        """The month's count, from AWS's own usage: it reports cached tokens apart."""
        held, self._held = self._held, None
        if self._spending is not None and held is not None:
            await self._spending.settle(
                held, input_tokens=_whole_input(usage)["inputTokens"],
                output_tokens=usage["outputTokens"],
                cached_tokens=usage.get("cacheReadInputTokens") or 0)

    async def turned_away(self) -> None:
        """The request was refused, or never reached AWS, so no model ran."""
        held, self._held = self._held, None
        if self._spending is not None and held is not None:
            await self._spending.give_back(held)

    def settle(self, usage: Mapping[str, Any]) -> None:
        if self._budget is None or self._reservation is None:
            return
        reservation, self._reservation = self._reservation, None
        try:
            self._budget.reconcile(
                input_tokens=usage["inputTokens"], output_tokens=usage["outputTokens"])
        finally:
            self._budget.release(reservation)

    def require_settled(self) -> None:
        if self._budget is not None and self._reservation is not None and not self.is_set():
            raise self._budget._fail("run budget: stream ended without usage")

    def finish(self) -> None:
        self._over.set()
        self._charge_unfinished()

    def _charge_unfinished(self) -> None:
        if self._budget is not None and self._reservation is not None:
            self._budget.charge_indeterminate(self._reservation)
            self._budget.release(self._reservation)
            self._reservation = None


_CALL: ContextVar[_Call | None] = ContextVar("bedrock_call", default=None)


def _guard_dispatch(request: Any, *, spending: ModelSpending | None, **_: Any) -> None:
    """botocore's last step before the network: once per HTTP attempt, on its final body."""
    call = _CALL.get()
    if call is not None:
        call.before_send(request.body or b"")
    elif (budget := active_run_budget.get()) is not None:
        # Nothing sent on this client may go uncounted, whoever sends it.
        raise budget._fail("run budget: a Bedrock request outside a model call")
    elif spending is not None:
        raise SpendingRefusedError("model spending: a Bedrock request outside a model call")


def _whole_input(usage: Mapping[str, Any]) -> dict[str, Any]:
    """Count cached tokens as input, as chat completions does; AWS reports them apart."""
    # https://docs.aws.amazon.com/bedrock/latest/userguide/prompt-caching.html
    cached = [usage.get(key) or 0 for key in ("cacheReadInputTokens", "cacheWriteInputTokens")]
    total = usage["inputTokens"] + sum(cached)
    return {**usage, "inputTokens": total, "totalTokens": total + usage["outputTokens"]}


def _is_transient(error: BaseException, status: Any) -> bool:
    """A failure the chat-completions client also retries: no answer, or a server-side one."""
    if isinstance(error, ClientError):
        return isinstance(status, int) and (status in (408, 409, 429) or status >= 500)
    # A bare HTTPClientError is a request that could not be built, such as a malformed token.
    return (isinstance(error, HTTPClientError | BotocoreConnectionError)
            and type(error) is not HTTPClientError)


#: AWS's documented wording for a request field a model does not take. Only the field is quoted.
_UNSUPPORTED_FIELD = re.compile(r"This model doesn't support the ([A-Za-z.]{1,80}) field")


def _safe_error(error: Exception, *, started: bool) -> Exception:
    """The failure retold without its text: AWS and botocore quote headers and request words."""
    known = isinstance(error, ModelThrottledException | ContextWindowOverflowException)
    cause = (error.__cause__ or error) if known else error
    status = None
    text = f"the Bedrock call failed: {type(cause).__name__}"
    if isinstance(cause, ClientError):
        details, meta = cause.response.get("Error", {}), cause.response.get("ResponseMetadata", {})
        status = meta.get("HTTPStatusCode")
        text = (f"Bedrock refused the call: {details.get('Code')} "
                f"(HTTP {status}, request {meta.get('RequestId')})")
        if field := _UNSUPPORTED_FIELD.search(str(details.get("Message"))):
            text += f"; the model does not support {field[1]}"
    safe: Any = BedrockCallError(text)
    if isinstance(error, ContextWindowOverflowException):
        safe = ContextWindowOverflowException(text)
    elif not started and (known or _is_transient(cause, status)):
        # The one error Nora's retry policy retries, inside the turn's own deadline.
        safe = ModelThrottledException(text)
    safe.status_code = status
    return safe.with_traceback(error.__traceback__)


def _tool_choice(choice: Any) -> dict[str, Any]:
    """A neutral choice in Converse's form."""
    if isinstance(choice, dict):
        return {"tool": {"name": choice["function"]["name"]}}
    return {"any": {}} if choice == "required" else {"auto": {}}


class _SharedClient:
    """Hands the SDK the connection's client where it would build one per model."""

    def __init__(self, client: Any) -> None:
        self._client = client
        self.region_name: str = client.meta.region_name

    def client(self, **_: Any) -> Any:
        return self._client


class ConverseModel(BedrockModel):
    """A `BedrockModel` under Nora's guarantees, holding one tag's mutable tool choice."""

    def __init__(self, *, client: Any, facts: ModelFacts, model_id: str,
                 params: dict[str, Any], spending: ModelSpending | None = None) -> None:
        from .telemetry import protect_strands_telemetry

        protect_strands_telemetry()
        self._facts, self._model_id, self._spending = facts, model_id, spending
        self._params: dict[str, Any] = {}
        shared: Any = _SharedClient(client)
        super().__init__(boto_session=shared, model_id=model_id)
        self.update_config(params=params)

    def update_config(self, **model_config: Any) -> None:
        params = model_config.pop("params", None)
        if params is not None:
            facts, effort = self._facts, params["reasoning_effort"]
            facts.check(max_tokens=params["max_tokens"], temperature=params["temperature"],
                        effort=effort, tool_choice=params["tool_choice"])
            self._params = dict(params)
            model_config["max_tokens"] = params["max_tokens"]
            if facts.temperature:
                model_config["temperature"] = params["temperature"]
            if facts.sends_effort and effort != "none":
                model_config["additional_request_fields"] = {
                    "reasoningConfig": {"type": "enabled", "maxReasoningEffort": effort}}
        super().update_config(**model_config)

    def get_config(self) -> Any:
        return {**super().get_config(), "params": dict(self._params)}

    def _rejects_reasoning_block(self, reasoning: Any) -> bool:
        """Never: AWS asks for the text and its signature back unmodified, on every model."""
        # https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_ReasoningTextBlock.html
        return False

    def format_request(self, messages: Any, tool_specs: Any = None,
                       system_prompt_content: Any = None, tool_choice: Any = None,
                       *args: Any, **kwargs: Any) -> dict[str, Any]:
        choice = self._params["tool_choice"]
        if tool_choice is None:
            tool_choice = _tool_choice(choice)
            if choice == "none":
                # Converse has no such choice, so Nora's tools are withheld. The SDK still sends
                # one `noop` tool when the history holds tool blocks, because AWS requires a list.
                tool_specs = None
        request = super().format_request(
            messages, tool_specs, system_prompt_content, tool_choice, *args, **kwargs)
        for key in ("messages", "system", "toolConfig"):
            if key in request:
                request[key] = _clean(request[key])
        return request

    async def stream(self, messages: Any, tool_specs: Any = None,
                     system_prompt: str | None = None, *,
                     cancel_signal: threading.Event | None = None,
                     **kwargs: Any) -> AsyncGenerator[Any, None]:
        call: Any = _Call(cancel_signal, model_id=self._model_id, spending=self._spending)
        started = False
        failure: Exception | None = None
        try:
            async with aclosing(super().stream(
                messages, tool_specs, system_prompt, cancel_signal=call, **kwargs,
            )) as events:
                while (event := await call.next_event(events)) is not None:
                    started = True
                    if usage := event.get("metadata", {}).get("usage"):
                        await call.settle_spending(usage)
                        usage = _whole_input(usage)
                        event = {"metadata": {**event["metadata"], "usage": usage}}
                        call.settle(usage)
                    yield event
            call.require_settled()
        except (RunBudgetError, CallEndedError) as exc:
            exc.__cause__ = exc.__context__ = None
            failure = exc
        except Exception as exc:  # noqa: BLE001 — whatever it is, its text may hold the sign-in
            failure = _safe_error(exc, started=started)
            if not started and (isinstance(exc, EndpointConnectionError | ConnectTimeoutError)
                                or no_model_ran(getattr(failure, "status_code", None) or 0)):
                await call.turned_away()
        finally:
            call.finish()
        # Raised out here so the original is not chained: a log prints the whole chain.
        if failure is not None:
            raise failure

    def _stream(self, callback: Any, *args: Any, **kwargs: Any) -> None:
        """The SDK's worker-thread half: bind this call to every request the thread sends."""
        _CALL.set(next((arg for arg in args if isinstance(arg, _Call)), None))
        super()._stream(callback, *args, **kwargs)


class BedrockConnection:
    """One Region's client, shared by every model built on it."""

    def __init__(self, *, region: str, timeout_seconds: float,
                 spending: ModelSpending | None = None) -> None:
        failed, signed_in = "", bool(os.environ.get("AWS_BEARER_TOKEN_BEDROCK"))
        try:
            core = botocore.session.get_session()
            # Words and sign-in go to AWS only, whatever address the environment or profile names.
            # Set on the session so the role exchange obeys it too.
            core.set_config_variable("ignore_configured_endpoint_urls", True)
            # AWS's client monitoring sends the session token in clear to whatever host it names.
            core.set_config_variable("csm_enabled", False)
            session = boto3.Session(botocore_session=core, region_name=region)
            signed_in = signed_in or session.get_credentials() is not None
            # One attempt: a retry inside botocore would sleep outside the turn's deadline.
            self.client: Any = session.client("bedrock-runtime", config=BotocoreConfig(
                connect_timeout=CONNECT_TIMEOUT_SECONDS, read_timeout=timeout_seconds,
                retries={"total_max_attempts": 1}))
        except BotoCoreError as exc:
            failed = f" ({type(exc).__name__})"
        if failed or not signed_in:
            raise ModelChoiceError(
                f"no AWS sign-in found for the bedrock-converse provider{failed}: give this "
                "process a role, a profile or AWS's own environment variables")
        self.region = region
        self._spending = spending
        self.client.meta.events.register(
            "before-send.bedrock-runtime", functools.partial(_guard_dispatch, spending=spending))

    def model(self, *, model_id: str, params: dict[str, Any]) -> ConverseModel:
        return ConverseModel(client=self.client, facts=facts_for(model_id, self.region),
                             model_id=model_id, params=params, spending=self._spending)

    @property
    def chat(self) -> Any:
        raise RuntimeError(
            "reading pictures, audio and video is not available on a bedrock-converse provider: "
            "name an openai-chat-completions provider in [model_routes.vision]")

    async def close(self) -> None:
        await asyncio.to_thread(self.client.close)
