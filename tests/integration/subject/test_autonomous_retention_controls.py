"""The report kept in a run's evidence is the SDK's own, with its census and three axes."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

from evals import backbone
from tests.integration.subject.test_sdk_recorded_caller import (
    sdk_evidence as sdk_evidence,
)


class _Report:
    """The report shape `retain_report` serializes."""

    def __init__(self) -> None:
        self.cases: list[dict[str, Any]] = []
        self.detailed_results = [[SimpleNamespace(label="PASS")]]

    def model_dump(self, *, mode: str | None = None) -> dict[str, Any]:
        assert mode == "json"
        return {"cases": [], "detailed_results": [[{"label": "PASS"}]]}


def test_retain_report_keeps_sdk_rows_census_and_axes(sdk_evidence):
    """The bytes in the evidence directory are the payload that was returned."""
    coverage = {"status": "PASS",
                "expected": {"cases": 1}, "observed": {"cases": 1},
                "errors": []}
    payload = backbone.retain_report(
        sdk_evidence, "generated-draw", _Report(), coverage=coverage)
    path = sdk_evidence.path / "corpus-generated-draw.json"
    native = json.loads(path.read_text())
    assert native["corpus"] == "generated-draw"
    assert native["report"] == {"cases": [],
                                "detailed_results": [[{"label": "PASS"}]]}
    assert native["coverage"] == coverage
    for axis, status in (("execution", "PASS"), ("validity", "PASS"),
                         ("behavior", "UNMEASURED")):
        assert native["outcome"][axis]["status"] == status
        assert payload["outcome"][axis]["status"] == status
    sdk_evidence.record("run_finished")
