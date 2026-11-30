"""Expose the agent's existing raw-call instrumentation to evaluation callers."""

from nora.agent.replay_capture import model_attempt  # noqa: F401
from nora.agent.replay_inspection import instruction_messages  # noqa: F401
from nora.agent.telemetry import (  # noqa: F401
    end_raw_model_span,
    end_raw_model_span_with_error,
    start_raw_model_span,
    use_model_span,
)
