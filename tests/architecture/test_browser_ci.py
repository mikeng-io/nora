"""The browser job cannot disappear behind a successful aggregate.

A skipped journey would report success, so the job must install what the journey
needs, in order, before it starts.
"""

import json
from pathlib import Path

import yaml


def _job() -> dict:
    jobs = yaml.safe_load(
        (Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml").read_text()
    )["jobs"]
    return jobs


def test_the_browser_job_runs_the_named_module_on_pr_heads():
    jobs = _job()
    job = jobs["browser"]
    assert "github.event_name == 'workflow_dispatch'" in job["if"]
    assert "needs.classify.outputs.plan" in job["if"]
    assert "&& 90 || 15" in job["timeout-minutes"]
    assert job["env"]["NORA_TEST_MAX_WORKERS"] == "4"
    assert "browser" in jobs["checks"]["needs"]
    steps = job["steps"]
    names = [s.get("name") for s in steps]
    journey = next(s for s in steps if s.get("name") == "Scoped web retrieval browser journey")
    assert journey["run"].strip() == (
        "uv run python -m scripts.pytest_gate tests/integration/test_web_browse_journey.py"
    )
    assert journey["env"]["NORA_TEST_CHROME_REQUIRED"] == "1"  # without Chromium it fails
    assert "if" not in journey  # a started job always runs the named module
    install = next(s for s in steps if "scripts/ci-chromium.sh" in (s.get("run") or ""))
    baseline = next(s for s in steps if s.get("name") == "Configure baseline apt indexes")
    assert baseline["run"].strip() == "bash scripts/ci-apt-baseline.sh"
    assert names.index(baseline["name"]) < names.index(install["name"])
    assert names.index(install["name"]) < names.index(journey["name"])
    node = next(s for s in steps if s.get("uses", "").startswith("actions/setup-node@"))
    assert node["with"]["node-version"] == "24.22.1"
    # The web app's check takes the same Chromium, so its library is pinned to the same release.
    web = next(s for s in steps if s.get("name") == "Web app conventions in the browser")
    assert web["run"].split("\n")[:2] == [
        "npm ci --prefix portal", "npm run check:browser --prefix portal"]
    assert "if" not in web
    assert names.index(install["name"]) < names.index(web["name"])
    root = Path(__file__).resolve().parents[2]
    packages = json.loads((root / "portal/package.json").read_text())["devDependencies"]
    pinned = packages["playwright-core"]
    assert f"playwright@{pinned} install" in (root / "scripts/ci-chromium.sh").read_text()
