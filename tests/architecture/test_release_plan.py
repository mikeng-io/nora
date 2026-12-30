"""The release PR is planned from git reachability, not commit dates (DEC-314, ADR 0027).

release-please orders history by committer date and stops at the last release
commit, so commits written before a release and merged after it never reach its
changelog (five `security` commits merged after a release, and no release PR). These
tests run `scripts/release_plan.py` against real git history for that case, and
check that what it writes is what release-please writes, so the release-please
action can still tag the PR it did not build.
"""

# ruff: noqa: F811 — importing a pytest fixture and then naming it as a test
# parameter is how a fixture is used.

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.architecture.release_repo import (  # noqa: F401 — fixtures are used by name
    REPO,
    ROOT,
    commit,
    plan,
    release_workflow,
    repo,
    run,
    run_plan_shell,
    workflow_repo,
)


def test_commits_dated_before_the_last_release_but_merged_after_it_are_planned(repo, plan):
    """A branch written before a release and merged after it, the shape release-please drops."""
    run("switch", "-qc", "branch")
    commit(
        repo, "nora/bridge.py", "security(bridge): require a bearer token", "2020-01-01T00:00:00"
    )
    run("switch", "-q", "master")
    commit(repo, "nora/other.py", "feat: an unrelated feature", "2021-01-01T00:00:00")
    run("tag", "-f", "v1.0.0")  # the release commit, dated after the branch's commits
    run("merge", "-q", "--no-ff", "branch", "-m", "merge: the branch")

    found = plan.entries("v1.0.0")

    assert [(e.type, e.scope) for e in found if e.type != "merge"] == [("security", "bridge")]


def test_nothing_unreleased_plans_nothing(repo, plan):
    assert plan.entries("v1.0.0") == []


@pytest.mark.parametrize(
    "subjects,expected",
    [
        (["fix: a"], "1.0.1"),
        (["security(x): a"], "1.0.1"),
        (["fix: a", "feat: b"], "1.0.1"),
        (["perf: a", "doctrine: b"], "1.0.1"),
    ],
)
def test_ordinary_changes_default_to_patch_even_with_feat(repo, plan, subjects, expected):
    for index, subject in enumerate(subjects):
        commit(repo, f"nora/f{index}.py", subject)
    assert plan.bump("1.0.0", plan.entries("v1.0.0")) == expected


def test_a_breaking_change_footer_still_releases_as_a_patch(repo, plan):
    (repo / "nora").mkdir(exist_ok=True)
    (repo / "nora/a.py").write_text("x")
    run("add", ".")
    run("commit", "-qm", "change: drop a verb\n\nBREAKING CHANGE: the verb is gone")
    found = plan.entries("v1.0.0")
    assert found[0].breaking
    assert plan.bump("1.0.0", found) == "1.0.1"
    assert plan.bump("1.0.0", found, "major") == "2.0.0"


def test_rendered_section_matches_the_one_release_please_wrote(plan):
    """6.6.0's section, parsed back to entries and rendered, is the same text."""
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    start = changelog.index("## [6.6.0]")
    expected = changelog[start : changelog.index("## [6.5.1]")].rstrip("\n") + "\n"
    kinds = {title: kind for kind, title in plan.sections()}
    entries, kind = [], ""
    for row in expected.splitlines():
        if row.startswith("### "):
            kind = kinds[row[4:]]
        elif row.startswith("* "):
            match = re.fullmatch(
                r"\* (?:\*\*(?P<scope>[^*]+):\*\* )?(?P<text>.+) \(\[[0-9a-f]{7}\]"
                r"\(https://github.com/mikeng-io/nora/commit/(?P<sha>[0-9a-f]{40})\)\)",
                row,
            )
            assert match, row
            entries.append(
                plan.Entry(match["sha"], kind, match["scope"] or "", match["text"], False)
            )

    assert plan.render("6.5.1", "6.6.0", entries, "mikeng-io/nora", "2026-10-22") == expected


def test_the_pr_body_is_what_the_release_action_parses(repo, plan, tmp_path):
    commit(repo, "nora/f.py", "fix(x): repair a thing")
    out = tmp_path / "out"
    assert (
        plan.main(
            [
                "--repo",
                REPO,
                "--out",
                str(out),
                "--today",
                "2026-02-03",
            ]
        )
        == 0
    )
    body = (out / "body.md").read_text()
    assert body.startswith(":robot: I have created a release *beep* *boop*\n---\n\n\n## [1.0.1](")
    assert re.search(
        r"^## \[1\.0\.1\]\(https://github.com/owner/repo/compare/v1\.0\.0\.\.\.v1\.0\.1\) "
        r"\(2026-02-03\)$",
        body,
        re.M,
    )
    assert (out / "title.txt").read_text() == "chore(master): release 1.0.1\n"


def test_apply_moves_every_versioned_file_together(repo, plan, tmp_path):
    commit(repo, "nora/f.py", "feat: add a thing")
    assert (
        plan.main(
            [
                "--repo",
                REPO,
                "--bump",
                "minor",
                "--candidate",
                run("rev-parse", "HEAD").strip(),
                "--out",
                str(tmp_path / "o"),
                "--today",
                "2026-02-03",
            ]
        )
        == 0
    )
    assert json.loads((repo / ".release-please-manifest.json").read_text()) == {".": "1.1.0"}
    assert (repo / "nora/__init__.py").read_text() == '__version__ = "1.1.0"\n'
    assert 'version = "1.1.0"' in (repo / "pyproject.toml").read_text()
    lock = (repo / "uv.lock").read_text()
    assert 'name = "nora"\nversion = "1.1.0"' in lock
    assert 'name = "other"\nversion = "1.0.0"' in lock, "another package's version must not move"
    assert (repo / "CHANGELOG.md").read_text().startswith("# Changelog\n\n## [1.1.0](")


def test_a_tag_that_disagrees_with_the_manifest_is_an_error_not_a_release(repo, plan):
    (repo / ".release-please-manifest.json").write_text('{\n  ".": "1.0.5"\n}\n')
    with pytest.raises(ValueError, match="disagrees"):
        plan.previous_release(repo)


def test_a_file_that_does_not_hold_the_old_version_is_an_error(repo, plan):
    (repo / "nora/__init__.py").write_text('__version__ = "0.9.0"\n')
    with pytest.raises(ValueError, match="expected exactly one match"):
        plan.apply(repo, "1.0.0", "1.0.1", "## [1.0.1](x) (2026-01-01)\n")


def test_git_credentials_are_set_before_the_first_remote_operation_in_the_plan_step():
    """checkout drops its token and the repository is private, so `git fetch` without the
    helper fails on every push to master and no release PR is ever planned."""
    workflow = (ROOT / ".github/workflows/release-please.yml").read_text(encoding="utf-8")
    step = workflow[workflow.index("Open or update the release PR") :]

    remote = [step.index(op) for op in ("git fetch", "git push") if op in step]
    assert remote, "the plan step no longer talks to the remote"
    assert step.index("gh auth setup-git") < min(remote)


def test_bot_commits_are_attributed_to_the_app_not_a_generic_noreply_account():
    """`noreply@users.noreply.github.com` resolves to an unrelated GitHub account, so a
    commit made under it is credited to a stranger. The release App's own identity links."""
    for name in ("release-please.yml",):
        text = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
        assert "user.email 'noreply@users.noreply.github.com'" not in text, name
        assert '+${APP_SLUG}[bot]@users.noreply.github.com"' in text, name
        assert "RELEASE_APP_BOT_USER_ID" in text, name


@pytest.mark.parametrize(
    "subject", ["docs: clarify setup", "ci: improve checks", "config: adjust defaults"]
)
def test_internal_commit_types_on_runtime_paths_write_a_patch(repo, plan, subject):
    sha = commit(repo, "nora/note.py", subject)
    assert plan.main(["--repo", REPO, "--out", str(repo / "out")]) == 0
    assert json.loads((repo / ".release-please-manifest.json").read_text()) == {".": "1.0.1"}
    assert (repo / "out/title.txt").exists()
    body = (repo / "out/body.md").read_text()
    assert "### Maintenance" in body
    assert f"{subject.split(': ', 1)[1]} ([{sha[:7]}]" in body


def test_no_footer_selects_minor_only_the_owner_does(repo, plan):
    commit(repo, "nora/f.py", "feat: add a supported capability\n\nRelease-Bump: minor")
    assert plan.main(["--repo", REPO, "--out", str(repo / "out")]) == 0
    assert json.loads((repo / ".release-please-manifest.json").read_text()) == {".": "1.0.1"}
    assert "## [1.0.1]" in (repo / "CHANGELOG.md").read_text()


def test_assessed_candidate_must_still_be_the_prepared_head(repo, plan):
    assessed = commit(repo, "nora/f.py", "fix: repair a thing")
    commit(repo, "nora/g.py", "feat: add a later capability")
    with pytest.raises(ValueError, match="candidate changed"):
        plan.main(
            [
                "--repo",
                REPO,
                "--candidate",
                assessed,
                "--out",
                str(repo / "out"),
            ]
        )
    assert json.loads((repo / ".release-please-manifest.json").read_text()) == {".": "1.0.0"}
    assert not (repo / "out").exists()

    current = run("rev-parse", "HEAD").strip()
    assert (
        plan.main(
            [
                "--repo",
                REPO,
                "--candidate",
                current,
                "--out",
                str(repo / "out"),
            ]
        )
        == 0
    )
    assert json.loads((repo / ".release-please-manifest.json").read_text()) == {".": "1.0.1"}


def test_a_compatible_feature_can_ship_as_an_assessed_product_patch(repo, plan):
    commit(repo, "app/existing-feature.ts", "feat(app): improve an existing capability")
    assert plan.main(["--repo", REPO, "--out", str(repo / "out")]) == 0
    assert json.loads((repo / ".release-please-manifest.json").read_text()) == {".": "1.0.1"}
    assert "## [1.0.1]" in (repo / "CHANGELOG.md").read_text()


@pytest.mark.parametrize(
    "subject",
    ["change!: remove a verb", "change: remove a verb\n\nBREAKING CHANGE: the verb is gone"],
)
@pytest.mark.parametrize(("selected", "version"), [("patch", "1.0.1"), ("minor", "1.1.0")])
def test_the_owner_may_select_any_bump_for_a_declared_break(repo, plan, subject, selected, version):
    commit(repo, "nora/f.py", subject)
    source = run("rev-parse", "HEAD").strip()
    args = ["--repo", REPO, "--bump", selected, "--candidate", source, "--out", str(repo / "out")]
    assert plan.main(args) == 0
    assert json.loads((repo / ".release-please-manifest.json").read_text()) == {".": version}
    assert "### ⚠ BREAKING CHANGES" in (repo / "CHANGELOG.md").read_text()


@pytest.mark.parametrize(
    "subject",
    [
        "change!: remove a verb",
        "ci!: remove a supported command",
        "docs: remove a verb\n\nBREAKING CHANGE: the verb is gone",
        "change: remove a verb\n\nBREAKING-CHANGE:the verb is gone",
    ],
)
def test_a_break_releases_automatically_as_a_patch_listed_as_breaking(repo, plan, subject):
    """A breaking marker no longer holds the release queue: the host change is
    listed, and the deploy (not the version) refuses a host that is not ready."""
    commit(repo, "docs/note.md", subject)
    assert plan.main(["--repo", REPO, "--out", str(repo / "out")]) == 0
    assert json.loads((repo / ".release-please-manifest.json").read_text()) == {".": "1.0.1"}
    assert "### ⚠ BREAKING CHANGES" in (repo / "CHANGELOG.md").read_text()


def test_the_breaking_section_links_the_commit_and_copies_no_footer_text(repo, plan):
    """The release PR body is parsed by the publisher, so it carries no free
    commit text: the linked commit's footer says what the host must do."""
    sha = commit(
        repo,
        "nora/f.py",
        "feat!: move the site out\n\nBREAKING CHANGE: route / to <details> the portal.",
    )
    assert plan.main(["--repo", REPO, "--out", str(repo / "out")]) == 0
    body = (repo / "out/body.md").read_text()
    breaking = body.split("### ⚠ BREAKING CHANGES", 1)[1].split("\n### ", 1)[0]
    assert f"/commit/{sha})" in breaking
    assert "<details>" not in body and "route /" not in body


def test_notes_too_long_for_a_pull_request_are_counted_there_and_whole_in_the_changelog(repo, plan):
    entries = [plan.Entry(f"{n:040x}", "fix", "", f"repair {n:04d}", False) for n in range(900)]
    entries += [plan.Entry("a" * 40, "feat", "", "one feature", False)]
    entries += [plan.Entry("b" * 40, "fix", "", f"host change {n}", True) for n in range(3)]

    def section(keep=None):
        return plan.render("1.0.0", "2.0.0", entries, REPO, "2026-02-03", keep)

    body = plan.body(section, "c" * 40)
    breaking = body.split("### ⚠ BREAKING CHANGES", 1)[1].split("\n### ", 1)[0]
    fixes = body.split("### Bug Fixes", 1)[1].split("\n### ", 1)[0]
    shown, left = fixes.count("* repair"), int(re.search(r"\* and (\d+) more in", fixes)[1])

    assert len(section()) > 65_536 > len(body)
    assert breaking.count("* host change") == 3 and "more in" not in breaking
    assert "* one feature" in body and f"Release-Candidate: {'c' * 40}" in body
    assert shown > 100 and shown + fixes.count("* host change") + left == 903


def plan_files():
    return (
        ".release-please-manifest.json",
        "CHANGELOG.md",
        "nora/__init__.py",
        "pyproject.toml",
        "uv.lock",
    )


def test_manual_major_requires_full_current_candidate(repo, plan):
    source = commit(repo, "nora/f.py", "change!: remove supported behavior")
    args = ["--repo", REPO, "--bump", "major", "--out", str(repo / "out")]
    for candidate in (None, source[:7], "a" * 40):
        with pytest.raises(ValueError, match="candidate"):
            plan.main(args + (["--candidate", candidate] if candidate else []))
        assert json.loads((repo / ".release-please-manifest.json").read_text()) == {".": "1.0.0"}
    assert plan.main([*args, "--candidate", source]) == 0
    assert json.loads((repo / ".release-please-manifest.json").read_text()) == {".": "2.0.0"}


def test_breaking_merge_message_is_not_hidden(repo, plan):
    run("switch", "-qc", "topic")
    commit(repo, "docs/a.md", "docs: clarify behavior")
    run("switch", "-q", "master")
    run("merge", "--no-ff", "topic", "-m", "merge!: remove supported behavior")
    assert plan.main(["--repo", REPO, "--out", str(repo / "out")]) == 0
    assert "remove supported behavior" in (repo / "CHANGELOG.md").read_text()


def test_metadata_merge_publication_and_later_internal_change_do_not_loop(repo, plan):
    commit(repo, "nora/ordinary.py", "fix: repair behavior")
    source = run("rev-parse", "HEAD").strip()
    out = repo.parent / "release-output"
    run("switch", "-qc", plan.PR_HEAD)
    assert plan.main(["--repo", REPO, "--out", str(out)]) == 0
    assert f"Release-Candidate: {source}" in (out / "body.md").read_text()
    run("add", ".")
    run("commit", "-qm", "chore(master): release 1.0.1")
    run("switch", "-q", "master")
    run("merge", "--no-ff", plan.PR_HEAD, "-m", "merge: prepare release v1.0.1 (#1)")
    # The generated commit and its merge are excluded even before tagging.
    assert [e.type for e in plan.entries(source)] == []
    # A publication failure must not create another version on top of metadata.
    before = (repo / ".release-please-manifest.json").read_bytes()
    with pytest.raises(ValueError, match="disagrees"):
        plan.main(["--repo", REPO, "--out", str(out)])
    assert (repo / ".release-please-manifest.json").read_bytes() == before
    # release-please publishes this merge; planning resumes without another bump.
    run("tag", "v1.0.1")
    assert plan.main(["--repo", REPO, "--out", str(out)]) == 0
    assert (repo / ".release-please-manifest.json").read_bytes() == before
    commit(repo, "tests/new.py", "test: cover a detail")
    assert plan.main(["--repo", REPO, "--out", str(out)]) == 0
    assert json.loads((repo / ".release-please-manifest.json").read_text()) == {".": "1.0.1"}


def test_master_push_publishes_before_preparation_with_app_and_checked_auto_merge():
    workflow = release_workflow()
    assert set(workflow[True]) == {"push", "workflow_run", "workflow_dispatch"}
    # Each run whose verdict counts starts it as it ends.
    assert workflow[True]["workflow_run"] == {
        "workflows": ["CI", "Complete"], "types": ["completed"], "branches": ["master"],
    }
    assert workflow[True]["push"] == {"branches": ["master"]}
    job = workflow["jobs"]["release-please"]
    assert "concurrency" not in workflow, "a skipped run would take the place of one that waits"
    assert job["concurrency"] == {
        "group": "release-please", "cancel-in-progress": False, "queue": "max"}
    assert job["if"] == (
        "github.repository == 'mikeng-io/nora' && github.ref == 'refs/heads/master' && "
        "github.event.workflow_run.event != 'pull_request'")
    steps = job["steps"]
    app = next(s for s in steps if s.get("id") == "app")
    assert app["with"]["repositories"] == "${{ github.event.repository.name }}"
    assert set(app["with"]) == {
        "app-id",
        "private-key",
        "repositories",
        "permission-contents",
        "permission-pull-requests",
    }
    assert any(s.get("if") == "vars.RELEASE_APP_ID == ''" and "exit 1" in s["run"] for s in steps)
    publish = next(s for s in steps if s.get("id") == "release")
    prepare = next(s for s in steps if s.get("id") == "plan")
    assert steps.index(publish) < steps.index(prepare)
    assert publish["if"] == "github.event_name != 'workflow_dispatch' || inputs.action == 'publish'"
    assert publish["with"]["skip-github-pull-request"] is True
    assert publish["with"]["token"] == "${{ steps.app.outputs.token }}"  # noqa: S105
    assert prepare["if"] == "github.event_name != 'workflow_dispatch' || inputs.action == 'prepare'"
    script = prepare["run"]
    assert script.index("git fetch --tags") < script.index("python3 -m scripts.release_plan")
    assert "git checkout --detach origin/master" in script
    assert 'args=(--candidate "$source")' in script
    assert 'if [ "$EVENT" = workflow_dispatch ]; then' in script
    assert 'test "$source" = "$RELEASE_CANDIDATE"' in script
    assert 'args+=(--bump "$RELEASE_BUMP")' in script
    assert "git push --force-with-lease=" in script
    assert 'test "$source" = "$(git rev-parse origin/master)"' in script
    assert '--auto --merge --match-head-commit "$head"' in script
    assert '--subject "merge: prepare release v$version (#$number)"' in script
    assert "--admin" not in script
    assert re.findall(r"gh pr merge .*?(--\S+)", script) == ["--disable-auto", "--auto"]


@pytest.mark.parametrize(("workflow", "name", "limit"), [
    ("release-please", "release-please", 12), ("ci", "classify", 4),
    ("ci", "contracts", 5), ("ci", "graph-reader-pins", 5),
    ("ci", "checks", "${{ github.event_name == 'workflow_dispatch' && 8 || 4 }}"),
    ("affected", "affected-plan", 5), ("affected", "acceptance", 4),
    ("affected", "affected-shard", "${{ needs.affected-plan.outputs.full == 'true' && 20 || 14 }}"),
    ("complete", "classify", 10), ("complete", "complete-plan", 4),
    ("complete", "complete-shard", 18), ("complete", "complete-record", 6),
    ("complete", "complete-verdict", 10)])
def test_a_job_has_time_for_both_tries_of_its_checkout_and_its_work(workflow, name, limit):
    job = yaml.safe_load((ROOT / f".github/workflows/{workflow}.yml").read_text())["jobs"][name]
    assert job["timeout-minutes"] == limit


# Jobs that take the whole history, so each try of their checkout has longer.
_LONG_CHECKOUTS = {
    "affected-affected-shard", "complete-classify", "complete-complete-shard",
    "complete-complete-verdict", "release-please-release-please",
}


def _jobs_with_a_checkout() -> list:
    """Of the workflows a merge or a release waits for; `named` is started by hand."""
    found = []
    for workflow in ("ci", "affected", "complete", "release-please", "contribution-content"):
        jobs = yaml.safe_load((ROOT / f".github/workflows/{workflow}.yml").read_text())["jobs"]
        for name, job in jobs.items():
            if name != "named" and any(step.get("uses", "").startswith("actions/checkout@")
                                       for step in job.get("steps", ())):
                key = f"{workflow}-{name}"
                limits = (3, 5) if key in _LONG_CHECKOUTS else (1, 2)
                found.append(pytest.param(job, limits, id=key))
    return found


@pytest.mark.parametrize(("job", "limits"), _jobs_with_a_checkout())
def test_a_checkout_that_hangs_is_stopped_and_tried_once_more(job, limits):
    steps = job["steps"]
    first, second = (s for s in steps if s.get("uses", "").startswith("actions/checkout@"))
    between = steps[steps.index(first) + 1:steps.index(second)]
    assert [(s["if"], s["run"]) for s in between] == [(second["if"], "pkill -9 '^git' || true")]
    if "defaults" in job:  # that folder does not exist before the checkout
        assert between[0]["working-directory"] == "${{ github.workspace }}"
    assert (first["uses"], first["with"]) == (second["uses"], second["with"])
    once, again = limits
    assert (first["timeout-minutes"], first["continue-on-error"]) == (once, True)
    assert second["if"] == f"steps.{first['id']}.outcome != 'success'"
    assert second["timeout-minutes"] == again
    assert "continue-on-error" not in second, "without the code nothing may go on"


def test_automatic_release_verdict_precedes_branch_creation_and_uses_the_job_token():
    job = release_workflow()["jobs"]["release-please"]
    prepare = next(step for step in job["steps"] if step.get("id") == "plan")
    script = prepare["run"]
    gate = (
        'if [ "$EVENT" != workflow_dispatch ]; then\n'
        '  GH_TOKEN="$ACTIONS_TOKEN" python3 -m scripts.ci_plan release-verdict "$source" '
        "|| verdict=$?\n"
    )
    assert (
        script.index("python3 -m scripts.release_plan")
        < script.index("grep -qx 'eligible=true'")
        < script.index(gate)
        < script.index("git switch -C")
    )
    assert job["timeout-minutes"] == 12
    assert job["permissions"]["actions"] == "read"
    assert prepare["env"]["ACTIONS_TOKEN"] == "${{ github.token }}"  # noqa: S105
    assert prepare["env"]["GH_TOKEN"] == "${{ steps.app.outputs.token }}"  # noqa: S105


@pytest.mark.parametrize(
    "actor,trigger,allowed",
    [
        ("owner", "owner", True),
        ("other", "owner", False),
        ("owner", "other", False),
    ],
)
def test_owner_dispatch_and_rerun_identity_are_both_required(actor, trigger, allowed):
    steps = release_workflow()["jobs"]["release-please"]["steps"]
    guard = next(s for s in steps if s.get("name") == "Admit only owner dispatches and reruns")
    assert guard["if"] == "github.event_name == 'workflow_dispatch'"
    assert guard["env"]["TRIGGERING_ACTOR"] == "${{ github.triggering_actor }}"
    result = subprocess.run(  # noqa: S603 -- repository-owned workflow shell
        ["bash", "-c", guard["run"]],
        env={**os.environ, "OWNER": "owner", "ACTOR": actor, "TRIGGERING_ACTOR": trigger},
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode == 0) is allowed


def test_concurrent_master_push_reprepares_same_version_and_complete_range(repo, workflow_repo):
    state = workflow_repo
    first = commit(repo, "nora/first.py", "fix: restore an existing behavior")
    run("push", "origin", "master")
    second = commit(repo, "nora/later.py", "fix: include a concurrent change")
    run("push", "origin", "HEAD:refs/heads/later")
    run("reset", "--hard", first)
    state.write_text(json.dumps({"advance": second}))
    result = run_plan_shell()
    assert result.returncode == 0, result.stderr
    assert "master advanced" in result.stdout
    assert not json.loads(state.read_text()).get("queued")
    assert json.loads((repo / ".release-please-manifest.json").read_text()) == {".": "1.0.1"}
    # Actions can coalesce pushes; the next run picks current remote master,
    # replaces the same generated branch/PR and still plans 1.0.1, never 1.0.2.
    result = run_plan_shell()
    assert result.returncode == 0, result.stderr
    queued = json.loads(state.read_text())["queued"]
    assert len(queued) == 1 and queued[0]["source"] == second
    changelog = (repo / "CHANGELOG.md").read_text()
    assert (
        "restore an existing behavior" in changelog and "include a concurrent change" in changelog
    )
    assert json.loads((repo / ".release-please-manifest.json").read_text()) == {".": "1.0.1"}
    # Validate the real generated commit/body against the required source check.
    from scripts.check_contribution_content import pr_problems

    item = {
        "title": "chore(master): release 1.0.1",
        "body": json.loads(state.read_text())["body"],
        "user": {"login": "release[bot]", "type": "Bot"},
        "labels": [{"name": "autorelease: pending"}],
        "base": {"sha": second},
        "head": {
            "sha": queued[0]["head"],
            "ref": os.environ["PR_HEAD"],
            "repo": {"full_name": REPO},
        },
    }
    commits = [
        {
            "sha": queued[0]["head"],
            "parents": [{"sha": second}],
            "commit": {"message": run("show", "-s", "--format=%B", "HEAD")},
        }
    ]
    assert pr_problems(item, REPO, release_login="release[bot]", commits=commits) == []


def test_a_second_look_at_the_same_master_keeps_the_prepared_commit(
    repo, workflow_repo, monkeypatch,
):
    commit(repo, "nora/a.py", "fix: repair behavior")
    run("push", "origin", "master")
    # Two dates, or git would give both commits one name.
    for date in ("2026-01-01T00:00:00Z", "2026-01-01T00:05:00Z"):
        monkeypatch.setenv("GIT_COMMITTER_DATE", date)
        result = run_plan_shell()
        assert result.returncode == 0, result.stderr
    first, second = json.loads(workflow_repo.read_text())["queued"]
    assert first == second


@pytest.mark.parametrize("newer_push", [False, True], ids=["same-commit", "newer-push"])
def test_a_run_that_ends_keeps_the_version_the_owner_selected(
    repo, workflow_repo, monkeypatch, newer_push,
):
    source = commit(repo, "nora/a.py", "fix: repair behavior")
    run("push", "origin", "master")
    monkeypatch.setenv("EVENT", "workflow_dispatch")
    monkeypatch.setenv("RELEASE_BUMP", "minor")
    monkeypatch.setenv("RELEASE_CANDIDATE", source)
    assert run_plan_shell().returncode == 0
    if newer_push:
        run("switch", "--detach", source)
        commit(repo, "nora/b.py", "fix: repair another behavior")
        run("push", "origin", "HEAD:master")
    monkeypatch.setenv("EVENT", "workflow_run")
    result = run_plan_shell()
    assert result.returncode == 0, result.stderr
    prepared = run("ls-remote", "origin", os.environ["PR_HEAD"]).split()[0]
    version = json.loads(run("show", f"{prepared}:.release-please-manifest.json"))["."]
    assert version == "1.1.0"


def test_workflow_refuses_replaced_pr_head_before_enabling_auto_merge(repo, workflow_repo):
    commit(repo, "nora/a.py", "fix: repair behavior")
    run("push", "origin", "master")
    workflow_repo.write_text(json.dumps({"head_race": True}))
    result = run_plan_shell()
    assert result.returncode == 1, result.stderr
    assert not json.loads(workflow_repo.read_text()).get("queued")


@pytest.mark.parametrize("case", ["red", "green", "a run ended", "later", "ineligible", "owner"])
def test_prepare_shell_gates_only_eligible_pushes(repo, workflow_repo, monkeypatch, case):
    if case != "ineligible":
        commit(repo, "nora/first.py", "fix: repair the first behavior")
        commit(repo, "nora/second.py", "fix: repair the second behavior")
    source = commit(repo, "docs/note.md", "docs: explain setup")
    run("push", "origin", "master")
    if case == "a run ended":
        monkeypatch.setenv("EVENT", "workflow_run")
    if case == "owner":
        monkeypatch.setenv("EVENT", "workflow_dispatch")
        monkeypatch.setenv("RELEASE_BUMP", "patch")
        monkeypatch.setenv("RELEASE_CANDIDATE", source)
    workflow_repo.write_text(json.dumps({
        "red": case in ("red", "ineligible", "owner"), "later": case == "later"}))

    result = run_plan_shell()
    state = json.loads(workflow_repo.read_text())
    assert result.returncode == (1 if case == "red" else 0), result.stderr
    assert state.get("judged", []) == ([] if case in ("ineligible", "owner") else [source])
    eligible = str(case != "ineligible").lower()
    assert f"eligible={eligible}" in Path(os.environ["GITHUB_OUTPUT"]).read_text().splitlines()
    branch = run("ls-remote", "origin", os.environ["PR_HEAD"])
    if case in ("green", "a run ended", "owner"):
        assert branch.startswith(state["queued"][0]["head"])
        assert state["pr_calls"] == ["list", "create", "view", "merge"]
        changelog = (repo / "CHANGELOG.md").read_text()
        assert "repair the first behavior" in changelog
        assert "repair the second behavior" in changelog
    elif case == "later":
        assert branch and state["pr_calls"] == ["list", "create"]
    else:
        assert not branch and state.get("pr_calls", []) == (["list"] if case == "red" else [])
        assert run("rev-parse", "HEAD").strip() == source
        if case == "red":
            assert "Complete verdict: failure" in result.stderr


def test_workflow_refuses_stale_owner_source_before_preparing(repo, workflow_repo, monkeypatch):
    source = commit(repo, "nora/a.py", "fix: repair behavior")
    commit(repo, "docs/b.md", "docs: describe a later change")
    run("push", "origin", "master")
    monkeypatch.setenv("EVENT", "workflow_dispatch")
    monkeypatch.setenv("RELEASE_BUMP", "major")
    monkeypatch.setenv("RELEASE_CANDIDATE", source)
    result = run_plan_shell()
    assert result.returncode == 1, result.stderr
    assert json.loads((repo / ".release-please-manifest.json").read_text()) == {".": "1.0.0"}
    assert json.loads(workflow_repo.read_text()) == {}


def test_docs_only_range_does_not_write_versions(repo, plan, capsys):
    commit(repo, "docs/note.md", "docs: clarify setup")
    assert plan.main(["--repo", REPO, "--out", str(repo / "out")]) == 0
    assert "eligible=false" in capsys.readouterr().out
    assert json.loads((repo / ".release-please-manifest.json").read_text()) == {".": "1.0.0"}
    assert not (repo / "out").exists()
