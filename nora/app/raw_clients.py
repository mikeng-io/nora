from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from openai import AsyncOpenAI
from openai.types.shared.reasoning_effort import ReasoningEffort
from opentelemetry.util.types import AttributeValue

from nora.agent.factory import ModelSource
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
from nora.domain.connections import OutsideKey
from nora.domain.speech_markup import normalise as normalise_for_speech
from nora.domain.usage import UsageJob, cached_prompt_tokens

"""Raw chat-completions model clients used by ports above the agent."""


@dataclass(frozen=True)
class _StructuredCompletion:
    content: str
    finish_reason: str
    #: As the provider counted them, thinking included; None where it did not say.
    input_tokens: int | None = None
    output_tokens: int | None = None


class _StructuredCompletionClient:
    """A bounded completion with no tools and its own model span. It never demands JSON on the
    wire: a gateway whose model does not offer that refuses the call, so the caller's parser is
    what refuses prose."""

    def __init__(
        self,
        *,
        client: AsyncOpenAI,
        model: str,
        max_tokens: int,
        temperature: float,
        timeout_seconds: float,
        reasoning_effort: ReasoningEffort,
        job: UsageJob = "other",
    ) -> None:
        self._job = job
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
            "max_tokens": self._max_tokens, "temperature": self._temperature,
            "reasoning_effort": self._reasoning_effort,
        }
        # Nest a separate raw generation span under the current trace.
        span = start_raw_model_span(
            messages=[{"role": "user", "content": [{"text": prompt}]}],
            model_id=self._model,
            system_prompt=system,
            job=self._job,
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
            cached_tokens=cached_prompt_tokens(usage),
            response_model=getattr(response, "model", None) or "",
        )
        return _StructuredCompletion(
            content=content, finish_reason=finish_reason,
            input_tokens=getattr(usage, "prompt_tokens", None),
            output_tokens=getattr(usage, "completion_tokens", None),
        )


class _AgentCompletionClient:
    """Require JSON on the wire and preserve finish_reason because truncated JSON can still parse.
    Set an explicit timeout because provider retries hold the conversation slot."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: OutsideKey,
        model: str,
        timeout_seconds: float,
        reasoning_effort: ReasoningEffort,
        max_tokens: int,
        temperature: float,
        agent_name: str,
        default_headers: Mapping[str, str] | None = None,
        session_header: str = "",
    ) -> None:
        from nora.agent.factory import provider_http_client

        self._model_id = model
        self._timeout_seconds = timeout_seconds
        self._agent_name = agent_name
        self._provider = build_structured_model(
            base_url=base_url,
            api_key=api_key,
            model_id=model,
            max_tokens=max_tokens,
            temperature=temperature,
            reasoning_effort=str(reasoning_effort),
            default_headers=dict(default_headers) if default_headers else None,
            http_client=provider_http_client(session_header=session_header),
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
    ) -> _StructuredCompletion:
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
        return _StructuredCompletion(
            content=got.content,
            finish_reason=got.finish_reason,
        )


class _SourceCompletionClient:
    """A tool-free completion on a `ModelSource`, for a connection without chat completions. It
    cannot demand JSON on the wire, so the caller's parser is what refuses prose."""

    def __init__(self, *, models: ModelSource, timeout_seconds: float, agent_name: str) -> None:
        self._models = models
        self._timeout_seconds = timeout_seconds
        self._agent_name = agent_name

    @property
    def model(self) -> str:
        return self._models.model_id

    async def complete(self, *, system: str, prompt: str) -> _StructuredCompletion:
        got = await ask_text(
            model=self._models.create(), prompt=prompt, system_prompt=system,
            timeout_seconds=self._timeout_seconds, agent_name=self._agent_name)
        return _StructuredCompletion(content=got.content, finish_reason=got.finish_reason)


class _NormaliseOnly:
    """`[speech.tts.format] mode = "normalise"`: the deterministic half only,
    no model call (`nora.domain.speech_markup.normalise`)."""

    async def format(self, *, text: str) -> str:
        return normalise_for_speech(text)
