"""Selection and result-join regressions for the hosted merge boundary."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from scripts import affected_tests, ci_plan
from tests.architecture.test_ci_plan_ledger import REPO, _master_run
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
        (["deploy/aws/app.py"], {"aws", "contracts"}, set(ci_plan.JOBS) - {"aws", "contracts"}),
        (["deploy/aws/uv.lock"], {"aws", "dependency-review"}, {"python", "ory"}),
        (["deploy/aws/README.md"], {"contracts"}, set(ci_plan.JOBS) - {"contracts"}),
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
        *(([path], set(ci_plan.JOBS), set())
          for path in (".github/codeql/config.yml", ".github/workflows/ci.yml",
                       ".github/actions/setup-python-env/install.md", "unknown.xyz")),
    ],
)
def test_components(paths, selected, absent):
    plan = ci_plan.classify(paths)
    assert all(plan[job] for job in selected)
    assert all(not plan[job] for job in absent)


@pytest.mark.parametrize(("path", "job"), [
    ("app/src/page.tsx", "portal"),
    ("deploy/whatsapp-bridge/bridge.test.mjs", "whatsapp-bridge"),
    ("nora/app.py", "graph-reader-pins"),
])
@pytest.mark.parametrize(
    "damage", ["failure", "cancelled", "skipped", "missing", "selection-error"]
)
def test_selected_work_cannot_be_green_when_it_did_not_succeed(damage, path, job):
    plan = ci_plan.classify([path])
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
    # Without the base, the selector would report every edit as an import-time change.
    assert (paths.base, paths.removed) == (base, {"nora/old.py", "deleted.py"})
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
        # Pushes do not compare against a PR base or run the manual-only scan.
        assert calls == []
        assert json.loads(values["readers"]) == "ALL"
        assert {job for job, enabled in json.loads(values["plan"]).items() if enabled} == (
            set(ci_plan.JOBS) - {"codeql-python", "graph-reader-pins"}
        )
    assert values["docs_only"] == "true"
    assert values["text_only"] == str("pull_request" in event_data).lower()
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
        {"contracts"}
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
    expected = ({"contracts", "graph-reader-pins", "python"}
                if kind == "pull_request"
                else set(ci_plan.JOBS) - {"codeql-python", "graph-reader-pins"})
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


_SERVICE_JOBS = {"ory", "ory-journey", "portal-browser", "graph-reader-pins"}


@pytest.mark.parametrize(("path", "selected"), [
    ("docs/operations/runbook.md", set()),
    ("deploy/ory/README.md", set()),
    ("portal/src/main.tsx", set()),
    ("tests/unit/test_blocks.py", set()),
    ("nora/agent/guards.py", {"graph-reader-pins"}),
    ("evals/run.py", {"graph-reader-pins"}),
    ("tests/architecture/graph_reader_scan.py", {"graph-reader-pins"}),
    ("app/src/page.tsx", {"portal-browser"}),
    ("tests/integration/test_managed_portal_browser.py", _SERVICE_JOBS - {"graph-reader-pins"}),
    ("tests/integration/test_web_browse_journey.py", {"portal-browser"}),
    ("nora/infra/computer/browser.py", {"portal-browser", "graph-reader-pins"}),
    ("nora/domain/management.py", _SERVICE_JOBS - {"portal-browser"}),
    ("nora/app/computer_dispatch.py", {"portal-browser", "graph-reader-pins"}),
    ("nora/infra/sql/otp.py", _SERVICE_JOBS),
    ("nora/policy.py", _SERVICE_JOBS),
    ("nora/web/otp.py", _SERVICE_JOBS),
    ("nora/people/app/holder_link.py", _SERVICE_JOBS),
    ("deploy/ory/compose.yaml", _SERVICE_JOBS),
    ("uv.lock", _SERVICE_JOBS - {"graph-reader-pins"}),
])
def test_a_service_job_runs_when_the_diff_hits_its_paths(path, selected):
    plan = ci_plan.classify([path])
    assert {job for job in _SERVICE_JOBS if plan[job]} == selected
    needs = {job: {"result": "success" if chosen else "skipped"} for job, chosen in plan.items()}
    needs["classify"] = {"result": "success"}
    assert ci_plan.verify(plan, needs)
    for job in selected:  # once hit, its skip fails the join
        assert not ci_plan.verify(plan, needs | {job: {"result": "skipped"}})


SUITE = [f"tests/unit/test_{index:02d}.py" for index in range(12)]
RECORDED = dict.fromkeys(SUITE, 10.0)


def _affected_event(tmp_path, edits=None):
    base = dict.fromkeys(SUITE, "def test_ok():\n    pass\n")
    base["nora/feature.py"] = "VALUE = 1\n"
    event = _release_repo(tmp_path, edits or {"nora/feature.py": "VALUE = 2\n"}, base_over=base)
    event["pull_request"]["head"]["ref"] = "feature/affected"
    return event


def _planned(plan):
    return sorted(file for shard in plan["shards"] for file in shard)


def _affected_plan(tmp_path, selection, *, edits=None, durations=RECORDED, missing=()):
    from scripts import ci_affected

    def select(paths, repo):
        if isinstance(selection, Exception):
            raise selection
        return selection(paths, repo) if callable(selection) else selection

    sources = ci_affected.Sources(
        fetch_records=lambda repo: list(missing), select=select,
        durations=durations if callable(durations) else lambda repo: durations,
    )
    event = _affected_event(tmp_path, edits)
    return ci_affected.plan(tmp_path, event, sources), event


def test_affected_plan_shards_a_narrow_selection_by_its_recorded_share(tmp_path):
    plan, event = _affected_plan(tmp_path, SUITE[:2])
    assert (plan["base"], plan["head"]) == (
        event["pull_request"]["base"]["sha"], event["pull_request"]["head"]["sha"])
    assert plan["changed"] == ["nora/feature.py"] and plan["selection"] == SUITE[:2]
    assert (plan["selected_seconds"], plan["suite_seconds"]) == (20, 120)
    assert plan["shards"] == [[SUITE[0]], [SUITE[1]]]
    assert plan["seconds"] == dict.fromkeys(SUITE[:2], 10.0) and not plan["release"]


def test_affected_plan_runs_every_file_in_twelve_shards_for_all(tmp_path):
    plan, _ = _affected_plan(tmp_path, ci_plan.affected_tests.select,
                             edits={"Makefile": "# comment\n"})
    assert plan["selection"] == "ALL" and plan["cause"] == "Makefile selects every test"
    assert len(plan["shards"]) == 12 and _planned(plan) == SUITE


def _record_pages(monkeypatch, opened: dict[str, set[str]], current=frozenset(SUITE)) -> None:
    state = SimpleNamespace(
        open_readers=opened, current=set(current), tree_checks=set(),
        readers=lambda paths, entries: set().union(*(opened.get(path, set()) for path in paths)),
    )
    monkeypatch.setattr(affected_tests, "_fixture_state", lambda repo: state)


@pytest.mark.parametrize(("edits", "expected"), [
    ({"docs/notes.md": "# Notes\n"}, []),
    ({"docs/page.md": "# Page\n"}, SUITE[:1]),
    ({"docs/notes.md": "# Notes\n", "nora/feature.py": "VALUE = 2\n"}, SUITE),
])
def test_a_text_only_diff_plans_only_the_tests_that_open_its_pages(
    tmp_path, monkeypatch, edits, expected,
):
    _record_pages(monkeypatch, {"docs/page.md": {SUITE[0], affected_tests.TEXT_CHECKS[0]}})
    plan, _ = _affected_plan(tmp_path, SUITE, edits=edits)
    assert _planned(plan) == expected and plan["cause"] is None


def test_a_text_only_diff_plans_what_the_selector_finds_newer_than_the_record(
    tmp_path, monkeypatch,
):
    _record_pages(monkeypatch, {}, current=SUITE[1:])
    plan, _ = _affected_plan(tmp_path, SUITE[:2], edits={"docs/notes.md": "# Notes\n"})
    assert _planned(plan) == SUITE[:1]


def test_the_escape_report_counts_the_text_checks_as_run_for_text_alone(tmp_path, monkeypatch):
    from scripts import ci_affected

    monkeypatch.setattr(ci_affected, "_select", lambda *_: ([], None))
    text, _ = ci_affected.selection_before(tmp_path, ["docs/notes.md"], "base")
    code, _ = ci_affected.selection_before(tmp_path, ["nora/feature.py"], "base")
    assert text == sorted(affected_tests.TEXT_CHECKS) and code == []


def test_a_text_only_diff_without_a_record_goes_by_the_selector(tmp_path):
    plan, _ = _affected_plan(tmp_path, SUITE[:1], edits={"docs/notes.md": "# Notes\n"})
    assert plan["selection"] == SUITE[:1]


def test_affected_plan_with_an_empty_selection_plans_no_shard(tmp_path):
    from scripts import ci_affected

    plan, _ = _affected_plan(tmp_path, [])
    assert plan["selection"] == [] and plan["shards"] == []
    assert "Shards: 0" in ci_affected.selection_lines(plan)


@pytest.mark.parametrize(("selection", "missing", "cause"), [
    (SUITE[:1], ["dependency record"], "dependency record unavailable for nora/feature.py"),
    (SUITE[:1], ["fixture record"], "fixture record unavailable for nora/feature.py"),
    (RuntimeError("broken rule"), [], "selector failed: RuntimeError: broken rule"),
])
def test_affected_plan_answers_all_without_a_record_or_a_working_selector(
    tmp_path, selection, missing, cause,
):
    plan, _ = _affected_plan(tmp_path, selection, missing=missing)
    assert plan["selection"] == "ALL" and plan["cause"] == cause
    assert _planned(plan) == SUITE


@pytest.mark.parametrize(("edits", "missing", "asked"), [
    ({"portal/page.ts": "export {}\n"}, ["dependency record", "fixture record"], True),
    ({"portal/page.ts": "export {}\n"}, ["dependency record"], False),
    ({"portal/page.ts": "export {}\n"}, ["fixture record"], False),
    ({"nora/feature.py": "VALUE = 2\n"}, ["dependency record", "fixture record"], False),
])
def test_only_a_diff_without_recorded_python_uses_the_record_of_earlier_dependencies(
    tmp_path, edits, missing, asked,
):
    from scripts import ci_affected

    fetched: list[Path] = []
    plan = ci_affected.plan(tmp_path, _affected_event(tmp_path, edits), ci_affected.Sources(
        fetch_records=lambda repo: list(missing), fetch_earlier=fetched.append,
        select=lambda paths, repo: SUITE[:1], durations=lambda repo: RECORDED,
    ))
    assert fetched == ([tmp_path] if asked else [])
    assert plan["selection"] == ("ALL" if "nora/feature.py" in edits else SUITE[:1])


def _unreachable(repo):
    raise RuntimeError("no hosted duration record")


@pytest.mark.parametrize("durations", [
    None, {}, [], {SUITE[0]: float("nan")}, {SUITE[0]: float("inf")}, {SUITE[0]: -1.0},
    dict.fromkeys(SUITE, 0), _unreachable,
], ids=["absent", "empty", "unreadable", "nan", "infinite", "negative", "zero-sum",
        "unfetchable"])
@pytest.mark.parametrize(("selection", "count"), [(SUITE[:5], 5), ("ALL", 12)])
def test_affected_plan_splits_by_file_count_without_a_usable_duration_record(
    tmp_path, durations, selection, count,
):
    plan, _ = _affected_plan(tmp_path, selection, durations=durations)
    assert len(plan["shards"]) == count and plan["suite_seconds"] is None
    assert _planned(plan) == (SUITE if selection == "ALL" else selection)
    assert "duration record" in plan["durations"]


def test_affected_plan_expands_a_directory_target_to_its_test_files(tmp_path):
    edits = {"nora/feature.py": "V = 2\n",
             "tests/integration/test_other.py": "def test_ok():\n    pass\n"}
    plan, _ = _affected_plan(tmp_path, ["tests/unit"], edits=edits)
    assert _planned(plan) == SUITE
    assert plan["unrecorded"] == []


def test_affected_plan_counts_a_new_test_file_at_the_mean_recorded_cost(tmp_path):
    new = "tests/unit/test_new.py"
    plan, _ = _affected_plan(tmp_path, [new], edits={new: "def test_ok():\n    pass\n"},
                             durations={**RECORDED, SUITE[0]: 130.0})
    assert plan["unrecorded"] == [new] and plan["seconds"] == {new: 20.0}
    assert (plan["selected_seconds"], plan["suite_seconds"]) == (20.0, 260.0)
    assert plan["shards"] == [[new]]


def test_affected_plan_never_plans_more_shards_than_files(tmp_path):
    heavy = {**dict.fromkeys(SUITE, 1.0), SUITE[0]: 1000.0, SUITE[1]: 1000.0}
    plan, _ = _affected_plan(tmp_path, SUITE[:2], durations=heavy)
    assert plan["shards"] == [[SUITE[0]], [SUITE[1]]]


def test_a_release_pull_request_plans_nothing_and_says_so(tmp_path, monkeypatch):
    from scripts import ci_affected
    from tests.architecture.test_ci_release_eligibility import _RELEASE_BUMP

    monkeypatch.setenv("GITHUB_REPOSITORY", "mikeng-io/nora")
    event = _release_repo(tmp_path, _RELEASE_BUMP)
    plan = ci_affected.plan(tmp_path, event, ci_affected.Sources(
        fetch_records=_unreachable, select=_unreachable, durations=_unreachable,
    ))
    assert plan["release"] and plan["shards"] == [] and plan["changed"] == []
    assert ci_affected.selection_lines(plan)[-1].startswith("Release PR: nothing is owed here")


@pytest.mark.parametrize(("files", "selected", "suite", "count"), [
    (0, 0.0, 100.0, 0),
    (1, 0.01, 100.0, 1),
    (40, 1.0, 100.0, 1),
    (40, 100.0, 100.0, 12),
    (40, 99.0, 100.0, 12),
    (40, 50.0, 100.0, 6),
    (3, 100.0, 100.0, 3),
    (40, None, None, 12),
    (5, 0.0, 0.0, 5),
    (3, 0.0, 100.0, 1),
])
def test_affected_shard_count_follows_the_recorded_share(files, selected, suite, count):
    from scripts import ci_affected

    assert ci_affected.shard_count(files, selected, suite) == count


@pytest.mark.parametrize(("selection", "full"), [(SUITE[:3], "false"), ("ALL", "true")])
def test_a_later_attempt_reuses_the_first_attempts_plan(tmp_path, monkeypatch, selection, full):
    from scripts import ci_affected

    first, event = _affected_plan(tmp_path, selection)
    written = json.loads(json.dumps(first))
    later, reused = ci_affected.plan_once(
        tmp_path, event, 2, earlier=lambda repo: written,
        sources=ci_affected.Sources(fetch_records=_unreachable, select=_unreachable),
    )
    assert reused and later == first
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    ci_affected.publish(tmp_path, later, reused)
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert values["reused"] == "true" and json.loads(values["shards"]) == first["shards"]
    assert values["full"] == full
    assert json.loads((tmp_path / "affected-selection/plan.json").read_text()) == first
    replanned, reused = ci_affected.plan_once(
        tmp_path, event, 1, earlier=_unreachable,
        sources=ci_affected.Sources(fetch_records=lambda repo: [], select=lambda p, r: [],
                                    durations=lambda repo: RECORDED),
    )
    assert not reused and replanned["shards"] == []
@pytest.mark.parametrize(("timeline", "prior", "judged", "result"), [
    ("success success success", "failure", "tip", "executed success"),
    ("success success skipped", "failure", "parent", "executed failure"),
    ("success success skipped", "success", "parent", "executed success"),
    ("in_progress success in_progress/success success success", "success",
     "tip", "executed success"),
    ("in_progress in_progress queued", "success", "tip", "undecided pending"),
    ("in_progress failure skipped", "success", "tip", "failure failure"),
    ("in_progress cancelled skipped", "success", "tip", "failure failure"),
    ("cancelled queued cancelled", "success", "tip", "failure failure"),
    ("missing", "success", "tip", "undecided pending"),
    ("success success skipped", "failure", "parent", "executed failure"),
    ("failure success success", "success", "tip", "executed failure"),
    ("in_progress success queued", "success", "tip", "undecided pending"),
    ("in_progress success skipped/success success skipped", "success",
     "parent", "executed success"),
    ("unreadable", "success", "tip", "error unavailable"),
], ids=[
    "tip-green", "docs-over-red", "docs-over-green", "executed-waits", "classify-running",
    "classify-failed", "classify-cancelled", "run-cancelled", "no-complete-run", "first-parent",
    "tip-red", "plan-queued", "skip-awaits-run-success", "api-error",
])
def test_release_verdict_follows_complete_push_evidence(
    tmp_path, monkeypatch, capsys, request, timeline, prior, judged, result,
):
    event = _release_repo(tmp_path, {"docs/note.md": "# Docs"})["pull_request"]
    parent, topic = event["base"]["sha"], event["head"]["sha"]
    tip = topic if request.node.callspec.id != "first-parent" else ci_plan._git(
        tmp_path, "commit-tree", f"{topic}^{{tree}}", "-p", parent, "-p", topic, "-m", "merge",
    ).strip()
    snapshots, (state, verdict) = timeline.split("/"), result.split()
    waits = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setattr("sys.argv", ["ci_plan", "release-verdict", tip])
    def sleep(seconds):
        waits.append(seconds)
        if len(waits) >= len(snapshots):
            ci_plan.signal.raise_signal(ci_plan.signal.SIGALRM)
    def gh(_repo, _command, endpoint):
        snapshot = snapshots[len(waits)]
        if snapshot == "unreadable":
            raise RuntimeError("GitHub API denied access")
        path = endpoint.removeprefix(f"repos/{REPO}/actions/")
        if path.startswith("runs/"):
            assert path in ("runs/22/jobs?per_page=100", "runs/12/jobs?per_page=100")
            outcomes = snapshot.split()[1:] if path.startswith("runs/22/") else ["success"] * 2
            return json.dumps({"jobs": [
                {"name": name, "status": value if pending else "completed",
                 "conclusion": None if pending else value}
                for name, value in zip(("classify", "complete-plan"), outcomes, strict=True)
                for pending in [value in ("queued", "in_progress")]
            ]})
        workflow, query = path.removeprefix("workflows/").split("/runs?")
        sha = query.removeprefix("branch=master&event=push&head_sha=").removesuffix("&per_page=1")
        assert sha in (tip, parent, topic) and workflow in ("ci.yml", "complete.yml")
        complete = workflow == "complete.yml"
        outcome = (snapshot.split()[0] if sha == tip else prior if sha == parent else "success")
        if not complete:
            outcome = "queued" if outcome == "failure" and sha == tip else "success"
        status = outcome if outcome in ("queued", "in_progress") else "completed"
        run = _master_run(id=(20 if sha == tip else 10) + 1 + complete, event="push",
                          path=f".github/workflows/{workflow}", head_sha=sha, status=status,
                          conclusion=outcome if status == "completed" else None)
        return json.dumps({"workflow_runs": [] if outcome == "missing" else [run]})
    monkeypatch.setattr(ci_plan.testmon_record, "_gh", gh)
    monkeypatch.setattr(ci_plan.time, "sleep", sleep)
    assert ci_plan.main() == (0 if verdict == "success" else 1)
    assert waits == [60] * (len(snapshots) - 1 + (verdict == "pending"))
    output = capsys.readouterr()
    if verdict == "unavailable":
        assert f"on {tip} unavailable: GitHub API denied access" in output.err
        return
    line = output.out.splitlines()[-1]
    sha, ids = (parent, "11 Complete=12") if judged == "parent" else (tip, "21 Complete=")
    assert f"on {sha}: CI={ids}" in line and line.endswith(f"state={state} verdict={verdict}")
    assert ("25-minute wait bound reached" in output.err) == (verdict == "pending")
    if len(snapshots) == 2:
        assert ("executed" if judged == "tip" else "undecided") + " verdict=pending" in output.out
