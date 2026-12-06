"""Selection and result-join regressions for the hosted merge boundary."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts import ci_plan
from tests.architecture.test_ci_release_eligibility import _RELEASE_BUMP, _release_repo


@pytest.fixture(autouse=True)
def _explicit_event_environment(monkeypatch):
    monkeypatch.delenv("GITHUB_EVENT_NAME", raising=False)


@pytest.mark.parametrize(
    ("paths", "selected", "absent"),
    [
        (["docs/operations/runbook.md"], {"contracts"}, {"python", "codeql-python", "portal"}),
        (["nora/doctrine/core.md"], {"python", "contracts"}, {"portal", "codeql-python"}),
        (["nora/app.py"], {"python", "codeql-python"}, {"portal", "go"}),
        (["app/src/page.tsx"], {"portal", "codeql-javascript"}, {"python"}),
        (["deploy/instagram-bridge/main.go"], {"go", "codeql-go"}, {"python"}),
        (["deploy/http-egress/main.go"], {"go", "codeql-go"}, {"python"}),
        *[
            ([f"deploy/whatsapp-bridge/{name}"], {"whatsapp-bridge", "codeql-javascript"}, set())
            for name in ("bridge.js", "bridge_helpers.js", "bridge.test.mjs")
        ],
        (["uv.lock"], {"python", "dependency-review", "codeql-python"}, {"portal"}),
        (["app/package-lock.json"], {"portal", "dependency-review"}, {"go"}),
        (
            ["docs/a.md", "nora/a.py", "app/src/a.mdx"],
            {"python", "portal", "codeql-javascript"},
            {"go"},
        ),
        ([".github/codeql/config.yml"], set(ci_plan.JOBS), set()),
        ([".github/workflows/ci.yml"], set(ci_plan.JOBS), set()),
        pytest.param(
            [".github/actions/setup-python-env/install.md"], set(ci_plan.JOBS), set(),
            id="local-action-support-file",
        ),
        (["unknown.xyz"], set(ci_plan.JOBS), set()),
    ],
)
def test_components(paths, selected, absent):
    plan = ci_plan.classify(paths)
    assert all(plan[job] for job in selected)
    assert all(not plan[job] for job in absent)


@pytest.mark.parametrize(("path", "job"), [
    ("app/src/page.tsx", "portal"),
    ("deploy/whatsapp-bridge/bridge.test.mjs", "whatsapp-bridge"),
])
@pytest.mark.parametrize(
    "damage", ["failure", "cancelled", "skipped", "missing", "selection-error"]
)
def test_selected_work_cannot_be_green_when_it_did_not_succeed(damage, path, job):
    plan = ci_plan.classify([path], pull_request=True)
    assert plan[job]
    needs = {job: {"result": "success" if chosen else "skipped"} for job, chosen in plan.items()}
    needs["classify"] = {"result": "success"}
    assert ci_plan.verify(plan, needs)  # positive control: the selected job really ran
    if damage == "missing":
        del needs[job]
    elif damage == "selection-error":
        needs["classify"]["result"] = "failure"
    else:
        needs[job]["result"] = damage
    assert not ci_plan.verify(plan, needs)
    assert not ci_plan.verify({}, needs)


@pytest.mark.parametrize("kind", ["pull_request", "push"])
def test_full_git_diff_includes_deleted_and_both_renamed_paths_without_file_cap(tmp_path, kind):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()  # noqa: S603

    git("init", "-q")
    git("config", "user.name", "Synthetic")
    git("config", "user.email", "synthetic@example.invalid")
    (tmp_path / "nora").mkdir()
    (tmp_path / "nora/old.py").write_text("content")
    (tmp_path / "deleted.py").write_text("content")
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    (tmp_path / "nora/old.py").rename(tmp_path / "ordinary.md")
    (tmp_path / "deleted.py").unlink()
    for n in range(350):
        (tmp_path / f"file{n}.md").write_text("doc")
    git("add", ".")
    git("commit", "-qm", "head")
    head = git("rev-parse", "HEAD")
    event = (
        {"pull_request": {"base": {"sha": base}, "head": {"sha": head}}}
        if kind == "pull_request" else {"before": base, "after": head}
    )
    paths = ci_plan.changed_paths(event, tmp_path)
    assert len(paths) == 353
    assert {"nora/old.py", "ordinary.md", "deleted.py"} <= set(paths)
    assert ci_plan.classify(paths)["python"]


def test_workflow_join_and_trust_boundary():
    root = Path(__file__).resolve().parents[2]
    ci = yaml.safe_load((root / ".github/workflows/ci.yml").read_text())
    jobs = ci["jobs"]
    assert ci["name"] == "CI"
    assert ci[True]["pull_request"] is None
    assert ci["concurrency"]["cancel-in-progress"] == (
        "${{ github.event_name == 'pull_request' }}"
    )
    for key in ("github.workflow", "github.event_name", "github.sha"):
        assert key in ci["concurrency"]["group"]
    assert jobs["checks"]["if"] == "${{ always() && inputs.level != 'named' }}"
    assert set(jobs["checks"]["needs"]) == {
        "classify", *ci_plan.JOBS}
    assert jobs["checks"]["steps"][-1]["run"] == "python3 -m scripts.ci_plan verify automatic"
    for name in ci_plan.JOBS:
        assert "needs.classify.outputs.plan" in jobs[name]["if"]
    bridge = jobs["whatsapp-bridge"]
    assert "fromJSON(needs.classify.outputs.plan)['whatsapp-bridge']" in bridge["if"]
    assert [step["run"] for step in bridge["steps"] if "run" in step] == [
        "npm ci --prefix deploy/whatsapp-bridge", "npm test --prefix deploy/whatsapp-bridge",
    ]
    scans = {"codeql-python", "codeql-javascript", "codeql-go", "codeql-actions"}
    assert {name for name, job in jobs.items()
            if job.get("permissions", {}).get("security-events") == "write"} == scans
    for name in scans:
        steps = jobs[name]["steps"]
        checkout = next(s for s in steps if s.get("uses", "").startswith("actions/checkout@"))
        assert checkout["with"]["fetch-depth"] == 0
        assert "ref" not in checkout["with"]  # analyze the event's merge checkout
        analysis = next(i for i, s in enumerate(steps)
                        if s.get("uses", "").startswith("github/codeql-action/analyze@"))
        assert steps[analysis]["with"]["output"] == ".codeql-results"
        gates = [i for i, s in enumerate(steps)
                 if s.get("run") == "python3 -m scripts.ci_plan codeql"]
        assert len(gates) == 1 and gates[0] > analysis
    admin = yaml.safe_load((root / ".github/workflows/contribution-content.yml").read_text())
    assert admin["permissions"] == {} and "concurrency" not in admin
    assert "pull_request_target" in admin[True]
    triage = next(s for s in admin["jobs"]["pr-metadata"]["steps"]
                  if s.get("run") == "python3 -m scripts.triage_pr")
    assert triage["continue-on-error"] is True
    for job in admin["jobs"].values():
        for step in job["steps"]:
            assert "${{" not in step.get("run", "")
            if step.get("uses", "").startswith("actions/checkout@"):
                assert step["with"]["ref"] == "master"
    assert not (root / ".github/workflows/pr-triage.yml").exists()
    assert not (root / ".github/workflows/security.yml").exists()


def test_selection_error_broadens_work_but_exits_nonzero(tmp_path, monkeypatch):
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {}}))
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr("sys.argv", ["ci_plan"])
    assert ci_plan.main() == 1
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert {job for job, enabled in json.loads(values["plan"]).items() if enabled} == (
        set(ci_plan.JOBS) - {"codeql-python"}
    )
    assert json.loads(values["readers"]) == "ALL"
    assert json.loads(values["selection_error"])


@pytest.mark.parametrize("event_data", [{"pull_request": {}}, {"before": "base", "after": "head"}])
def test_document_readers_come_from_the_existing_selector(tmp_path, monkeypatch, event_data):
    event = tmp_path / "event.json"
    event.write_text(json.dumps(event_data))
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr("sys.argv", ["ci_plan"])
    monkeypatch.setattr(ci_plan, "changed_paths", lambda *_: ["docs/operations/runbook.md"])
    calls = []

    def readers(paths, repo, **_kwargs):
        calls.append(paths)
        return ["tests/test_docs.py"]

    monkeypatch.setattr(ci_plan.affected_tests, "select", readers)
    assert ci_plan.main() == 0
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    if "pull_request" in event_data:
        assert calls == [["docs/operations/runbook.md"]]
        assert json.loads(values["readers"]) == ["tests/test_docs.py"]
        assert not json.loads(values["plan"])["python"]
    else:
        # Baseline classification stays broad except the manual-only Python scan.
        assert calls == []
        assert json.loads(values["readers"]) == "ALL"
        assert {job for job, enabled in json.loads(values["plan"]).items() if enabled} == (
            set(ci_plan.JOBS) - {"codeql-python"}
        )
    assert values["docs_only"] == "true"
    assert values["testmon"] == "false"


@pytest.mark.parametrize("canonical", [True, False])
def test_agent_skill_link_ci_uses_the_same_document_classification(
    tmp_path, monkeypatch, canonical,
):
    skill = tmp_path / ".agents/skills/nora-generated/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("# Generated skill\n")
    link = tmp_path / ".claude/skills/nora-generated"
    link.parent.mkdir(parents=True)
    link.symlink_to("../../.agents/skills/nora-generated" if canonical else "/missing")
    (tmp_path / "tests").mkdir()
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {}}))
    output = tmp_path / "output"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr("sys.argv", ["ci_plan"])
    monkeypatch.setattr(ci_plan, "changed_paths", lambda event, repo: [
        ".agents/skills/nora-generated/SKILL.md", ".claude/skills/nora-generated",
    ])
    assert ci_plan.main() == 0
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert values["docs_only"] == str(canonical).lower()
    selected = {job for job, chosen in json.loads(values["plan"]).items() if chosen}
    assert selected == (
        {"contracts", "ory", "ory-journey", "portal-browser"}
        if canonical else set(ci_plan.JOBS) - {"codeql-python"})
    if canonical:
        assert "tests/architecture/test_agent_skills.py" in json.loads(values["readers"])


def test_shared_component_contracts_select_their_readers():
    assert ci_plan.classify(["nora/documents/node.schema.json"])["portal"]
    assert ci_plan.classify(["tests/fixtures/instagram_bridge/account.json"])["go"]


def test_shared_document_reader_keeps_full_suite_fallback(tmp_path, monkeypatch):
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {}}))
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr("sys.argv", ["ci_plan"])
    monkeypatch.setattr(ci_plan, "changed_paths", lambda event, repo: ["deploy/computer/README.md"])
    monkeypatch.setattr(ci_plan.affected_tests, "select", lambda paths, repo, **_k: "ALL")
    assert ci_plan.main() == 0
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert json.loads(values["readers"]) == "ALL"
    plan = json.loads(values["plan"])
    assert plan["contracts"] and not plan["python"]
    assert not any(selected for name, selected in plan.items() if name.startswith("codeql-"))


@pytest.mark.parametrize(
    ("severity", "line", "level", "expected"),
    [("7.0", 2, "warning", 1), ("9.9", 1, "warning", 0),
     ("6.9", 2, "warning", 0), ("0", 2, "error", 1)],
)
@pytest.mark.parametrize("component", ["driver", "extension"])
@pytest.mark.parametrize("drift", [False, True])
def test_codeql_gates_added_high_severity_locations(
    tmp_path, severity, line, level, expected, component, drift,
):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()  # noqa: S603

    git("init", "-q")
    git("config", "user.name", "Synthetic")
    git("config", "user.email", "synthetic@example.invalid")
    (tmp_path / "sample.py").write_text("existing\n")
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    (tmp_path / "sample.py").write_text("existing\nadded\n")
    git("add", ".")
    git("commit", "-qm", "head")
    head = git("rev-parse", "HEAD")
    git("switch", "-qc", "tested-base", base)
    if drift:
        (tmp_path / "sample.py").write_text("prefix\n" * 6 + "existing\n")
        git("add", ".")
        git("commit", "-qm", "master advances above the PR change")
        line += 6  # SARIF uses the analyzed merge tree's line numbers.
    base = git("rev-parse", "HEAD")
    git("merge", "--no-ff", head, "-qm", "tested merge")
    event = {"pull_request": {"base": {"sha": base}, "head": {"sha": head}}}
    directory = tmp_path / "sarif"
    directory.mkdir()
    report = {"runs": [{
        "tool": {"driver": {"rules": [{
            "id": "synthetic/rule", "properties": {"security-severity": severity},
        }]}},
        "results": [{"ruleId": "synthetic/rule", "level": level, "locations": [{
            "physicalLocation": {
                "artifactLocation": {"uri": "sample.py"}, "region": {"startLine": line},
            },
        }]}],
    }]}
    if component == "extension":
        tool = report["runs"][0]["tool"]
        # Current CodeQL puts query-pack rule descriptors in tool.extensions.
        tool["extensions"] = [{"name": "synthetic-query-pack", "rules": tool["driver"]["rules"]}]
        tool["driver"]["rules"] = []
    (directory / "python.sarif").write_text(json.dumps(report))
    assert ci_plan.codeql_findings(event, tmp_path, directory) == expected
    # The same historical findings are uploaded by baseline events without blocking.
    assert ci_plan.codeql_findings({}, tmp_path, directory) == 0
    (directory / "python.sarif").write_text('{"runs": []}')
    with pytest.raises(ValueError, match="no analysis runs"):
        ci_plan.codeql_findings(event, tmp_path, directory)


def test_absent_codeql_output_is_not_a_clean_scan(tmp_path):
    with pytest.raises(ValueError, match="no SARIF"):
        ci_plan.codeql_findings({}, tmp_path, tmp_path)


def test_codeql_rejects_a_pr_checkout_that_is_not_the_analyzed_merge(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.invalid",
         "commit", "--allow-empty", "-qm", "base"], cwd=tmp_path, check=True,
    )
    (tmp_path / "empty.sarif").write_text(json.dumps({"runs": [{
        "tool": {"driver": {"rules": []}}, "results": [],
    }]}))
    assert ci_plan.codeql_findings({}, tmp_path, tmp_path) == 0
    with pytest.raises(ValueError, match="analyzed PR merge"):
        ci_plan.codeql_findings({"pull_request": {}}, tmp_path, tmp_path)


def test_hosted_go_jobs_cover_each_deployed_module():
    root = Path(__file__).resolve().parents[2]
    jobs = yaml.safe_load((root / ".github/workflows/ci.yml").read_text())["jobs"]
    modules = {str(path.parent.relative_to(root)) for path in root.glob("deploy/*/go.mod")}
    assert "deploy/http-egress" in modules
    for name in ("go", "codeql-go"):
        job = jobs[name]
        assert set(job["strategy"]["matrix"]["module"]) == modules
        builds = [step for step in job["steps"] if step.get("run", "").startswith("go ")]
        assert builds
        assert all(step["working-directory"] == "${{ matrix.module }}" for step in builds)


@pytest.mark.parametrize(("paths", "readers", "testmon"), [
    (["nora/app.py"], "DEFERRED", True),
    (["nora/doctrine/core.md"], "ALL", False),
    (["evals/rebuilt/entry.py"], "NARROWED", True),  # a mutation table names it
    (["tests/conftest.py"], "ALL", False),
    (["uv.lock"], "ALL", False),
    (["unknown.xyz"], "NARROWED", False),
    (["docs/operations/runbook.md", "nora/app.py"], "NARROWED", True),
    (["nora/renamed_away.py", "docs/new.md"], "NARROWED", True),
])
def test_backend_acceptance_uses_the_complete_diff(
    tmp_path, monkeypatch, paths, readers, testmon,
):
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {}}))
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr("sys.argv", ["ci_plan"])
    monkeypatch.setattr(ci_plan, "changed_paths", lambda event, repo: paths)
    assert ci_plan.main() == 0
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    got = json.loads(values["readers"])
    if readers == "ALL":
        assert got == "ALL"
    elif readers == "DEFERRED":
        assert got == []  # the contracts job resolves the record side
    else:
        assert got != "ALL" and got
    assert values["testmon"] == str(testmon).lower()
    assert values["docs_only"] == "false"
    plan = json.loads(values["plan"])
    needs = {job: {"result": "success" if chosen else "skipped"}
             for job, chosen in plan.items()}
    needs["classify"] = {"result": "success"}
    assert ci_plan.verify(plan, needs)
    for damage in ("failure", "cancelled", "skipped"):
        needs["contracts"]["result"] = damage
        assert not ci_plan.verify(plan, needs)
    del needs["contracts"]
    assert not ci_plan.verify(plan, needs)


@pytest.mark.parametrize("kind", ["pull_request", "code-push", "docs-push", "release-push"])
def test_automatic_join_uses_the_classifier_for_each_automatic_event(
    tmp_path, monkeypatch, kind,
):
    edits = {
        "docs-push": {"README.md": "# Documentation"},
        "code-push": {"nora/feature.py": "VALUE = 1"},
        "pull_request": {"nora/feature.py": "VALUE = 1"},
    }
    pr_event = _release_repo(tmp_path, edits.get(kind, _RELEASE_BUMP))["pull_request"]
    before, after = pr_event["base"]["sha"], pr_event["head"]["sha"]
    event = ({"pull_request": pr_event} if kind == "pull_request"
             else {"before": before, "after": after})
    event_file = tmp_path / "event.json"
    event_file.write_text(json.dumps(event))
    output = tmp_path / "output"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request" if kind == "pull_request" else "push")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_file))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr("sys.argv", ["ci_plan"])
    assert ci_plan.main() == 0
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    plan = json.loads(values["plan"])
    expected = ({"contracts", "ory", "ory-journey", "portal-browser", "python"}
                if kind == "pull_request" else set(ci_plan.JOBS) - {"codeql-python"})
    assert {job for job, enabled in plan.items() if enabled} == expected
    needs = {job: {"result": "success" if job in expected else "skipped"} for job in ci_plan.JOBS}
    needs["classify"] = {"result": "success"}
    monkeypatch.setenv("PLAN", values["plan"])
    monkeypatch.setattr("sys.argv", ["ci_plan", "verify", "automatic"])
    monkeypatch.setenv("NEEDS", json.dumps(needs))
    assert ci_plan.main() == 0
    needs["contracts"]["result"] = "failure"
    monkeypatch.setenv("NEEDS", json.dumps(needs))
    assert ci_plan.main() == 1
    if kind != "pull_request":
        output.unlink()
        monkeypatch.setattr("sys.argv", ["ci_plan", "classify-complete"])
        assert ci_plan.main() == 0
        assert output.read_text().strip() == f"complete_push={str(kind == 'code-push').lower()}"


@pytest.mark.parametrize("event", [
    {"before": "a" * 40, "after": "b" * 40},
    {"schedule": "cron"},
    {"workflow_dispatch": {}},
])
def test_non_pr_classifier_preserves_all_targets_for_manual_acceptance(
    tmp_path, monkeypatch, event,
):
    """The classifier declares ALL; only dispatch executes complete acceptance."""
    event_file = tmp_path / "event.json"
    event_file.write_text(json.dumps(event))
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_file))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr("sys.argv", ["ci_plan"])
    monkeypatch.setattr(ci_plan, "changed_paths", lambda e, r: ["docs/operations/runbook.md"])
    monkeypatch.setattr(
        ci_plan.affected_tests, "select", lambda p, r, **_k: ["tests/test_docs.py"],
    )
    assert ci_plan.main() == 0
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert json.loads(values["readers"]) == "ALL"


def test_the_escape_report_is_unavailable_when_the_diff_cannot_be_read(
    tmp_path, monkeypatch,
):
    def broken(event, repo):
        raise RuntimeError("object not found")
    monkeypatch.setattr(ci_plan, "changed_paths", broken)
    monkeypatch.setattr(ci_plan.testmon_record, "fetch", lambda repo: None)
    monkeypatch.setattr(ci_plan.testmon_record, "fetch_fixtures", lambda repo: None)
    lines = ci_plan._escape(tmp_path, {"before": "a", "after": "b"})
    assert lines[0] == "### Escape report"
    assert "unavailable" in lines[1]
    assert "object not found" in lines[1]


@pytest.mark.parametrize("event_name", ["pull_request", "push", "workflow_dispatch"])
def test_python_codeql_is_on_demand_but_other_scans_stay_automatic(
    tmp_path, monkeypatch, event_name,
):
    event = tmp_path / "event.json"
    event.write_text("{}")
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("GITHUB_EVENT_NAME", event_name)
    monkeypatch.setattr("sys.argv", ["ci_plan"])
    assert ci_plan.main() == 0
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    plan = json.loads(values["plan"])
    assert plan["codeql-python"] == (event_name == "workflow_dispatch")
    assert all(plan[job] for job in ("codeql-javascript", "codeql-go", "codeql-actions"))
    needs = {job: {"result": "success" if chosen else "skipped"}
             for job, chosen in plan.items()}
    needs["classify"] = {"result": "success"}
    assert ci_plan.verify(plan, needs)
    if event_name == "workflow_dispatch":
        needs["codeql-python"]["result"] = "cancelled"
        assert not ci_plan.verify(plan, needs)


def test_pull_requests_always_run_the_ory_item1_gate(tmp_path, monkeypatch):
    # NOR-1 item 1: an unrelated docs diff can never leave the named Ory job
    # skipped on a PR head — the plan selects it and the join holds it.
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {}}))
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr("sys.argv", ["ci_plan"])
    monkeypatch.setattr(ci_plan, "changed_paths", lambda *_: ["docs/operations/runbook.md"])
    monkeypatch.setattr(ci_plan.affected_tests, "select", lambda paths, repo, **_: [])
    assert ci_plan.main() == 0
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    plan = json.loads(values["plan"])
    assert plan["ory"] and plan["ory-journey"]
    needs = {"classify": {"result": "success"}}
    needs.update({job: {"result": "success" if chosen else "skipped"}
                  for job, chosen in plan.items()})
    assert ci_plan.verify(plan, needs)
    needs["ory-journey"]["result"] = "skipped"
    assert not ci_plan.verify(plan, needs)
    needs["ory-journey"]["result"] = "success"
    needs["ory"]["result"] = "skipped"
    assert not ci_plan.verify(plan, needs)


def test_pull_requests_always_run_the_portal_browser_item5_gate(tmp_path, monkeypatch):
    # NOR-1 item 5: test_managed_portal_browser is met only when its tests
    # pass in a job on every PR head — a docs-only diff can never leave the
    # named job skipped, and the join treats its skip as failure.
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {}}))
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr("sys.argv", ["ci_plan"])
    monkeypatch.setattr(ci_plan, "changed_paths", lambda *_: ["docs/operations/runbook.md"])
    monkeypatch.setattr(ci_plan.affected_tests, "select", lambda paths, repo, **_: [])
    assert ci_plan.main() == 0
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    plan = json.loads(values["plan"])
    assert plan["portal-browser"]
    assert not plan["whatsapp-bridge"]
    needs = {"classify": {"result": "success"}}
    needs.update({job: {"result": "success" if chosen else "skipped"}
                  for job, chosen in plan.items()})
    assert ci_plan.verify(plan, needs)
    needs["portal-browser"]["result"] = "skipped"
    assert not ci_plan.verify(plan, needs)
