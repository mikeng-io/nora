"""Preserve the producer trace across queue handoffs. Measure enqueue-to-claim latency in
milliseconds from the envelope or downstream obligation. A missing timestamp yields None because
zero would claim an immediate pickup."""

from __future__ import annotations

import time
from dataclasses import fields
from typing import Any

from opentelemetry.trace import Link

from nora.domain.models import PersonRef
from nora.domain.ports import EngageDecision


def _now_ms() -> int:
    return int(time.time() * 1000)


def _person_dict(person: Any) -> dict[str, Any] | None:
    """The handoff dict a `PersonRef` is rebuilt from — `None` when absent."""
    if person is None:
        return None
    return {"person_id": person.person_id, "name": person.name,
            "first_name": person.first_name, "last_name": person.last_name,
            "aliases": list(person.aliases)}


def _known(record: type[Any], data: dict[str, Any]) -> dict[str, Any]:
    """The keys its type still has: a removed field leaves its key in old rows."""
    names = {f.name for f in fields(record)}
    return {k: v for k, v in data.items() if k in names}


def _person_from_dict(data: dict[str, Any]) -> PersonRef:
    """A `PersonRef` from a queued handoff."""
    return PersonRef(**_known(PersonRef, data))


def _decision_dict(decision: Any) -> dict[str, Any] | None:
    """The admitted-facts dict a turn payload/ingest snapshot persists."""
    if decision is None:
        return None
    return {"engage": decision.engage, "reason": decision.reason,
            "rationale": decision.rationale,
            "confidence": decision.confidence,
            "threshold": decision.threshold,
            "allow_episode": decision.allow_episode,
            "ambient": decision.ambient}


def _decision_from_dict(data: dict[str, Any]) -> EngageDecision:
    """An `EngageDecision` from a queued turn or handoff."""
    # `relevance_gate` is the ambient grant's name in rows saved up to v7.21.54.
    if "relevance_gate" in data:
        data = {"ambient": data["relevance_gate"], **data}
    return EngageDecision(**_known(EngageDecision, data))


def _payload_trace(payload: dict[str, Any]) -> dict[str, Any]:
    """The producer's W3C carrier for the work kind, `{}` when absent."""
    env = payload.get("envelope")
    trace = env.get("trace") if isinstance(env, dict) else payload.get("trace")
    return dict(trace) if isinstance(trace, dict) else {}


def _queue_wait_ms(payload: dict[str, Any]) -> int | None:
    """Enqueue→claim latency in ms, `None` when no stamp was recorded."""
    env = payload.get("envelope")
    ref: Any = None
    if isinstance(env, dict):
        ref = env.get("queued_ms")
    if ref is None:
        ref = payload.get("enqueued_ms")
    if ref is None:
        return None
    return max(0, _now_ms() - int(ref))


def _link(ctx: Any) -> list[Link]:
    return [Link(ctx)] if ctx is not None else []
