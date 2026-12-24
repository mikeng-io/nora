"""The selected Ory jobs cannot disappear behind a successful aggregate."""

import re
import shutil
from pathlib import Path

import pytest
import yaml

from scripts import ci_ory, ci_plan

ROOT = Path(__file__).resolve().parents[2]
HALVES = {"ory": "gate", "ory-journey": "journey"}


@pytest.mark.parametrize("path", [
    "deploy/ory/keto/namespaces.ts", "deploy/ory/kratos/identity.schema.json",
    "nora/infra/ory/kratos.py", "nora/people/app/identity_resolution.py",
    "nora/domain/management.py", "scripts/check_ory_clients.py", "uv.lock",
    "scripts/ci_ory.py",
    "tests/integration/managed_ory.py", "tests/integration/test_a_new_api_ory.py",
    *ci_ory.modules("gate"), *ci_ory.modules("journey"),
])
def test_managed_identity_changes_require_the_real_ory_job(path):
    plan = ci_plan.classify([path])
    assert plan["ory"] and plan["ory-journey"]
    needs = {name: {"result": "success" if selected else "skipped"}
             for name, selected in plan.items()}
    needs["classify"] = {"result": "success"}
    assert ci_plan.verify(plan, needs)
    needs["ory-journey"]["result"] = "skipped"
    assert not ci_plan.verify(plan, needs)
    needs["ory-journey"]["result"] = "success"
    needs["ory"]["result"] = "skipped"
    assert not ci_plan.verify(plan, needs)


def _ory_jobs() -> dict:
    return yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]


def _contract_step(job: dict) -> str:
    return next(s for s in job["steps"] if s.get("name") == "Managed identity contracts")["run"]


def test_each_ory_job_runs_its_own_half():
    jobs = _ory_jobs()
    for name, half in HALVES.items():
        assert _contract_step(jobs[name]) == f"uv run python -m scripts.ci_ory {half}"


def test_the_halves_are_existing_files_that_never_overlap():
    gate, journey = ci_ory.modules("gate"), ci_ory.modules("journey")
    both = gate + journey
    assert len(both) == len(set(both))
    assert [path for path in both if not (ROOT / path).is_file()] == []


def test_every_module_that_starts_real_ory_runs_in_an_ory_job():
    """The two that need a browser are the exception: they have a job of their own."""
    uses = {
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "tests").rglob("test_*.py")
        if re.search(r"^\s*(?:from|import) .*\bmanaged_ory\b", path.read_text(), re.MULTILINE)
    }
    assert uses, "no test imports managed_ory; this check reads the wrong name"
    run = {*ci_ory.modules("gate"), *ci_ory.modules("journey")}
    assert uses - run == {"tests/integration/test_managed_portal_browser.py",
                          "tests/integration/test_app_in_the_portal_browser.py"}


def test_a_new_ory_test_joins_the_journey_job_by_its_name(tmp_path):
    new = "tests/integration/test_a_new_api_ory.py"
    (tmp_path / new).parent.mkdir(parents=True)
    shutil.copy(ROOT / "tests/integration/test_person_caller_ory.py", tmp_path / new)
    assert new in ci_ory.modules("journey", tmp_path)
    assert new not in ci_ory.modules("gate", tmp_path)


def test_an_empty_or_unknown_half_never_starts_the_test_runner(monkeypatch):
    started = []
    monkeypatch.setattr(ci_ory.os, "execv", lambda *args: started.append(args))
    monkeypatch.setattr(ci_ory, "GATE", ())
    with pytest.raises(SystemExit, match="no Ory test modules for gate"):
        ci_ory.main(["gate"])
    with pytest.raises(ValueError, match="unknown Ory job"):
        ci_ory.main(["both"])
    assert started == []


def test_the_journey_job_mirrors_the_ory_gate_wiring():
    jobs = _ory_jobs()
    ory, journey = jobs["ory"], jobs["ory-journey"]
    assert journey["if"] == ory["if"].replace("['ory']", "['ory-journey']")
    assert journey["timeout-minutes"] == ory["timeout-minutes"]
    assert journey["env"] == ory["env"]
    names = [s.get("name") for s in journey["steps"]]
    for required in (
        "Start disposable pinned Ory services",
        "Execute policy and production-client contracts",
        "Managed identity contracts",
        "Remove disposable services and data",
    ):
        assert required in names
    assert (names.index("Start disposable pinned Ory services")
            < names.index("Managed identity contracts")
            < names.index("Remove disposable services and data"))



def test_manual_full_backend_runs_with_its_pinned_ory_dependencies():
    jobs = _ory_jobs()
    job = jobs["ory"]
    assert "github.event_name == 'workflow_dispatch'" in job["if"]
    steps = job["steps"]
    names = [s.get("name") for s in steps]
    full = next(s for s in steps if s.get("name") == "Selected backend acceptance")
    startup = next(s for s in steps if s.get("name") == "Start disposable pinned Ory services")
    redis = next(s for s in steps if s.get("name") == "Install Redis for isolated eval subjects")
    portal = next(s for s in steps if s.get("name") == "Install portal browser test dependencies")
    baseline = next(s for s in steps if s.get("name") == "Configure baseline apt indexes")
    assert "docker compose -p nora-ory-contract -f deploy/ory/compose.yaml up" in startup["run"]
    assert names.index(startup["name"]) < names.index(full["name"])
    assert names.index(full["name"]) < names.index("Remove disposable services and data")
    assert full["if"] == "github.event_name == 'workflow_dispatch'"
    assert redis["if"] == full["if"]
    assert names.index(redis["name"]) < names.index(full["name"])
    assert redis["run"].strip() == "bash scripts/install-redis.sh"
    assert baseline["run"].strip() == "bash scripts/ci-apt-baseline.sh"
    assert baseline["if"] == full["if"]
    assert names.index(baseline["name"]) < names.index(redis["name"])
    assert names.index(baseline["name"]) < names.index(portal["name"])
    installer = (Path(__file__).resolve().parents[2] / "scripts/install-redis.sh").read_text()
    baseline_script = (
        Path(__file__).resolve().parents[2] / "scripts/ci-apt-baseline.sh"
    ).read_text()
    assert 'APT::Architecture-Variants "";' in baseline_script
    assert "/etc/apt/apt.conf.d/" in baseline_script
    assert "#clear APT::Architecture-Variants;" in baseline_script
    assert "/etc/apt/apt.conf" in baseline_script
    assert "run_logged sudo apt-get update" in baseline_script
    assert "packages.microsoft.com" in baseline_script
    assert "apt_variants_configured" in baseline_script
    assert "apt-cache policy redis-server" in installer
    assert "apt-cache policy redis-server | awk" not in installer
    assert "apt-cache policy redis-server exited" in installer
    assert "redis-server apt candidate" in installer
    assert "APT_BASELINE_OPTIONS" not in installer
    assert "APT::Architecture-Variants=" not in installer
    assert "log_command apt-cache" in installer
    assert "run_logged sudo apt-get" in installer
    assert "add-apt-repository -y universe" in installer
    assert "/etc/apt/sources.list.d/ubuntu.sources" in installer
    assert "/etc/apt/sources.list" in installer
    assert "archive.ubuntu.com" in installer
    assert "VERSION_CODENAME" in installer
    assert "Components: main universe" in installer
    assert re.search(r"redis:7\.4-bookworm@sha256:[0-9a-f]{64}", installer)
    assert "docker create" in installer and "docker cp" in installer
    assert "redis-server --version" in installer
    assert "install path succeeded" in installer
    assert "for attempt in 1 2 3" in installer
    assert "apt-get install -y redis-server" in installer
    assert portal["if"] == full["if"]
    assert names.index(portal["name"]) < names.index(full["name"])
    assert "npm ci --prefix app" in portal["run"]
    assert "playwright install --with-deps chromium" in portal["run"]
    assert "if targets == 'ALL'" in full["run"]
    assert "--ignore" not in full["run"] and "continue-on-error" not in full
    assert "&& 90 || 5" in job["timeout-minutes"]
    assert job["env"]["NORA_TEST_MAX_WORKERS"] == "4"
    assert not any(s.get("name") == full["name"] for s in jobs["contracts"]["steps"])
