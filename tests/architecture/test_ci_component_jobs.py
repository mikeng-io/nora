"""A path starts the component jobs that build, test or read it, and no other."""

from __future__ import annotations

import pytest

from scripts import ci_plan


@pytest.mark.parametrize(("path", "jobs"), [
    ("deploy/whatsapp-bridge/bridge.js", {"whatsapp-bridge", "codeql-javascript"}),
    ("deploy/whatsapp-bridge/bridge.test.mjs", {"whatsapp-bridge", "codeql-javascript"}),
    ("deploy/whatsapp-bridge/package-lock.json",
     {"whatsapp-bridge", "codeql-javascript", "dependency-review"}),
    ("deploy/voice-sidecar/src/controller.mjs", {"whatsapp-bridge", "codeql-javascript"}),
    ("deploy/signal-bridge/Dockerfile", set()),
    ("docker-compose.yml", set()),
    ("assets/nora-crest.png", set()),
    ("assets/nora-emblem.svg", {"portal-static"}),
    ("portal/src/styles.css", {"portal-static", "browser"}),
    ("deploy/portal/Caddyfile", {"portal-static", "aws"}),
    ("deploy/portal/Dockerfile", {"portal-static", "aws"}),
    (".release-please-manifest.json", {"portal-static"}),
    ("deploy/ory/compose.yaml", {"ory", "ory-journey", "aws"}),
    ("deploy/postgres/image", {"aws", "ory", "ory-journey"}),
    ("config.example.toml", {"aws"}),
    ("Makefile", {"python"}),
    ("plugins/hk/nora_hk/weather/records.py", {"python", "codeql-python"}),
    ("tests/fixtures/group_music.json", {"portal-static", "python"}),
    ("nora/agent/catalog/entries/__init__.py",
     {"portal-static", "python", "codeql-python", "graph-reader-pins"}),
    (".github/workflows/affected.yml", {"codeql-actions", "dependency-review"}),
    (".github/dependabot.yml", {"codeql-actions"}),
])
def test_a_path_starts_only_the_jobs_that_read_it(path, jobs):
    plan = ci_plan.classify([path])
    assert {job for job, selected in plan.items() if selected} == {"contracts", *jobs}


@pytest.mark.parametrize(("path", "scanner"), [
    ("deploy/computer/computerd.py", "codeql-python"),
    ("voice-lab/server.py", "codeql-python"),
    ("voice-lab/spikes/sidecar/spike.mjs", "codeql-javascript"),
    ("deploy/computer/requirements.txt", "dependency-review"),
])
def test_a_scanner_reads_its_kind_of_file_in_every_folder(path, scanner):
    plan = ci_plan.classify([path])
    assert {job for job, selected in plan.items() if selected} == {"contracts", scanner}


def test_the_document_corpus_starts_the_web_app():
    plan = ci_plan.classify(["nora/documents/corpus.json"])
    assert plan["portal-static"]


@pytest.mark.parametrize("path", [
    ".github/workflows/ci.yml", ".github/ci-images.txt",
    ".github/actions/setup-ci-images/action.yml",
    "scripts/ci_plan.py", "a-new-folder/file.py", "new-root-file.toml",
])
def test_the_pipeline_itself_and_an_unknown_path_start_every_job(path):
    assert all(ci_plan.classify([path]).values())
