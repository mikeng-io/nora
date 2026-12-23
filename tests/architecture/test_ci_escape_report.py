"""A red full run of a push says which failed tests the merged change would have selected."""

from __future__ import annotations

import json

import pytest

from scripts import ci_plan
from tests.architecture.test_ci_backend_acceptance import stage_complete_run
from tests.architecture.test_ci_plan import _affected_event
from tests.architecture.test_ci_plan_ledger import FILE, NAME, NODE, _xml


def test_escape_report_marks_only_failures_the_selection_skipped():
    failed = [
        "tests/unit/test_a.py::test_one",
        "tests/unit/test_b.py::test_two",
        "tests/architecture/test_meta.py::test_three",
    ]
    selected = ["tests/unit/test_b.py", "tests/architecture"]
    lines = ci_plan.escape_lines(failed, selected)
    report = "\n".join(lines)
    assert "escapes (red, not selected): 1" in report
    assert "`tests/unit/test_a.py::test_one` — ESCAPED" in report
    assert "`tests/unit/test_b.py::test_two` — selected" in report
    assert "`tests/architecture/test_meta.py::test_three` — selected" in report
    # positive control: a selected-all run escapes nothing
    all_lines = "\n".join(ci_plan.escape_lines(failed, "ALL"))
    assert "escapes (red, not selected): 0" in all_lines


@pytest.mark.parametrize(("event", "selected", "line"), [
    ("push", ["tests/other.py"], f"- `{NODE}` — ESCAPED"),
    ("push", [FILE], f"- `{NODE}` — selected"),
    ("push", RuntimeError("no such commit"),
     "unavailable: the change's selection is unknown (RuntimeError: no such commit)"),
    ("push", RuntimeError(), "unavailable: the change's selection is unknown (RuntimeError: )"),
    ("push", "ALL", "unavailable: the change's selection is unknown (no record)"),
    ("schedule", ["tests/other.py"], None),
])
def test_a_red_push_run_reports_whether_its_change_selected_each_failure(
    tmp_path, monkeypatch, capsys, event, selected, line,
):
    stage_complete_run(tmp_path, monkeypatch, lambda i: _xml(
        {f"{NAME}[{i}]": "passed"} if i else {NAME: "failure"}))
    first = tmp_path / "backend-reports" / "backend-acceptance-shard-0-1" / "pytest-exit"
    first.write_text("1")
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)

    def reached(repo):
        if isinstance(selected, Exception):
            raise selected
        return selected, "no record" if selected == "ALL" else None

    monkeypatch.setattr(ci_plan, "_change_reached", reached)
    assert ci_plan.main() == 1
    output = capsys.readouterr().out
    assert f"- red: {NODE!r}" in output
    assert ("### Escape report" in output) == (line is not None)
    assert line is None or line in output


@pytest.mark.parametrize(("edits", "cause"), [
    ({"nora/feature.py": "VALUE = 2\n"},
     "dependency record and fixture record unavailable for nora/feature.py"),
    ({"pyproject.toml": "[project]\n"}, None),
    ({"portal/page.ts": "export {}\n"}, "the selector returned ALL"),
])
def test_a_push_is_judged_by_the_records_its_base_had(tmp_path, monkeypatch, edits, cause):
    refs = _affected_event(tmp_path, edits)["pull_request"]
    before, after = refs["base"]["sha"], refs["head"]["sha"]
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"before": before, "after": after}))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    asked: list[tuple[str, str | None]] = []
    monkeypatch.setattr(ci_plan.testmon_record, "fetch",
                        lambda repo, *, within=None: asked.append(("run", within)))
    monkeypatch.setattr(
        ci_plan.testmon_record, "fetch_fixtures",
        lambda repo, *, within=None, earlier=False: asked.append(
            ("earlier" if earlier else "read", within)))

    assert ci_plan._change_reached(tmp_path) == ("ALL", cause)
    kinds = ["run", "read"] if "nora/feature.py" in edits else ["run", "read", "earlier"]
    assert asked == [(kind, before) for kind in kinds]
