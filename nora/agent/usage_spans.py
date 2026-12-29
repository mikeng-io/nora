"""Measure each model call where its span opens and closes, from the numbers the span is given, so
the usage record and the trace cannot count differently. The SDK calls its tracer whether or not
anything is traced, so this holds with telemetry off."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import NonRecordingSpan

from nora.domain.usage import Measured, UsageJob

#: What each agent is for. The one that talks has the name the installation gave it.
JOB_OF_AGENT: Mapping[str, UsageJob] = {
    "wake": "remembering", "session": "remembering", "cognition": "remembering",
    "dreamer": "remembering", "review": "reviewing", "lesson-check": "checking",
    "claim-reviser": "revising", "entity-naming": "remembering",
    "reaction": "reacting", "speech-format": "phrasing",
    "subagent": "helping", "structured": "other",
}


def job_of(agent: str) -> UsageJob:
    return JOB_OF_AGENT.get(agent.rsplit(":", 1)[-1], "talking")


def _own(span: Any) -> Any:
    """A span to keep things on: without a tracer every call is handed the same one."""
    return span if span is None or span.is_recording() else NonRecordingSpan(
        span.get_span_context())


def name_job(span: Any, job: UsageJob) -> None:
    """Say what a call outside any agent is for."""
    if (call := getattr(span, "_nora_usage", None)) is not None:
        call.job = job


def name_served(span: Any, model: object) -> None:
    """Take the name of the model that answered the call of `span`."""
    if (call := getattr(span, "_nora_usage", None)) is not None:
        call.answered(model)


def end_usage(
    span: Any, *, input_tokens: int | None = None, output_tokens: int | None = None,
    cached_tokens: int | None = None, error: BaseException | None = None,
) -> None:
    """Close the measurement that opened with `span`; a second close changes nothing."""
    call = getattr(span, "_nora_usage", None)
    if call is None:
        return
    call.tell(input=input_tokens, output=output_tokens, cached=cached_tokens)
    context = span.get_span_context()
    valid = context.is_valid
    call.end(error, trace_id=format(context.trace_id, "032x") if valid else None,
             span_id=format(context.span_id, "016x") if valid else None)


def usage_cancelled(error: BaseException) -> None:
    """Close the call under way in this context: the SDK leaves the span of a cancelled one open."""
    end_usage(trace.get_current_span(), error=error)


def measure_usage(tracer: Any, *, served_as: str) -> None:
    """Put the measurement around the tracer's agent, cycle and model spans. A span is told the
    model that answered under the name `served_as`."""
    start_agent, start_cycle = tracer.start_agent_span, tracer.start_event_loop_cycle_span
    start_model, end_model = tracer.start_model_invoke_span, tracer.end_model_invoke_span
    end_with_error = tracer.end_span_with_error

    def agent_started(messages, agent_name, *args, **kwargs):
        span = _own(start_agent(messages, agent_name, *args, **kwargs))
        if span is not None:
            span._nora_agent = agent_name
        return span

    def cycle_started(invocation_state, messages, parent_span=None, *args, **kwargs):
        span = _own(start_cycle(invocation_state, messages, parent_span, *args, **kwargs))
        if span is not None:
            span._nora_agent = getattr(parent_span, "_nora_agent", None)
        return span

    def model_started(messages, parent_span=None, model_id=None, *args, **kwargs):
        span = _own(start_model(messages, parent_span, model_id, *args, **kwargs))
        if span is not None:
            agent = getattr(parent_span, "_nora_agent", None)
            span._nora_usage = Measured(
                "other" if agent is None else job_of(agent), model_id or "")
        return span

    def model_ended(span, message, usage, metrics, stop_reason):
        # The SDK starts from zeros, so all of them zero is a provider that told nothing. Both of
        # our model classes count the cache as input, whatever else the total holds.
        told = any(usage.get(name) for name in ("inputTokens", "outputTokens", "totalTokens"))
        end_usage(
            span, input_tokens=usage["inputTokens"] if told else None,
            output_tokens=usage["outputTokens"] if told else None,
            cached_tokens=usage.get("cacheReadInputTokens") if told else None)
        if served := getattr(getattr(span, "_nora_usage", None), "served", None):
            span.set_attribute(served_as, served)
        end_model(span, message, usage, metrics, stop_reason)

    def ended_with_error(span, error_message, exception=None):
        end_usage(span, error=exception or RuntimeError(error_message))
        end_with_error(span, error_message, exception)

    tracer.start_agent_span, tracer.start_event_loop_cycle_span = agent_started, cycle_started
    tracer.start_model_invoke_span, tracer.end_model_invoke_span = model_started, model_ended
    tracer.end_span_with_error = ended_with_error
