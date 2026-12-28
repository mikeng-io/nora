"""Canonical request custody and census, and the instructions a request carried."""

from typing import Any

from nora.subject.raw_model import instruction_messages


def subject_instructions(trajectory: dict[str, Any]) -> dict[str, Any]:
    observed = instruction_messages(trajectory.get("model_calls"))
    if observed["status"] == "ok" and observed["messages"]:
        return {**observed, "status": "observed"}
    return {"status": "unavailable", "cause": "subject_instructions_not_captured", "messages": None}
