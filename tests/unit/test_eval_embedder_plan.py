"""Plan creation and run preflight bind the configured embedding fingerprint."""

import hashlib
import json
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
import yaml

from evals import runner as runner_module
from evals import runner_cli
from evals.judge_lock import JudgeLock, write_lock
from evals.outcome import PASS
from evals.plan import SourceCut, plan_main
from evals.runner import Runner, Trial
from nora.domain.run_budget import RunBudget
from nora.infra.embedder import fingerprint
from nora.subject import sandbox_registration
from nora.subject.obtain import SubjectSpec
from tests.integration.subject.eval_runner_support import (
    CUT_MS,
    GeneratedModel,
    case,
    declared_case,
    say,
)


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


async def test_offline_reuse_clones_each_moment_from_one_kept_chain(tmp_path, monkeypatch):
    source = "postgresql+asyncpg://generated@127.0.0.1:1/generated_eval"
    earlier = case((say("message"),), (), name="earlier")
    later = replace(earlier, id="later", anchor=replace(earlier.anchor, before_ms=CUT_MS + 1000))
    cut = datetime.fromtimestamp(CUT_MS / 1000, UTC)
    latest = cut + timedelta(seconds=1)
    root = "generated-kept"
    old, current = "a" * 40, "b" * 40
    async with AsyncExitStack() as stack:
        templates = sandbox_registration.RegisteredTemplates(
            stack, code_sha=current, reuse_template=root, reuse_commits=(old,), reuse_moments=True,
        )
        keep_early = templates._moment_name(source, root, cut, old)
        keep_late = templates._moment_name(source, root, latest, old)

        async def catalog(_source):
            return keep_early, keep_late, templates._moment_name(source, root, latest, current)

        async def get(*_args, **_kwargs):
            return root

        checked = []

        async def verify(*_args):
            pass

        async def ready(_source, name, at, registration_cut):
            assert registration_cut == latest
            templates._remember_gate(source, name, at, registration_cut, 6 if at == cut else 4)

        async def verify_cut(_url, before_ms, registration_cut):
            assert registration_cut == latest
            checked.append(before_ms)

        async def compose(*_args):
            return Trial(PASS)

        clones = []

        @asynccontextmanager
        async def clone(_source, *, template, name):
            clones.append(template)
            yield source

        monkeypatch.setattr(sandbox_registration, "kept_templates", catalog)
        monkeypatch.setattr(templates, "get", get)
        monkeypatch.setattr(templates, "verify_trial", verify)
        monkeypatch.setattr(runner_module, "verify_trial_cut", verify_cut)
        monkeypatch.setattr(templates, "_ready_kept_moment", ready)
        monkeypatch.setattr(runner_module, "sandbox_database", clone)
        runner = Runner(
            source_url=source, subject=SubjectSpec("", tmp_path), model=GeneratedModel(),
            template_cut=latest, moments=(latest, cut), judge_model="generated",
            budget=RunBudget(max_requests=1, max_output_tokens=1), registered_templates=templates,
        )
        monkeypatch.setattr(runner, "_compose", compose)
        await runner.prepare_moments(earlier)
        assert (await runner._restore(earlier)).verdict == PASS
        assert (await runner._restore(later)).verdict == PASS
        assert clones == [keep_early, keep_late]
        assert checked == [later.anchor.before_ms]
        assert templates.reused_moment_commit == old
