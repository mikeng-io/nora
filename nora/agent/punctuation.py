"""Normalize punctuation at the request boundary so model inputs follow the same convention as
authored prose. Only what the model is sent changes, never what is stored or delivered."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import aclosing, asynccontextmanager
from typing import Any

from strands.models.openai import OpenAIModel

from nora.domain.prompt import undash as undash

from .eval_span import capture_active
from .replay_capture import model_attempt
from .run_budget_transport import bounded_http_client, gate_client
from .tool_begun import HeardClient
from .usage_spans import usage_cancelled

#: Replayed as they were: her past tool calls, and reasoning, which AWS wants back unmodified.
_VERBATIM = ("tool_calls", "arguments", "toolUse", "reasoningContent")


def _clean(value: Any) -> Any:
    """Preserve historical tool arguments verbatim because the SDK replays their JSON."""
    if isinstance(value, str):
        return undash(value)
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, dict):
        return {k: (v if k in _VERBATIM else _clean(v))
                for k, v in value.items()}
    return value


class DashFreeOpenAIModel(OpenAIModel):
    """`OpenAIModel` whose request carries no em dash in any text it sends."""

    #: Told each tool's name as its call begins to arrive; for one turn, as the model itself is.
    on_tool_begun: Callable[[str], None] | None = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        from .telemetry import protect_strands_telemetry

        protect_strands_telemetry()
        super().__init__(*args, **kwargs)

    def format_request(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        request = super().format_request(*args, **kwargs)
        for key in ("messages", "tools"):
            if key in request:
                request[key] = _clean(request[key])
        return request

    async def structured_output(self, output_model, prompt, system_prompt=None, **kwargs):
        """A direct parse call still gets its own explicit model span."""
        from .telemetry import forward_structured_output

        async for event in forward_structured_output(
            super().structured_output,
            output_model,
            prompt,
            system_prompt=system_prompt,
            model_id=self.config.get("model_id", ""),
            **kwargs,
        ):
            yield event

    def _resolve_client_args(self) -> dict[str, Any]:
        from nora.domain.run_budget import active_run_budget

        args = dict(super()._resolve_client_args())
        bounded = bounded_http_client(args.get("http_client"))
        if bounded is not None:
            args["http_client"] = bounded
        if active_run_budget.get() is not None:
            args["max_retries"] = 0
        return args

    @asynccontextmanager
    async def _get_client(self):
        async with super()._get_client() as client:
            yield HeardClient(gate_client(client), self.on_tool_begun)

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):
        from .telemetry import (
            active_model_span,
            end_raw_model_span,
            end_raw_model_span_with_error,
            protect_strands_telemetry,
            start_raw_model_span,
            use_model_span,
        )

        protect_strands_telemetry()
        events = super().stream(messages, tool_specs, system_prompt, **kwargs)
        if not capture_active() or active_model_span():
            try:
                async with aclosing(events):
                    async for event in events:
                        yield event
            except asyncio.CancelledError as exc:
                usage_cancelled(exc)
                raise
            return

        owner = start_raw_model_span(
            messages=messages, model_id=self.config.get("model_id", ""),
            system_prompt=system_prompt)
        content = []
        stop = ""
        usage = {}
        try:
            async with aclosing(events):
                with model_attempt(), use_model_span(owner):
                    event = await anext(events, None)
                while event is not None:
                    if text := event.get("contentBlockDelta", {}).get("delta", {}).get("text"):
                        content.append(text)
                    if reason := event.get("messageStop", {}).get("stopReason"):
                        stop = reason
                    if "metadata" in event:
                        usage = event["metadata"].get("usage", {})
                    yield event
                    with use_model_span(owner):
                        event = await anext(events, None)
            end_raw_model_span(
                span=owner, content="".join(content), finish_reason=stop,
                input_tokens=usage.get("inputTokens"), output_tokens=usage.get("outputTokens"),
                total_tokens=usage.get("totalTokens"))
        except BaseException as exc:
            end_raw_model_span_with_error(span=owner, error_message=type(exc).__name__,
                                          exception=exc)
            raise
