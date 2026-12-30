"""A release repository in a temporary folder, and the release workflow's real shell run in it."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scripts import ci_turn

ROOT = Path(__file__).resolve().parents[2]
REPO = "owner/repo"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolves its own module by name
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def plan():
    sys.path.insert(0, str(ROOT))
    return load("release_plan")


def run(*args: str, when: str | None = None) -> str:
    env = {**os.environ, **({"GIT_COMMITTER_DATE": when} if when else {})}
    return subprocess.check_output(["git", *args], text=True, env=env)  # noqa: S603


@pytest.fixture
def repo(tmp_path, monkeypatch, plan):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(plan, "ROOT", tmp_path)
    run("init", "-q", "-b", "master")
    run("config", "user.email", "test@example.invalid")
    run("config", "user.name", "Test")
    run("config", "core.hooksPath", "/dev/null")
    (tmp_path / ".release-please-manifest.json").write_text('{\n  ".": "1.0.0"\n}\n')
    (tmp_path / "nora").mkdir()
    (tmp_path / "nora/__init__.py").write_text('__version__ = "1.0.0"\n')
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "nora"\nversion = "1.0.0"\n')
    (tmp_path / "uv.lock").write_text(
        '[[package]]\nname = "other"\nversion = "1.0.0"\n\n'
        '[[package]]\nname = "nora"\nversion = "1.0.0"\nsource = { editable = "." }\n'
    )
    (tmp_path / "CHANGELOG.md").write_text("# Changelog\n\n## [1.0.0](x) (2026-01-01)\n")
    run("add", ".")
    run("commit", "-qm", "chore: initial")
    run("tag", "v1.0.0")
    return tmp_path


def commit(repo: Path, path: str, subject: str, when: str | None = None) -> str:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(target.read_text() + "x" if target.exists() else "x")
    run("add", ".")
    run("commit", "-qm", subject, when=when)
    return run("rev-parse", "HEAD").strip()


def release_workflow():
    return yaml.safe_load((ROOT / ".github/workflows/release-please.yml").read_text())


@pytest.fixture
def workflow_repo(repo, monkeypatch):
    """Run the real plan shell against a local git remote, fake verdict and fake GitHub CLI."""
    import shutil

    harness = repo.parent / (repo.name + "-harness")
    harness.mkdir()
    remote = harness / "origin.git"
    run("init", "--bare", str(remote))
    run("remote", "add", "origin", str(remote))
    run("push", "origin", "master", "--tags")
    # Run the production module in the synthetic repository without committing
    # harness plumbing or making that plumbing another release input.
    scripts = repo / "scripts"
    scripts.mkdir()
    (scripts / "__init__.py").write_text("")
    for name in ("release_plan.py", "release_scope.py"):
        shutil.copyfile(ROOT / "scripts" / name, scripts / name)
    shutil.copyfile(ROOT / "release-please-config.json", repo / "release-please-config.json")
    (repo / ".git/info/exclude").write_text("scripts/\nrelease-please-config.json\n")
    state = harness / "gh-state.json"
    state.write_text("{}")
    (scripts / "ci_plan.py").write_text("""\
import json, os, pathlib, subprocess, sys
path = pathlib.Path(os.environ["GH_STATE"])
state = json.loads(path.read_text())
source = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
assert sys.argv[1:] == ["release-verdict", source]
assert os.environ["GH_TOKEN"] == "job"
state.setdefault("judged", []).append(source)
path.write_text(json.dumps(state))
if state.get("red"):
    sys.exit("Complete verdict: failure")
if state.get("later"):
    sys.exit(3)
if state.get("blocked"):
    sys.exit(4)
""")
    binary = harness / "bin"
    binary.mkdir()
    gh = binary / "gh"
    gh.write_text("""#!/usr/bin/env python3
import json, os, pathlib, subprocess, sys
state = pathlib.Path(os.environ['GH_STATE'])
s = json.loads(state.read_text())
a = sys.argv[1:]
assert os.environ["GH_TOKEN"] == "app"
if a[0] == "pr":
    s.setdefault("pr_calls", []).append("disable" if "--disable-auto" in a else a[1])
def git(*args):
    return subprocess.check_output(['git', *args], text=True).strip()
if a == ['auth', 'setup-git']:
    pass
elif a[:2] == ['pr', 'list']:
    if s.get('advance'):
        git('--git-dir', os.environ['LOCAL_REMOTE'], 'update-ref',
            'refs/heads/master', s.pop('advance'))
    print(s.get('number', ''))
elif a[:2] == ['pr', 'create']:
    assert a[a.index('--head') + 1] == os.environ['PR_HEAD']
    assert a[a.index('--base') + 1] == 'master'
    assert a[a.index('--label') + 1] == 'autorelease: pending'
    s['number'] = 1
    s['body'] = pathlib.Path(a[a.index('--body-file') + 1]).read_text()
    print('https://example.invalid/pull/1')
elif a[:3] == ['pr', 'edit', '1']:
    s.setdefault('edits', []).append({
        'head': git('ls-remote', 'origin', os.environ['PR_HEAD']).split()[0],
        'auto': bool(s.get('auto')), 'title': a[a.index('--title') + 1]})
    s['body'] = pathlib.Path(a[a.index('--body-file') + 1]).read_text()
elif a[:5] == ['pr', 'view', '1', '--json', 'state,autoMergeRequest']:
    print(s.get('state', 'OPEN'), 'true' if s.get('auto') else 'false')
elif a == ['pr', 'merge', '1', '--disable-auto']:
    assert s.pop('auto')
elif a[:3] == ['pr', 'view', '1']:
    assert a[3:] == ['--json', 'headRefOid', '--jq', '.headRefOid']
    current = git('ls-remote', 'origin', os.environ['PR_HEAD']).split()[0]
    print('c' * 40 if s.get('head_race') else current)
elif a[:3] == ['pr', 'merge', '1'] and s.get('refusals'):
    s['refusals'] -= 1
    state.write_text(json.dumps(s))
    sys.exit('Pull request is in clean status')
elif a[:3] == ['pr', 'merge', '1']:
    head = a[a.index('--match-head-commit') + 1]
    assert git('ls-remote', 'origin', os.environ['PR_HEAD']).split()[0] == head
    source = git('rev-parse', head + '^')
    assert git('ls-remote', 'origin', 'master').split()[0] == source
    assert '--auto' in a and '--merge' in a and '--admin' not in a
    assert a[a.index('--subject') + 1].startswith('merge: prepare release v')
    assert 'Release-Candidate: ' + source in s['body']
    s.setdefault('queued', []).append({'head': head, 'source': source})
    s['auto'] = head
else:
    raise AssertionError('Unexpected gh call: ' + repr(a))
state.write_text(json.dumps(s))
""")
    gh.chmod(0o755)
    scratch = harness / "runner"
    scratch.mkdir()
    monkeypatch.setenv("PATH", str(binary) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("GH_STATE", str(state))
    monkeypatch.setenv("GH_TOKEN", "app")
    monkeypatch.setenv("ACTIONS_TOKEN", "job")
    monkeypatch.setenv("LOCAL_REMOTE", str(remote))
    monkeypatch.setenv("RUNNER_TEMP", str(scratch))
    monkeypatch.setenv("GITHUB_OUTPUT", str(scratch / "output"))
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("PR_HEAD", "release-please--branches--master--components--nora")
    monkeypatch.setenv("EARLY", ci_turn.EARLY)
    monkeypatch.setenv("APP_SLUG", "synthetic-release")
    monkeypatch.setenv("APP_BOT_ID", "123")
    monkeypatch.setenv("EVENT", "push")
    # Real push events have no manual bump/candidate inputs.
    monkeypatch.setenv("RELEASE_BUMP", "")
    monkeypatch.setenv("RELEASE_CANDIDATE", "")
    return state


def run_plan_shell():
    step = next(
        s for s in release_workflow()["jobs"]["release-please"]["steps"] if s.get("id") == "plan"
    )
    return subprocess.run(  # noqa: S603 -- repository-owned workflow shell
        ["bash", "-c", step["run"]],
        capture_output=True,
        text=True,
        check=False,
    )
