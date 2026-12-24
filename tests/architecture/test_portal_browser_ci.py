"""The portal-browser job cannot disappear behind a successful aggregate.

A skipped journey would report success, so the job must install what the journey
needs, in order, before it starts.
"""

from pathlib import Path

import yaml


def _job() -> dict:
    jobs = yaml.safe_load(
        (Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml").read_text()
    )["jobs"]
    return jobs


def test_the_portal_browser_job_runs_the_named_module_on_pr_heads():
    jobs = _job()
    job = jobs["portal-browser"]
    assert "github.event_name == 'workflow_dispatch'" in job["if"]
    assert "needs.classify.outputs.plan" in job["if"]
    assert "&& 90 || 15" in job["timeout-minutes"]
    assert job["env"]["NORA_TEST_MAX_WORKERS"] == "4"
    assert "portal-browser" in jobs["checks"]["needs"]
    steps = job["steps"]
    names = [s.get("name") for s in steps]
    journey = next(s for s in steps if s.get("name") == "Managed portal browser journey")
    assert journey["run"] == (
        "uv run python -m scripts.pytest_gate tests/integration/test_managed_portal_browser.py"
    )
    assert "if" not in journey  # a started job always runs the named module
    app = next(s for s in steps if s.get("name") == "App inside the portal")
    assert "scripts.pytest_gate tests/integration/test_app_in_the_portal_browser.py" in app["run"]
    assert app["env"]["NORA_TEST_CHROME_REQUIRED"] == "1" and "if" not in app
    install = next(s for s in steps if "playwright install" in (s.get("run") or ""))
    baseline = next(s for s in steps if s.get("name") == "Configure baseline apt indexes")
    images = next(s for s in steps if "scripts.ci_images pull" in (s.get("run") or ""))
    assert baseline["run"].strip() == "bash scripts/ci-apt-baseline.sh"
    assert names.index(baseline["name"]) < names.index(install["name"])
    assert names.index(install["name"]) < names.index(journey["name"])
    assert names.index(images["name"]) < names.index(journey["name"])
    assert max(map(names.index, (images["name"], install["name"]))) < names.index(app["name"])
    assert "$(cat deploy/postgres/image)" in images["run"]
    assert "docker compose -f deploy/ory/compose.yaml pull" in images["run"]
    mirror = next(s for s in steps if s.get("uses") == "./.github/actions/setup-ci-images")
    assert steps.index(mirror) < steps.index(images)
    node = next(s for s in steps if s.get("uses", "").startswith("actions/setup-node@"))
    assert node["with"]["node-version"] == "24.22.1"
