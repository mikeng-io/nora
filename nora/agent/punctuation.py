"""No em dash reaches the model: `DashFreeOpenAIModel`.

**Why this is a transport concern and not a doctrine one.** `voice.md` tells
her the em dash is written-language and marketing-copy punctuation, and a
rule alone does not stop it: she copies what she reads. The tool schemas she
reads every turn, and her own earlier messages in the transcript (the most
same-register specimen in front of her), carry em dashes, and a reply written
with a dash becomes a transcript line that demonstrates the dash to the next
turn. Removing the dash from everything she reads breaks that loop; the rule
alone does not.

**One place, because the sources are many and keep growing.** Tool
docstrings, block descriptions, her notes and peer cards (which models wrote),
fetched pages and her own history all feed the same request. Cleaning each
source is a diff per source and a regression per new one; normalising the
request is one function with one test
(`tests/unit/test_punctuation.py`). It changes punctuation only: a pause in a
Cantonese line becomes the full-width comma `voice.md` asks for, and in any
other text a comma. Nothing she reads loses a word.

It rewrites what the MODEL is sent, never what is stored or delivered: the
audit rows, the transcript table and every outbound message are untouched.
"""

from __future__ import annotations

from contextlib import aclosing, asynccontextmanager
from typing import Any

from strands.models.openai import OpenAIModel

from nora.domain.prompt import undash as undash

from .eval_span import capture_active
from .replay_capture import model_attempt
from .run_budget_transport import bounded_http_client, gate_client


def _clean(value: Any) -> Any:
    """Every string in a request-shaped structure, recursively.

    Tool-call ARGUMENTS in assistant history are skipped: they are JSON the
    model wrote and the SDK replays verbatim, and a reply already sent is not
    a thing to re-punctuate. Only what she READS is cleaned.
    """
    if isinstance(value, str):
        return undash(value)
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, dict):
        return {k: (v if k in ("tool_calls", "arguments") else _clean(v))
                for k, v in value.items()}
    return value


class DashFreeOpenAIModel(OpenAIModel):
    """`OpenAIModel` whose request carries no em dash in any text it sends."""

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
            yield gate_client(client)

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
            async with aclosing(events):
                async for event in events:
                    yield event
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
