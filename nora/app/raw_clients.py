from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from openai import AsyncOpenAI
from openai.types.shared.reasoning_effort import ReasoningEffort
from opentelemetry.util.types import AttributeValue

from nora.agent.replay_capture import model_attempt
from nora.agent.run_budget_transport import gate_client
from nora.agent.structured import ask_text, build_structured_model
from nora.agent.telemetry import (
    end_raw_model_span,
    end_raw_model_span_with_error,
    start_raw_model_span,
    use_model_span,
)
from nora.agent.telemetry import timed as telemetry_timed
from nora.domain.speech_markup import normalise as normalise_for_speech
from nora.engagement.stages.debrief import Completion as DebriefCompletion

"""Raw chat-completions model clients used by ports above the agent."""


@dataclass(frozen=True)
class _StructuredCompletion:
    content: str
    finish_reason: str


class _StructuredCompletionClient:
    """A bounded JSON-object completion with no tools and its own model span."""

    def __init__(
        self,
        *,
        client: AsyncOpenAI,
        model: str,
        max_tokens: int,
        temperature: float,
        timeout_seconds: float,
        reasoning_effort: ReasoningEffort,
    ) -> None:
        self._client = client
        self._model = model
        self._max_tokens = max_tokens
        self._temperature = temperature
        self._timeout_seconds = timeout_seconds
        self._reasoning_effort = reasoning_effort

    @property
    def model(self) -> str:
        return self._model

    async def complete(self, *, system: str, prompt: str) -> _StructuredCompletion:
        request: dict[str, Any] = {
            "model": self._model, "messages": [
                {"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "response_format": {"type": "json_object"}, "max_tokens": self._max_tokens,
            "temperature": self._temperature, "reasoning_effort": self._reasoning_effort,
        }
        # A span of its own — `start_raw_model_span`/`end_raw_model_span`
        # (`nora.agent.telemetry`, thin wrappers around Strands'
        # `Tracer.start_model_invoke_span`/`end_model_invoke_span`) — nested under whatever…
        span = start_raw_model_span(
            messages=[{"role": "user", "content": [{"text": prompt}]}],
            model_id=self._model,
            system_prompt=system,
        )
        with telemetry_timed() as elapsed:
            try:
                with use_model_span(span), model_attempt():
                    client = gate_client(self._client)
                    response = await asyncio.wait_for(
                        client.chat.completions.create(**request),
                        timeout=self._timeout_seconds)
            except BaseException as exc:
                end_raw_model_span_with_error(
                    span=span,
                    error_message=type(exc).__name__,
                    exception=exc,
                )
                raise
            latency_seconds = elapsed()
        choice = response.choices[0]
        content = (choice.message.content or "").strip()
        # `or ""` and not a `"stop"` default: a provider that omits the
        # field has told us nothing, and inventing `"stop"` would assert
        # the call completed.
        finish_reason = choice.finish_reason or ""
        usage = getattr(response, "usage", None)
        end_raw_model_span(
            span=span,
            content=content,
            finish_reason=finish_reason,
            input_tokens=getattr(usage, "prompt_tokens", None),
            output_tokens=getattr(usage, "completion_tokens", None),
            total_tokens=getattr(usage, "total_tokens", None),
            latency_seconds=latency_seconds,
        )
        return _StructuredCompletion(content=content, finish_reason=finish_reason)


class _DebriefModelClient:
    """Satisfies `nora.engagement.stages.debrief.ModelClient` — a raw one-shot
    text completion over the process-wide OmniRoute client, with three things
    on it that every other raw `chat.completions.create` in this repo needs.

    **`finish_reason` comes back with the content.** A raw
    `chat.completions.create` does not raise on a cut-off the way a Strands
    agent's `MaxTokensReachedException` does — it returns
    `finish_reason="length"` and a **silently truncated body**, which can still
    parse as JSON into something shorter and wrong. That is the R-27
    substitution (an ERROR reported as a PASS) one layer down from where this
    repo usually enforces it, and the only way to keep it out is to hand the
    caller the field it must check.

    **`response_format={"type": "json_object"}`**, because prompt-only JSON
    enforcement is insufficient: nothing on the wire would ask the provider to
    honour it.

    **An explicit `asyncio.wait_for`**, because the bare `AsyncOpenAI` default
    is 600s x retries — and this call HOLDS THE CONVERSATION'S SLOT, so an
    unbounded one is not a slow background job, it is a room that stops
    answering.
    """

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: float,
        reasoning_effort: ReasoningEffort,
        max_tokens: int,
        temperature: float,
        agent_name: str = "debrief",
    ) -> None:
        self._model_id = model
        self._timeout_seconds = timeout_seconds
        # `agent_name` becomes the Strands agent span (`invoke_agent <name>`) inside `ask_text`
        # — without it every debrief/standing-fold Strands agent falls back to the SDK default
        # "Strands Agents", so the call under `engagement.debrief.fold` would be…
        self._agent_name = agent_name
        self._provider = build_structured_model(
            base_url=base_url,
            api_key=api_key,
            model_id=model,
            max_tokens=max_tokens,
            temperature=temperature,
            reasoning_effort=str(reasoning_effort),
        )

    @property
    def model(self) -> str:
        return self._model_id

    async def complete(
        self,
        *,
        system: str,
        prompt: str,
        trace_attributes: Mapping[str, AttributeValue] | None = None,
    ) -> DebriefCompletion:
        got = await ask_text(
            model=self._provider,
            prompt=prompt,
            timeout_seconds=self._timeout_seconds,
            system_prompt=system,
            agent_name=self._agent_name,
            trace_attributes=trace_attributes,
        )
        # No usage annotation here: this is a real Strands `Agent`
        # invocation (`ask_text`), and Strands emits `gen_ai.usage.*` on its
        # own model-invoke span itself.
        return DebriefCompletion(
            content=got.content,
            finish_reason=got.finish_reason,
        )


class _NormaliseOnly:
    """`[speech.tts.format] mode = "normalise"`: the deterministic half only,
    no model call (`nora.domain.speech_markup.normalise`)."""

    async def format(self, *, text: str) -> str:
        return normalise_for_speech(text)
