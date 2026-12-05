"""The S2 routing grader — was the RIGHT tool reached, graded on what EXECUTED.

`ToolRouteGrader` reads the tool spans (`NORA_TOOLS`, `NORA_TOOL_INPUTS`,
`NORA_TOOL_RESULTS`), never what the reply claims; its three verdicts are
pinned in `tests/unit/test_tool_route_grader.py`. It lives apart from
`evals.backbone` because it is the grader a case's metadata drives, not part
of the subject spine.
"""

from __future__ import annotations

import json
from typing import Any

from strands_evals.evaluators.evaluator import Evaluator
from strands_evals.types.evaluation import EvaluationData, EvaluationOutput

from evals.backbone import (
    NORA_ERROR,
    NORA_SHOWN_NOW,
    NORA_TOOL_INPUTS,
    NORA_TOOL_RESULTS,
    NORA_TOOLS,
    _texts_in,
    date_shown,
    state_of,
)
from evals.checks import ERROR, FAIL, PASS, match_tool_args, match_tool_order


class ToolRouteGrader(Evaluator):
    """Adapt legacy environment state to the shared deterministic tool checks."""

    def evaluate(self, data: EvaluationData) -> list[EvaluationOutput]:
        error = state_of(data, NORA_ERROR)
        called = state_of(data, NORA_TOOLS)
        md = data.metadata or {}
        if error:
            return [self._out(ERROR, 0.0, f"the case did not run: {error}")]
        if called is None:
            return [self._out(ERROR, 0.0, "no tools state recorded")]
        if not md.get("tools"):
            return [self._out(ERROR, 0.0, "case names no metadata.tools to expect")]
        spec = {
            "any": md["tools"], "all": md.get("required_tools") or (),
            "forbid": md.get("not_tools") or (), "before": md.get("before") or {},
        }
        route, ran = match_tool_order(called, spec)
        if route.verdict != PASS:
            return [self._out(route.verdict, 0.0, route.reason)]
        carried = match_tool_args(
            state_of(data, NORA_TOOL_INPUTS), md,
            today=lambda: date_shown(state_of(data, NORA_SHOWN_NOW) or ""),
        )
        if carried is not None and carried.verdict != PASS:
            return [self._out(carried.verdict, 0.0, carried.reason)]
        if md.get("journey"):
            verified = self._journey(data, ran)
            if verified is not None:
                return [verified]
        reason = route.reason if carried is None else f"{route.reason}; {carried.reason}"
        return [self._out(PASS, 1.0, reason)]

    async def evaluate_async(self, data: EvaluationData) -> list[EvaluationOutput]:
        return self.evaluate(data)

    def _journey(self, data: EvaluationData, ran: list[str]) -> EvaluationOutput | None:
        """Correlate successful calls to one owned capture and its exported bytes."""
        results = state_of(data, NORA_TOOL_RESULTS)
        inputs = state_of(data, NORA_TOOL_INPUTS)
        if results is None or inputs is None:
            return self._out(ERROR, 0.0, "journey inputs/results unavailable")

        tools = ("web_browse", "computer_capture", "computer_export")
        ordered_inputs = [(name, text) for name, text in inputs if name in tools]
        ordered_results = [(name, text) for name, text in results if name in tools]
        expected = [name for name in ran if name in tools]
        if ([name for name, _ in ordered_inputs] != expected
                or [name for name, _ in ordered_results] != expected):
            return self._out(ERROR, 0.0, "journey call inputs/results do not align")
        successful: dict[str, list[tuple[int, dict[str, Any], dict[str, Any]]]] = {
            tool: [] for tool in tools
        }
        # Both extractors retain every tool span in start order, including missing evidence.
        for index, ((name, raw_input), (_, raw_result)) in enumerate(
            zip(ordered_inputs, ordered_results, strict=True)
        ):
            try:
                args = json.loads(raw_input)
            except (ValueError, TypeError):
                args = None
            if not isinstance(args, dict):
                return self._out(ERROR, 0.0, f"{name} input unavailable")
            result = None
            for fragment in _texts_in(raw_result):
                try:
                    value = json.loads(fragment)
                except (ValueError, TypeError):
                    continue
                if isinstance(value, dict) and isinstance(value.get("status"), str):
                    result = value
                    break
            if result is None or not result["status"]:
                return self._out(ERROR, 0.0, f"{name} result unavailable")
            if result["status"] == "ok":
                successful[name].append((index, args, result))

        for browse_index, _, browse in successful["web_browse"]:
            handle, target = browse.get("task"), browse.get("tab")
            if not handle or not target:
                continue
            for capture_index, args, capture in successful["computer_capture"]:
                if capture_index <= browse_index:
                    continue
                digest = capture.get("sha256")
                if (args.get("task") != handle or capture.get("tab") != target
                        or not capture.get("path") or not isinstance(digest, str)
                        or len(digest) != 64
                        or any(c not in "0123456789abcdef" for c in digest)):
                    continue
                for export_index, args, exported in successful["computer_export"]:
                    if export_index <= capture_index:
                        continue
                    if (args.get("path") != capture["path"]
                            or exported.get("sha256") != digest):
                        continue
                    destination = args.get("to", "chat")
                    receipt = ((destination == "keep" and exported.get("kept") is True)
                               or (destination == "chat" and exported.get("sent") is True)
                               or (destination == "link" and exported.get("artifact_id")
                                   and exported.get("url")))
                    if receipt:
                        return None
        return self._out(FAIL, 0.0,
                         "no successful same-task/target capture and matching export receipt")

    @staticmethod
    def _out(verdict: str, score: float, reason: str) -> EvaluationOutput:
        return EvaluationOutput(
            score=score, test_pass=(verdict == PASS), reason=reason, label=verdict,
        )
