"""The nightly run on busy machines: it judges every test, tells of a red one, and stops nothing."""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

import pytest
import yaml

from scripts import ci_ledger, ci_night, ci_shards
from tests.architecture.test_ci_plan_ledger import shard_report

ROOT = Path(__file__).resolve().parents[2]
GREEN = {job: {"result": "success"} for job in ("plan", "backend", "web", "speed")}


def _reports(*, red: str = "", shards: int = ci_shards.SHARDS) -> None:
    for index in range(shards):
        file = f"tests/unit/test_generated_{index}.py"
        shard_report(Path(), index, 1, {
            "test_good": "passed", **({"test_late": "failure"} if file == red else {})}, file=file)


@pytest.fixture
def night(tmp_path, monkeypatch):
    sent = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ci_night.release_alert, "send", lambda hook, embed: sent.append(embed))
    for name, value in {
            "GITHUB_RUN_ATTEMPT": "1", "GITHUB_RUN_ID": "7", "GITHUB_REPOSITORY": "o/r",
            "GITHUB_SERVER_URL": "https://example.test", "WEBHOOK": "hook",
            "NEEDS": json.dumps(GREEN)}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    return sent


def test_a_green_night_says_nothing(night):
    _reports()
    assert ci_night.report() == 0 and night == []


def test_each_red_test_is_named(night, monkeypatch):
    late = "tests/unit/test_generated_3.py"
    _reports(red=late)
    failed = {job: {"result": "failure"} for job in ("web", "speed")}
    monkeypatch.setenv("NEEDS", json.dumps({**GREEN, **failed}))
    assert ci_night.report() == 1
    [told] = night
    assert told["title"].endswith(": 3") and f"{late}::test_late" in told["description"]
    assert "the web app" in told["description"]
    assert "what the graph's reads cost" in told["description"]


def test_a_missing_machine_is_told_and_never_green(night):
    _reports(shards=ci_shards.SHARDS - 1)
    assert ci_night.report() == 1
    assert "incomplete" in night[0]["title"]


def test_a_missing_machine_hides_no_red_test_of_the_others(night):
    late = "tests/unit/test_generated_3.py"
    _reports(red=late, shards=ci_shards.SHARDS - 1)
    assert ci_night.report() == 1
    assert f"{late}::test_late" in night[0]["description"]
    assert "backend reports: " in night[0]["description"]


def test_a_message_is_never_longer_than_discord_takes(night):
    told = ci_night._message(["tests/" + "x" * 300] * 30, [])
    assert len(told["description"]) <= 4096 and "10 more" in told["description"]


def test_the_load_ends_with_the_command_and_its_result_is_kept(monkeypatch):
    loads, start = [], ci_night.subprocess.Popen

    def kept(command, **how):
        loads.append(start(command, **how))
        return loads[-1]

    monkeypatch.setattr(ci_night.subprocess, "Popen", kept)
    monkeypatch.setattr(ci_night.subprocess, "run", lambda *_args, **_how: _Ended(5))
    monkeypatch.setattr(ci_night.os, "cpu_count", lambda: 2)
    assert ci_night.under_load([sys.executable]) == 5
    assert len(loads) == 2 and all(load.returncode is not None for load in loads)


@pytest.mark.parametrize(("stands", "result", "told"), [
    ("78", 5, 5), ("78", 0, 0), ("", 5, 5), ("", 0, 1), ("7", 0, 1), ("8", 0, 1)])
def test_whatever_was_stopped_goes_on_and_a_run_that_spared_a_part_is_not_green(
    tmp_path, monkeypatch, stands, result, told,
):
    enough, sent = tmp_path / "enough", []

    def signal(name, pids):
        sent.append((name, pids))
        if {one for _, [one] in sent} == {"7", "8"} and name == "CONT":
            enough.touch()

    parts = {"the tests": ["7"], "pgvector a": ["8"]}
    monkeypatch.setattr(ci_night, "_parts", lambda _tests: parts)
    monkeypatch.setattr(ci_night, "_signal", signal)
    monkeypatch.setattr(ci_night, "_stopped", lambda pids: pids[0] in stands)
    monkeypatch.setattr(ci_night, "_BETWEEN_SECONDS", (0.0, 0.01))
    monkeypatch.setattr(ci_night, "_STILL_SECONDS", 0.01)
    waits = ("import pathlib, sys, time\n"
             "while not pathlib.Path(sys.argv[1]).exists(): time.sleep(0.01)\nsys.exit(5)")
    waits = waits.replace("exit(5)", f"exit({result})")
    assert ci_night.with_stops([sys.executable, "-c", waits, str(enough)]) == told
    assert len(sent) >= 4 and [name for name, _ in sent] == ["STOP", "CONT"] * (len(sent) // 2)
    assert all(stop[1] == go[1] for stop, go in zip(sent[::2], sent[1::2], strict=True))


@pytest.mark.parametrize(("command", "told"), [("stops-alone", 0), ("stops", 1)])
def test_only_tests_without_a_service_may_stand_still_alone(monkeypatch, command, told):
    monkeypatch.setattr(ci_night, "_stand_still", lambda *_: Counter({"the tests": 3}))
    monkeypatch.setattr(sys, "argv", ["ci_night", command, sys.executable, "-c", ""])
    assert ci_night.main() == told


def test_the_processes_below_one_are_found_at_any_depth(monkeypatch):
    monkeypatch.setattr(ci_night, "_lines", lambda *_: ["2 1", "3 2", "4 3", "9 8", "1 0"])
    assert sorted(ci_night._below(2)) == ["3", "4"]


def test_the_night_tells_of_itself_apart_from_the_releases():
    night = (ROOT / ".github/workflows/night.yml").read_text()
    assert "DISCORD_RELEASE_WEBHOOK" not in night
    hook = yaml.safe_load(night)["jobs"]["report"]["steps"][-1]["env"]["WEBHOOK"]
    assert "secrets.DISCORD_CI_HEALTH_WEBHOOK" in hook


class _Ended:
    def __init__(self, returncode: int) -> None:
        self.returncode = returncode


def test_no_release_waits_for_it():
    path = ROOT / ".github/workflows/night.yml"
    assert f".github/workflows/{path.name}" not in ci_ledger.WORKFLOWS
    name = yaml.safe_load(path.read_text())["name"]
    for other in ("release-please", "release-alert"):
        on = yaml.safe_load((path.parent / f"{other}.yml").read_text())[True]
        assert name not in on["workflow_run"]["workflows"]


def test_the_report_is_told_how_every_job_ended():
    jobs = yaml.safe_load((ROOT / ".github/workflows/night.yml").read_text())["jobs"]
    told = json.loads(re.sub(
        r"\$\{\{ needs\.(\w+)\.result \}\}", r"\1", jobs["report"]["steps"][-1]["env"]["NEEDS"]))
    assert told == {job: {"result": job} for job in jobs["report"]["needs"]}
    assert set(told) == set(jobs) - {"report"} == set(GREEN)
