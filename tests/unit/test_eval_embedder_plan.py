"""Plan creation and run preflight bind the configured embedding fingerprint."""

import hashlib
import json

import pytest
import yaml

from evals import runner_cli
from evals.judge_lock import JudgeLock, write_lock
from evals.plan import SourceCut, plan_main
from nora.infra.embedder import fingerprint
from tests.integration.subject.eval_runner_support import declared_case


@pytest.fixture(autouse=True)
def _generated_revocation_authority(monkeypatch):
    monkeypatch.setenv(
        "NORA_EVAL_REVOCATION_AUTHORITY_URL",
        "postgresql+asyncpg://generated:generated@127.0.0.1:2/generated_authority",
    )


def test_run_plan_refuses_embedder_fingerprint_drift_before_reading_the_source(
    tmp_path, example_config_path, monkeypatch, capsys,
):
    cut = SourceCut(source="generated", alembic_head="generated", watermark_ms=1)
    sha = "a" * 40
    samples = tmp_path / "corpora"
    samples.mkdir()
    (samples / "generated.yaml").write_text(yaml.safe_dump({
        "schema_version": 1, "corpus": "generated",
        "defaults": {"k": 1, "bind": "pass@k"},
        "cases": [declared_case("generated")],
    }))
    lock = tmp_path / "judge.lock"
    write_lock(JudgeLock(1, "generated", "judge", "served", "subject", "generated",
                         1024, None, None), lock)
    original = "generated.gguf@123456789abc"
    changed = "generated.gguf@abcdef123456"
    text = example_config_path.read_text()
    old_model = next(line for line in text.splitlines() if line.startswith("embedder_model = "))
    content = (text.replace("embed = false", "embed = true", 1)
               .replace(old_model, f'embedder_model = "{original}"', 1))
    example_config_path.write_text(content)
    plan = tmp_path / "plan.json"
    source = "generated"
    calls = []

    async def read_cut(url: str) -> SourceCut:
        assert url == source
        calls.append(url)
        return cut

    monkeypatch.setattr("evals.plan.clean_head", lambda _: sha)
    args = ["--source-url", source, "--config", str(example_config_path)]
    assert plan_main(["generated", "--out", str(plan), *args], corpora=samples,
                     lock_path=lock, read_cut=read_cut) == 0
    assert json.loads(plan.read_bytes())["embedder"] == {
        "fingerprint": fingerprint(original), "upstream": None,
    }
    digest = hashlib.sha256(plan.read_bytes()).hexdigest()

    def approval(kind, seen, *, path):
        assert (kind, seen, path) == ("plan", digest, None)

    monkeypatch.setattr(runner_cli, "require_approval", approval)
    monkeypatch.setattr(runner_cli, "clean_head", lambda _: sha)

    async def stop_at_source(url: str) -> SourceCut:
        await read_cut(url)
        raise ValueError("generated source boundary reached")

    runner = runner_cli.OfflineRun(lock_path=lock, read_cut=stop_at_source)
    run_args = ["--plan", str(plan), *args]
    assert runner_cli.run_main(run_args, offline=runner) == 2
    assert "generated source boundary reached" in capsys.readouterr().err

    example_config_path.write_text(content.replace(original, changed))
    assert runner_cli.run_main(run_args, offline=runner) == 2
    assert "embedder dependency changed" in capsys.readouterr().err
    assert calls == [source, source]


def test_a_live_plan_refuses_an_embedder_this_host_cannot_resolve(
    tmp_path, example_config_path, monkeypatch, capsys,
):
    samples = tmp_path / "corpora"
    samples.mkdir()
    (samples / "generated.yaml").write_text(yaml.safe_dump({
        "schema_version": 1, "corpus": "generated",
        "defaults": {"k": 1, "bind": "pass@k"},
        "cases": [declared_case("generated")],
    }))
    lock = tmp_path / "judge.lock"
    write_lock(JudgeLock(1, "generated", "judge", "served", "subject", "generated",
                         1024, None, None), lock)
    text = example_config_path.read_text().replace("embed = false", "embed = true", 1)
    old_url = next(line for line in text.splitlines() if line.startswith("embedder_url = "))
    monkeypatch.setattr("evals.plan.clean_head", lambda _: "a" * 40)
    monkeypatch.setattr("evals.plan.live_gateway", lambda cfg, lock: None)
    reached = []

    async def read_cut(url: str) -> SourceCut:
        reached.append(url)
        raise ValueError("generated source boundary reached")

    args = ["generated", "--out", str(tmp_path / "plan.json"), "--source-url", "generated",
            "--config", str(example_config_path), "--live", "--max-requests", "1"]
    for url, expected in (("http://embedder.generated.invalid:8080", "--embedder-url"),
                          ("http://127.0.0.1:18080", "generated source boundary reached")):
        example_config_path.write_text(text.replace(old_url, f'embedder_url = "{url}"', 1))
        assert plan_main(args, corpora=samples, lock_path=lock, read_cut=read_cut) == 2
        assert expected in capsys.readouterr().err
    assert reached == ["generated"]
