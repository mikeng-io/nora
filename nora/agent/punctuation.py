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

from contextlib import nullcontext
from typing import Any

from opentelemetry import trace
from strands.models.openai import OpenAIModel

from nora.domain.prompt import undash as undash

from .replay_capture import client_capture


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

    def format_request(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        request = super().format_request(*args, **kwargs)
        for key in ("messages", "tools"):
            if key in request:
                request[key] = _clean(request[key])
        return request

    async def structured_output(self, output_model, prompt, system_prompt=None, **kwargs):
        """A direct parse call still gets its own explicit model span."""
        from .replay_capture import current_wire_response
        from .telemetry import (
            end_raw_model_span,
            end_raw_model_span_with_error,
            start_raw_model_span,
        )

        span = start_raw_model_span(
            messages=prompt,
            model_id=self.config.get("model_id", ""),
            system_prompt=system_prompt,
        )
        output = None
        try:
            with trace.use_span(span, end_on_exit=False) if span is not None else nullcontext():
                async for event in super().structured_output(
                    output_model, prompt, system_prompt=system_prompt, **kwargs
                ):
                    if "output" in event:
                        output = event["output"]
                    yield event
        except Exception as exc:
            end_raw_model_span_with_error(
                span=span, error_message=str(exc) or type(exc).__name__, exception=exc
            )
            raise
        wire = current_wire_response() or {}
        choices = wire.get("choices") or []
        message = choices[0].get("message", {}) if choices else {}
        usage = wire.get("usage") or {}
        content = message.get("content") or (
            output.model_dump_json() if hasattr(output, "model_dump_json") else str(output or "")
        )
        end_raw_model_span(
            span=span,
            content=content,
            finish_reason=choices[0].get("finish_reason", "") if choices else "",
            input_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("completion_tokens"),
            total_tokens=usage.get("total_tokens"),
        )

    def _resolve_client_args(self) -> dict[str, Any]:
        from nora.domain.run_budget import active_run_budget

        from .run_budget_transport import bounded_http_client

        args = dict(super()._resolve_client_args())
        bounded = bounded_http_client(args.get("http_client"))
        if bounded is not None:
            args["http_client"] = bounded
        if active_run_budget.get() is not None:
            args["max_retries"] = 0
        return args

    def _get_client(self):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def captured():
            async with (
                super(DashFreeOpenAIModel, self)._get_client() as client,
                client_capture(client) as selected,
            ):
                yield selected
        return captured()
