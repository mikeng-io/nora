"""A path starts the component jobs that build, test or read it, and no other."""

from __future__ import annotations

import pytest

from scripts import ci_plan


@pytest.mark.parametrize(("path", "jobs"), [
    ("deploy/whatsapp-bridge/bridge.js", {"whatsapp-bridge", "codeql-javascript"}),
    ("deploy/whatsapp-bridge/bridge.test.mjs", {"whatsapp-bridge", "codeql-javascript"}),
    ("deploy/whatsapp-bridge/package-lock.json",
     {"whatsapp-bridge", "codeql-javascript", "dependency-review"}),
    ("deploy/signal-bridge/Dockerfile", set()),
    ("docker-compose.yml", set()),
    ("assets/nora-crest.png", set()),
    ("assets/nora-emblem.svg", {"portal-static"}),
    ("deploy/portal/Caddyfile", {"portal-static"}),
    (".release-please-manifest.json", {"portal-static"}),
    ("deploy/ory/compose.yaml", {"ory", "ory-journey", "portal-browser", "aws"}),
    ("deploy/postgres/image", {"aws"}),
    ("config.example.toml", {"aws"}),
    ("Makefile", {"python"}),
    ("plugins/hk/nora_hk/weather/records.py", {"python", "codeql-python"}),
    (".github/workflows/affected.yml", {"codeql-actions"}),
    (".github/dependabot.yml", {"codeql-actions"}),
])
def test_a_path_starts_only_the_jobs_that_read_it(path, jobs):
    plan = ci_plan.classify([path])
    assert {job for job, selected in plan.items() if selected} == {"contracts", *jobs}


def test_the_document_corpus_starts_both_web_apps():
    plan = ci_plan.classify(["nora/documents/corpus.json"])
    assert plan["portal"] and plan["portal-static"]


@pytest.mark.parametrize("path", [
    ".github/workflows/ci.yml", ".github/ci-images.txt",
    ".github/actions/setup-ci-images/action.yml",
    "scripts/ci_plan.py", "a-new-folder/file.py", "new-root-file.toml",
])
def test_the_pipeline_itself_and_an_unknown_path_start_every_job(path):
    assert all(ci_plan.classify([path]).values())
