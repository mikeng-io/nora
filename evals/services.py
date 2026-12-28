"""Private per-case service plans for isolated evaluations."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from nora.subject.case_world import CaseWorld
from nora.subject.eval_evidence import EvidenceError
from nora.subject.recorded_services import RecordedServices

#: A manifest entry without `kind` stays the positional recording.
ROUTING_KIND = "routing_recording"
WORLD_KIND = "world"
ROUTING_CORPUS = "tool_selection"


@dataclass(frozen=True)
class ServiceInputs:
    corpora: dict[str, dict[str, Any]]
    raw: bytes

    def record(self, evidence: Any) -> None:
        evidence.retain("external-services.json", self.raw)
        evidence.record("external_service_inputs", ref="external-services.json",
                        sha256=hashlib.sha256(self.raw).hexdigest())


def _gateway(name: str, entry: dict[str, Any]) -> Any:
    """The plan's credential-free model boundary, or None."""
    from nora.subject.model_gateway import ModelGateway

    declared = entry.get("model_gateway")
    if declared is None:
        return None
    if not isinstance(declared, dict) or set(declared) != {"upstream", "models"}:
        raise ValueError(
            f"service plan for {name!r} declares a malformed "
            "model gateway")
    models = declared["models"]
    if (not isinstance(models, list) or not models
            or not all(isinstance(m, str) and m for m in models)):
        raise ValueError(
            f"service plan for {name!r} declares no model "
            "identities for its model gateway")
    try:
        return ModelGateway(
            upstream=declared["upstream"], models=frozenset(models))
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"service plan for {name!r} declares an invalid model "
            f"gateway: {exc}") from None


def _plan_for(corpus: str, name: str, entry: Any) -> Any:
    """One case's services plan: the recording it always was, or a declared kind."""
    if not isinstance(entry, dict):
        raise ValueError(f"service plan for {name!r} is malformed")
    kind = entry.get("kind", "recorded")
    if kind == "recorded":
        return RecordedServices({k: v for k, v in entry.items() if k != "kind"})
    if kind == ROUTING_KIND:
        if corpus != ROUTING_CORPUS or set(entry) != {"kind", "model_gateway", "external"}:
            raise ValueError(f"invalid routing service plan for {corpus}:{name}")
        gateway = _gateway(name, entry)
        if gateway is None:
            raise ValueError(f"routing service plan for {name!r} requires a model gateway")
        return RecordedServices(entry["external"], model_gateway=gateway)
    if kind == WORLD_KIND:
        if corpus in {ROUTING_CORPUS}:
            raise ValueError(f"invalid world service plan for {corpus}:{name}")
        try:
            return CaseWorld({k: v for k, v in entry.items() if k != "kind"})
        except ValueError as exc:
            raise ValueError(f"world service plan for {name!r}: {exc}") from None
    raise ValueError(f"unknown service kind {kind!r} for {name!r}")


def load_services(path: Path) -> ServiceInputs:
    raw = path.read_bytes()
    data = json.loads(raw)
    if (not isinstance(data, dict) or set(data) != {"version", "corpora"}
            or type(data["version"]) is not int or data["version"] != 1
            or not isinstance(data["corpora"], dict) or not data["corpora"]):
        raise ValueError("invalid case service manifest")
    result = {}
    for corpus, cases in data["corpora"].items():
        if (not isinstance(corpus, str) or not corpus or not isinstance(cases, dict)
                or not cases or any(not isinstance(name, str) or not name for name in cases)):
            raise ValueError("invalid case service names")
        result[corpus] = {name: _plan_for(corpus, name, entry) for name, entry in cases.items()}
    return ServiceInputs(result, raw)


def recording_for(case: Any, plans: Any, measurement: Any) -> Any:
    name = case.name or "unnamed"
    recording = (plans or {}).get(name)
    if recording is None:
        raise EvidenceError("external_responses_missing: " + name)
    if isinstance(recording, RecordedServices):
        corpus = (case.metadata or {}).get("corpus")
        routing = measurement.behavioral and corpus == ROUTING_CORPUS
        if routing != (recording.model_gateway is not None):
            raise EvidenceError(
                "routing gateway and behavioral measurement must be declared together"
            )
    return recording


def outcome_with_budget_error(outcome: Any, measurement: Any) -> Any:
    """A spent run budget makes a behavioral draw erroneous, preserving why."""
    from nora.domain.run_budget import active_run_budget

    budget = active_run_budget.get()
    if budget is None or budget.spent is None:
        return outcome
    if not outcome.error and not measurement.behavioral:
        return outcome
    error = f"{outcome.error}; {budget.spent}" if outcome.error else budget.spent
    return replace(outcome, error=error)
