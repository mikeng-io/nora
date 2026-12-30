"""Unit tests for --corpora and --offline-stub on the eval CLI."""

from __future__ import annotations

# ruff: noqa: F811 - pytest resolves imported fixture names.
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from aiohttp import web

from evals import runner_cli
from evals.plan import SourceCut, plan_main
from tests.unit.test_eval_runner_cli import CUT_MS, declared_case, inputs_for  # noqa: F401


class _FakeRequest:
    def __init__(self, body: dict) -> None:
        self._body = body

    async def json(self) -> dict:
        return self._body


async def test_offline_stub_ends_a_reflection_and_a_turn_and_refuses_other_calls() -> None:
    wake_req = _FakeRequest({
        "tools": [{"function": {"name": "graph_commit"}}],
        "messages": [{"role": "user", "content": "<changes>pending</changes>"}],
    })
    resp = await runner_cli._offline_reflection_stub(wake_req)  # type: ignore[arg-type]
    assert resp.status == 200
    assert resp.content_type == "text/event-stream"
    assert resp.headers["x-omniroute-model"] == "offline-reflection-stub"
    assert b"Nothing to write." in resp.body and b"data: [DONE]" in resp.body

    turn_req = _FakeRequest({
        "tools": [{"function": {"name": "message_send"}}],
        "messages": [{"role": "user", "content": "hello"}],
    })
    turn = await runner_cli._offline_reflection_stub(turn_req)  # type: ignore[arg-type]
    assert turn.status == 200

    other_req = _FakeRequest({
        "tools": [{"function": {"name": "generated_tool"}}],
        "messages": [{"role": "user", "content": "hello"}],
    })
    with pytest.raises(web.HTTPServiceUnavailable):
        await runner_cli._offline_reflection_stub(other_req)  # type: ignore[arg-type]


async def test_offline_stub_refuses_live_plan() -> None:
    class _LivePreflight(runner_cli.OfflineRun):
        async def preflight(self, args):
            del args
            return SimpleNamespace(
                plan=SimpleNamespace(model_gateway=object()),
                trials=[],
            )

    with pytest.raises(ValueError, match="--offline-stub cannot be combined with a --live plan"):
        await _LivePreflight().run(SimpleNamespace(
            saved_database="saved", keep_templates=False,
            reuse_template=None, reuse_cut=None, offline_stub=True,
        ))


@pytest.mark.parametrize("flags, limit", [([], 3), (["--concurrency", "1"], 1)])
def test_run_cli_parses_trial_concurrency(flags, limit) -> None:
    class _Recording:
        async def run(self, args):
            assert args.concurrency == limit
            return 0

    assert runner_cli.run_main(["--plan", "p.json", *flags], offline=_Recording()) == 0


@pytest.mark.parametrize("flags, reason", [
    (["--concurrency", "0"], "must be positive"),
    (["--resave-checkpoints"], "checkpoints are frozen"),
])
def test_run_refuses_checkpoint_writes_and_invalid_concurrency(flags, reason, capsys):
    assert runner_cli.run_main(["--plan", "p.json", *flags]) == 2
    assert reason in capsys.readouterr().err


def test_corpora_and_offline_stub_cli_options(tmp_path: Path, inputs_for, monkeypatch) -> None:
    inputs = inputs_for(declared_case("unused"))
    private_corpora = tmp_path / "private-corpora"
    private_corpora.mkdir()
    case = declared_case("private-window")
    case["stimuli"] = [{"id": "win", "window": {"duration": "30m"}}]
    case["expect"] = []
    (private_corpora / "private_day.yaml").write_text(yaml.safe_dump({
        "schema_version": 1, "corpus": "private_day",
        "defaults": {"k": 1, "bind": "pass@k"}, "cases": [case],
    }), encoding="utf-8")
    seen: list[tuple[Path, bool]] = []

    class _Recording:
        async def run(self, args):
            seen.append((args.corpora, args.offline_stub))
            return 0

    assert runner_cli.run_main(
        ["--plan", "p.json", "--corpora", str(private_corpora), "--offline-stub"],
        offline=_Recording(),
    ) == 0
    assert seen == [(private_corpora, True)]

    async def _cut(_url: str) -> SourceCut:
        return SourceCut(source="test", alembic_head="head", watermark_ms=CUT_MS)

    monkeypatch.setenv(
        "NORA_EVAL_REVOCATION_AUTHORITY_URL", "postgresql+asyncpg://u:p@localhost:5432/nora",
    )
    out = tmp_path / "plan.json"
    rc = plan_main(
        [
            "private_day", "--corpora", str(private_corpora), "--out", str(out),
            "--source-url", "postgresql+asyncpg://u:p@localhost:5432/src",
            "--config", str(inputs.config),
        ],
        root=inputs.root, lock_path=inputs.lock_path, read_cut=_cut,
    )
    assert rc == 0 and out.is_file()
    assert "private-window@1" in out.read_text(encoding="utf-8")


def test_window_wait_bound_scales_with_configured_wake_bound() -> None:
    from evals.journey_graph import wait_bound
    from nora.subject.window_run import DEFAULT_MAX_WAKES

    subject = SimpleNamespace(
        cfg=SimpleNamespace(
            cognition=SimpleNamespace(tick_seconds=30.0, session_timeout_seconds=180.0),
        ),
    )
    assert wait_bound(subject, "window") == (  # type: ignore[arg-type]
        DEFAULT_MAX_WAKES * wait_bound(subject, "wake_closed")  # type: ignore[arg-type]
    )


def test_private_corpus_edit_after_approval_is_refused(
    tmp_path: Path, inputs_for, monkeypatch, capsys,
) -> None:
    import hashlib
    import json

    from evals.approvals import append_approval
    from tests.integration.subject.eval_runner_support import GeneratedModel

    inputs = inputs_for(declared_case("unused"))
    source = "postgresql+asyncpg://u:p@127.0.0.1:1/src"
    cut = SourceCut(source="src", alembic_head="head", watermark_ms=CUT_MS)
    monkeypatch.setenv(
        "NORA_EVAL_REVOCATION_AUTHORITY_URL", "postgresql+asyncpg://u:p@127.0.0.1:2/nora",
    )

    async def _cut(_url: str) -> SourceCut:
        return cut

    private_corpora = tmp_path / "private-corpora"
    private_corpora.mkdir()
    case = declared_case("private-window")
    case["stimuli"] = [{"id": "win", "window": {"duration": "30m"}}]
    case["expect"] = []
    corpus_file = private_corpora / "private_day.yaml"
    corpus_file.write_text(yaml.safe_dump({
        "schema_version": 1, "corpus": "private_day",
        "defaults": {"k": 1, "bind": "pass@k"}, "cases": [case],
    }), encoding="utf-8")

    plan_path = tmp_path / "private-plan.json"
    rc = plan_main(
        [
            "private_day", "--corpora", str(private_corpora), "--out", str(plan_path),
            "--source-url", source, "--config", str(inputs.config),
        ],
        root=inputs.root, lock_path=inputs.lock_path, read_cut=_cut,
    )
    assert rc == 0
    plan_bytes = plan_path.read_bytes()
    expected_sha = hashlib.sha256(corpus_file.read_bytes()).hexdigest()
    assert json.loads(plan_bytes)["corpora"] == [{
        "corpus": "private_day", "k": 1, "bind": "pass@k",
        "cases": ["private-window@1"], "sha256": expected_sha,
    }]
    append_approval("plan", hashlib.sha256(plan_bytes).hexdigest(), path=inputs.approvals)

    # Mutate the private window after approval (30m -> 45m): preflight must refuse before dispatch.
    corpus_file.write_text(
        corpus_file.read_text(encoding="utf-8").replace("30m", "45m"), encoding="utf-8",
    )
    model = GeneratedModel()
    offline = runner_cli.OfflineRun(
        root=inputs.root, corpora=private_corpora, lock_path=inputs.lock_path,
        calibration_path=inputs.calibration, approvals_path=inputs.approvals,
        rubrics=inputs.rubrics, model=model, read_cut=_cut,
    )
    capsys.readouterr()
    rc = runner_cli.run_main(
        [
            "--plan", str(plan_path), "--corpora", str(private_corpora),
            "--source-url", source, "--config", str(inputs.config),
            "--identity", str(inputs.identity), "--policy", str(inputs.policy),
            "--evidence-root", str(inputs.evidence), "--saved-database", "saved_db",
        ],
        offline=offline,
    )
    assert rc == 2
    assert "changed after plan approval" in capsys.readouterr().err
    assert model.requests == [] and not list(inputs.evidence.glob("run-*"))


def test_repo_tracked_corpus_omits_sha256_and_refuses_external_substitution(
    tmp_path: Path, inputs_for, monkeypatch, capsys,
) -> None:
    import hashlib
    import json
    import subprocess

    from evals.approvals import append_approval
    from tests.integration.subject.eval_runner_support import GeneratedModel

    inputs = inputs_for(declared_case("unused"))
    source = "postgresql+asyncpg://u:p@127.0.0.1:1/src"
    cut = SourceCut(source="src", alembic_head="head", watermark_ms=CUT_MS)
    monkeypatch.setenv(
        "NORA_EVAL_REVOCATION_AUTHORITY_URL", "postgresql+asyncpg://u:p@127.0.0.1:2/nora",
    )

    async def _cut(_url: str) -> SourceCut:
        return cut

    repo_corpora = inputs.root / "evals" / "corpora"
    repo_corpora.mkdir(parents=True)
    repo_file = repo_corpora / "repo_day.yaml"
    repo_file.write_text(yaml.safe_dump({
        "schema_version": 1, "corpus": "repo_day",
        "defaults": {"k": 1, "bind": "pass@k"}, "cases": [declared_case("repo-case")],
    }), encoding="utf-8")
    subprocess.run(["git", "-C", str(inputs.root), "add", str(repo_file)], check=True)  # noqa: S603
    subprocess.run(  # noqa: S603
        ["git", "-C", str(inputs.root), "-c", "user.name=Generated",
         "-c", "user.email=generated@example.test", "-c", "commit.gpgsign=false",
         "commit", "-qm", "track repo corpus"],
        check=True,
    )
    repo_plan = tmp_path / "repo-plan.json"
    assert plan_main(
        [
            "repo_day", "--corpora", str(repo_corpora), "--out", str(repo_plan),
            "--source-url", source, "--config", str(inputs.config),
        ],
        root=inputs.root, lock_path=inputs.lock_path, read_cut=_cut,
    ) == 0
    repo_plan_bytes = repo_plan.read_bytes()
    assert "sha256" not in json.loads(repo_plan_bytes)["corpora"][0]
    append_approval("plan", hashlib.sha256(repo_plan_bytes).hexdigest(), path=inputs.approvals)

    spoof_dir = tmp_path / "spoof-corpora"
    spoof_dir.mkdir()
    (spoof_dir / "repo_day.yaml").write_bytes(repo_file.read_bytes())
    model = GeneratedModel()
    spoof_offline = runner_cli.OfflineRun(
        root=inputs.root, corpora=spoof_dir, lock_path=inputs.lock_path,
        calibration_path=inputs.calibration, approvals_path=inputs.approvals,
        rubrics=inputs.rubrics, model=model, read_cut=_cut,
    )
    capsys.readouterr()
    rc = runner_cli.run_main(
        [
            "--plan", str(repo_plan), "--corpora", str(spoof_dir),
            "--source-url", source, "--config", str(inputs.config),
            "--identity", str(inputs.identity), "--policy", str(inputs.policy),
            "--evidence-root", str(inputs.evidence),
        ],
        offline=spoof_offline,
    )
    assert rc == 2
    assert "does not match approved commit blob" in capsys.readouterr().err
    assert model.requests == [] and not list(inputs.evidence.glob("run-*"))


def test_exempt_repo_corpus_captured_bytes_mismatch_commit_blob_is_refused(
    tmp_path: Path, inputs_for, monkeypatch, capsys,
) -> None:
    import hashlib
    import json
    import subprocess

    from evals.approvals import append_approval
    from tests.integration.subject.eval_runner_support import GeneratedModel

    inputs = inputs_for(declared_case("unused"))
    source = "postgresql+asyncpg://u:p@127.0.0.1:1/src"
    cut = SourceCut(source="src", alembic_head="head", watermark_ms=CUT_MS)
    monkeypatch.setenv(
        "NORA_EVAL_REVOCATION_AUTHORITY_URL", "postgresql+asyncpg://u:p@127.0.0.1:2/nora",
    )

    async def _cut(_url: str) -> SourceCut:
        return cut

    repo_corpora = inputs.root / "evals" / "corpora"
    repo_corpora.mkdir(parents=True)
    case = declared_case("repo-window")
    case["stimuli"] = [{"id": "win", "window": {"duration": "30m"}}]
    case["expect"] = []
    repo_file = repo_corpora / "repo_day.yaml"
    repo_file.write_text(yaml.safe_dump({
        "schema_version": 1, "corpus": "repo_day",
        "defaults": {"k": 1, "bind": "pass@k"}, "cases": [case],
    }), encoding="utf-8")
    subprocess.run(["git", "-C", str(inputs.root), "add", str(repo_file)], check=True)  # noqa: S603
    subprocess.run(  # noqa: S603
        ["git", "-C", str(inputs.root), "-c", "user.name=Generated",
         "-c", "user.email=generated@example.test", "-c", "commit.gpgsign=false",
         "commit", "-qm", "track repo window corpus"],
        check=True,
    )

    repo_plan = tmp_path / "repo-plan.json"
    assert plan_main(
        [
            "repo_day", "--corpora", str(repo_corpora), "--out", str(repo_plan),
            "--source-url", source, "--config", str(inputs.config),
        ],
        root=inputs.root, lock_path=inputs.lock_path, read_cut=_cut,
    ) == 0
    repo_plan_bytes = repo_plan.read_bytes()
    assert "sha256" not in json.loads(repo_plan_bytes)["corpora"][0]
    append_approval("plan", hashlib.sha256(repo_plan_bytes).hexdigest(), path=inputs.approvals)

    # Simulate a TOCTOU swap: clean_head passes and path resolves inside the repo,
    # while the bytes captured by read_bytes differ from the commit's blob (30m -> 45m).
    real_read_bytes = Path.read_bytes
    altered = repo_file.read_bytes().replace(b"30m", b"45m")

    def _swapped_read_bytes(self: Path) -> bytes:
        if self.resolve() == repo_file.resolve():
            return altered
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", _swapped_read_bytes)
    model = GeneratedModel()
    offline = runner_cli.OfflineRun(
        root=inputs.root, corpora=repo_corpora, lock_path=inputs.lock_path,
        calibration_path=inputs.calibration, approvals_path=inputs.approvals,
        rubrics=inputs.rubrics, model=model, read_cut=_cut,
    )
    capsys.readouterr()
    rc = runner_cli.run_main(
        [
            "--plan", str(repo_plan), "--corpora", str(repo_corpora),
            "--source-url", source, "--config", str(inputs.config),
            "--identity", str(inputs.identity), "--policy", str(inputs.policy),
            "--evidence-root", str(inputs.evidence), "--saved-database", "saved_db",
        ],
        offline=offline,
    )
    assert rc == 2
    assert "does not match approved commit blob" in capsys.readouterr().err
    assert model.requests == [] and not list(inputs.evidence.glob("run-*"))
