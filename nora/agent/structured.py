"""A bounded one-shot SDK request for use outside the agent loop."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, TypeVar, cast

from opentelemetry.util.types import AttributeValue
from pydantic import BaseModel
from strands import Agent
from strands.models import Model
from strands.models.openai import OpenAIModel
from strands.types.exceptions import MaxTokensReachedException
from strands.types.traces import AttributeValue as StrandsAttributeValue

from nora.domain.model_spending import ModelSpending

from .factory import MAX_TOKENS_NOTICE_INFIX, MAX_TOKENS_NOTICE_PREFIX
from .punctuation import DashFreeOpenAIModel
from .replay_capture import hooks as replay_hooks
from .span_parity import SpanParityHooks
from .tool_choice import FIRST_CALL

T = TypeVar("T", bound=BaseModel)

# Use distinct names because unnamed Strands agents share a generic trace label.
DEFAULT_STRUCTURED_AGENT_NAME = "structured"


@dataclass(frozen=True)
class StructuredResult:
    """One structured call's answer, in shapes a caller outside this package
    can read without importing `strands` — which is the whole point of the
    boundary this module sits on."""

    #: The validated object serialised as JSON, or `""` when the SDK produced
    #: none. Serialised rather than returned as the model so a caller's own
    #: parser and fail-closed rules stay the ones in force.
    content: str
    # Map budget stops to length so callers recognize truncated output.
    finish_reason: str
    #: `(prompt, completion, total)`, ACCUMULATED across the exchange's turns.
    #: None when the provider reported none — never zeros, which would assert
    #: the call was free.
    usage: tuple[int, int, int] | None


def build_structured_model(
    *, base_url: str, api_key: str, model_id: str, max_tokens: int,
    temperature: float, reasoning_effort: str = "none",
    tool_choice: str = FIRST_CALL, default_headers: dict[str, str] | None = None,
    http_client: Any = None, spending: ModelSpending | None = None,
) -> OpenAIModel:
    """Provide client arguments because the structured model owns its transport."""
    client_args: dict[str, Any] = {"api_key": api_key, "base_url": base_url,
                   **({"default_headers": default_headers} if default_headers else {})}
    if http_client is not None:
        client_args["http_client"] = http_client
    return DashFreeOpenAIModel(
        client_args=client_args,
        spending=spending,
        model_id=model_id,
        params={
            "max_tokens": max_tokens,
            "temperature": temperature,
            "reasoning_effort": reasoning_effort,
            # Declared, never left to the SDK's None: a thinking-mode provider refuses that.
            "tool_choice": tool_choice,
        },
    )


async def ask_structured(
    *, model: Model, prompt: str, schema: type[T], timeout_seconds: float,
    system_prompt: str | None = None,
    agent_name: str = DEFAULT_STRUCTURED_AGENT_NAME,
) -> StructuredResult:
    """Run one bounded tool-free call and return validated output.

    Instructions go in the system role, never glued onto untrusted `prompt`. `agent_name` names the
    trace span by the caller's lane, so a trace filter can tell callers apart."""
    # Fresh per call: model params and agent conversation state are mutable, so a shared agent
    # would let one call's exchange decide the next.
    agent = Agent(model=model, tools=[], callback_handler=None,
                  hooks=[*replay_hooks(), SpanParityHooks()],
                  system_prompt=system_prompt, name=agent_name)
    result = await asyncio.wait_for(
        agent.invoke_async(prompt, structured_output_model=schema),
        timeout=timeout_seconds,
    )
    got: Any = result.structured_output
    accumulated = getattr(getattr(result, "metrics", None), "accumulated_usage", None)
    usage = (
        (
            int(accumulated.get("inputTokens", 0)),
            int(accumulated.get("outputTokens", 0)),
            int(accumulated.get("totalTokens", 0)),
        )
        if accumulated else None
    )
    stop = str(getattr(result, "stop_reason", "") or "")
    return StructuredResult(
        content=got.model_dump_json() if got is not None else "",
        # Unreachable on a real cutoff: unlike `ask_text`, this does not catch
        # `MaxTokensReachedException`; a production caller needs that catch.
        finish_reason="length" if stop == "max_tokens" else stop,
        usage=usage,
    )


async def ask_text(
    *, model: Model, prompt: str, timeout_seconds: float,
    system_prompt: str | None = None,
    agent_name: str = DEFAULT_STRUCTURED_AGENT_NAME,
    trace_attributes: Mapping[str, AttributeValue] | None = None,
) -> StructuredResult:
    """Return raw text from one tool-free call. On cutoff, usage=None means usage was unreported
    even though the SDK has accumulated it."""
    # OTel 1.45 widened AttributeValue; Strands still filters to its own type.
    agent = Agent(model=model, tools=[], callback_handler=None,
                  hooks=[*replay_hooks(), SpanParityHooks()],
                  system_prompt=system_prompt, name=agent_name,
                  trace_attributes=cast(Mapping[str, StrandsAttributeValue] | None,
                                        trace_attributes))
    try:
        result = await asyncio.wait_for(
            agent.invoke_async(prompt), timeout=timeout_seconds,
        )
    # Strands raises on a max_tokens stop instead of returning, so the cutoff is caught here and
    # reported as finish_reason="length" rather than a hard error.
    except MaxTokensReachedException:
        partial = ""
        if agent.messages:
            last = agent.messages[-1]
            content = last.get("content") if isinstance(last, dict) else None
            if isinstance(content, list):
                parts = [
                    block["text"] for block in content
                    if isinstance(block, dict) and isinstance(block.get("text"), str)
                    and not block["text"].startswith(MAX_TOKENS_NOTICE_PREFIX)
                    and MAX_TOKENS_NOTICE_INFIX not in block["text"]
                ]
                partial = "\n".join(p for p in parts if p.strip()).strip()
        return StructuredResult(content=partial, finish_reason="length", usage=None)
    accumulated = getattr(getattr(result, "metrics", None), "accumulated_usage", None)
    usage = (
        (
            int(accumulated.get("inputTokens", 0)),
            int(accumulated.get("outputTokens", 0)),
            int(accumulated.get("totalTokens", 0)),
        )
        if accumulated else None
    )
    stop = str(getattr(result, "stop_reason", "") or "")
    return StructuredResult(
        content=str(result).strip(),
        finish_reason="length" if stop == "max_tokens" else stop,
        usage=usage,
    )
