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


async def test_offline_reflection_stub_answers_wake_and_refuses_other_calls() -> None:
    wake_req = _FakeRequest({
        "tools": [{"function": {"name": "graph_commit"}}],
        "messages": [{"role": "user", "content": "<agenda>pending</agenda>"}],
    })
    resp = await runner_cli._offline_reflection_stub(wake_req)  # type: ignore[arg-type]
    assert resp.status == 200
    assert resp.content_type == "text/event-stream"
    assert resp.headers["x-omniroute-model"] == "offline-reflection-stub"
    assert b"Nothing to write." in resp.body and b"data: [DONE]" in resp.body

    other_req = _FakeRequest({
        "tools": [{"function": {"name": "message_send"}}],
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
