"""Extract a framework-independent trace. Degrade missing SDK fields to empty values because
background continuity must not cost a successful reply."""

from __future__ import annotations

import logging
from typing import Any

from ..domain.models import TranscriptRow
from ..domain.story_reads import without_story_content
from ..domain.tag_trace import TagTrace
from ..obs.metrics import Metrics
from .tag_trace_sanitize import cap_messages, strip_synthetic_artifacts, without_sealed_reasoning

log = logging.getLogger("nora.agent.tag_trace")


def extract_tag_trace(
    agent: Any,
    *,
    baseline: int,
    tag_id: str,
    conversation_id: str,
    transcript: tuple[TranscriptRow, ...],
    outcome: str,
    max_chars: int,
    metrics: Metrics,
) -> TagTrace:
    try:
        raw = list(agent.messages)[baseline:]
    except Exception:  # noqa: BLE001 — defensive-throughout (see module docstring)
        log.warning(
            "tag_trace extraction: agent.messages unreadable (tag=%s); "
            "degrading to an empty trace", tag_id,
        )
        raw = []
    # A story lasts for its turn, and this record outlives it.
    kept, _ = without_story_content(
        strip_synthetic_artifacts(without_sealed_reasoning(raw)))
    capped, truncated = cap_messages([m for m in kept if m["content"]], max_chars=max_chars)
    if truncated:
        metrics.inc(
            "nora_tagtrace_truncations_total", value=truncated,
            what="assistant_narration",
        )
    return TagTrace(
        tag_id=tag_id, conversation_id=conversation_id,
        messages=tuple(capped), transcript=transcript, outcome=outcome,
        created_at=0,  # the runner stamps the real clock (`nora.app.agent_runner`)
    )
