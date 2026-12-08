"""The plan command and fail-closed offline run preflight."""

import asyncio
import hashlib
import json
import stat
import subprocess
import tomllib
from contextlib import AsyncExitStack
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial

import httpx
import pytest
import tomli_w

from evals import judge_lock, runner_cli, template_watchdog, templates_cli
from evals.__main__ import main as eval_main
from evals.approvals import append_approval
from evals.case import Counterfactual
from evals.outcome import AXES, ERROR, PASS, UNKNOWN
from evals.plan import Plan, SourceCut, canonical_bytes, plan_main
from evals.projection_schema import EvidenceItem, Projection
from evals.receipt import USAGE, ReceiptDirectory, RecordedTrial
from evals.receipt_integrity import receipt_content_id
from evals.runner import Runner, Trial
from evals.runner_sdk import trial_name
from nora.agent.replay_capture import WireAttempt, record_served_headers
from nora.domain.run_budget import RunBudget
from nora.subject import sandbox_registration
from nora.subject.embedder_dependency import EmbedderDependency
from nora.subject.eval_evidence import read_events
from nora.subject.obtain import SubjectSpec
from tests.integration.subject.eval_runner_support import (
    CUT_MS,
    MODEL_UPSTREAM,
    ROUTED_JUDGE,
    GeneratedModel,
    case,
    check,
    configure_live_models,
    declared_case,
    evidence_run,
    say,
)
from tests.integration.subject.eval_runner_support import (
    inputs_for as inputs_for,
)

SOURCE = "postgresql+asyncpg://generated:generated@127.0.0.1:1/generated_eval"
AUTHORITY_SENTINEL = "generated-authority-secret"
AUTHORITY = f"postgresql+asyncpg://generated:{AUTHORITY_SENTINEL}@127.0.0.1:2/generated_authority"
AUTHORITY_ID = {
    "driver": "postgresql+asyncpg", "host": "127.0.0.1", "port": 2,
    "database": "generated_authority",
}
CUT = SourceCut(source="generated_eval", alembic_head="revision", watermark_ms=42)


@pytest.fixture(autouse=True)
def _offline_startup_sweep(monkeypatch):
    monkeypatch.setenv("NORA_EVAL_REVOCATION_AUTHORITY_URL", AUTHORITY)

    async def sweep(_templates, _source):
        return ()

    monkeypatch.setattr(runner_cli.RegisteredTemplates, "sweep", sweep)


async def source_cut(source):
    if source != SOURCE:
        raise ValueError("source cut unavailable")
    return CUT


def prepare(inputs, *options, selector="generated", out=None, read_cut=source_cut):
    path = out or inputs.plan
    return plan_main([selector, "--out", str(path), "--source-url", SOURCE, *options],
                     root=inputs.root, corpora=inputs.corpora, lock_path=inputs.lock_path,
                     read_cut=read_cut)


def approved(inputs, **changes):
    if changes:
        payload = json.loads(inputs.plan.read_bytes())
        inputs.plan.write_bytes(canonical_bytes(payload | changes))
    append_approval("plan", hashlib.sha256(inputs.plan.read_bytes()).hexdigest(),
                    path=inputs.approvals)


def run(inputs, *, model=None, source=SOURCE, options=(), **collaborators):
    model = model or GeneratedModel()
    offline = runner_cli.OfflineRun(
        root=inputs.root, corpora=inputs.corpora, lock_path=inputs.lock_path,
        calibration_path=inputs.calibration, approvals_path=inputs.approvals,
        rubrics=inputs.rubrics, model=model, read_cut=source_cut, **collaborators)
    return runner_cli.run_main(
        ["--plan", str(inputs.plan), "--source-url", source, "--config", str(inputs.config),
         "--identity", str(inputs.identity), "--policy", str(inputs.policy),
         "--evidence-root", str(inputs.evidence), *options], offline=offline)


def declare_restore(tmp_path):
    prefill = tmp_path / "prefill.txt"
    prefill.write_bytes(b"generated blocks")
    return prefill, ["--restore-check", "--prefill", str(prefill)]


def test_plan_is_canonical_and_keeps_the_corpus_without_dispatch(tmp_path, inputs_for, capsys):
    inputs = inputs_for(declared_case("z"), declared_case("a", judge=True), k=2)
    config = tomllib.loads(inputs.config.read_text())
    config["relevance_gate"]["enabled"] = config["participation"]["enabled"] = True
    config["relevance_gate"]["shadow"] = False
    inputs.config.write_text(tomli_w.dumps(config))
    alt = tmp_path / "another.json"
    options = ("--config", str(inputs.config))
    assert prepare(inputs, *options) == prepare(inputs, *options, out=alt) == 0
    data = alt.read_bytes()
    assert data == inputs.plan.read_bytes()
    plan = json.loads(data)
    assert data == (json.dumps(plan, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                               allow_nan=False) + "\n").encode()
    assert set(plan) == {"schema_version", "subject_sha", "subject_pins", "lock_hash", "source_cut",
                         "budget", "model_gateway", "corpora", "restore_check",
                         "revocation_authority"}
    assert plan["schema_version"] == 2 and plan["model_gateway"] is plan["restore_check"] is None
    assert plan["subject_pins"] == {"relevance_gate": False, "participation": False}
    assert plan["source_cut"] == CUT.model_dump()
    assert plan["revocation_authority"] == AUTHORITY_ID
    assert AUTHORITY_SENTINEL.encode() not in data
    assert plan["budget"] == {
        "estimated_requests": 6, "max_requests": 6, "max_output_tokens": 40_000}
    assert plan["corpora"] == [{"corpus": "generated", "k": 2, "bind": "pass@k",
                               "cases": ["a@1", "z@1"]}]
    preview = capsys.readouterr().out
    assert hashlib.sha256(data).hexdigest() in preview
    assert SOURCE not in preview and AUTHORITY_SENTINEL not in preview
    assert not list(inputs.evidence.glob("run-*"))


def test_live_plan_names_the_route_models(inputs_for):
    inputs = inputs_for(declared_case("a", judge=True))
    configure_live_models(inputs.config)
    text = inputs.config.read_text()
    text = text.replace('comprehension_text_model = ""',
                        'comprehension_text_model = "generated-comprehension"')
    text = text.replace(
        '[media.describe.image]\nenabled = true\nmodel = "ollamacloud/glm-5.3-flash"',
        '[media.describe.image]\nenabled = true\nmodel = "generated-describer"')
    inputs.config.write_text(text)
    assert prepare(inputs, "--live", "--max-requests", "20", "--config", str(inputs.config)) == 0
    assert json.loads(inputs.plan.read_bytes())["model_gateway"] == {
        "upstream": MODEL_UPSTREAM,
        "models": [
            "generated-comprehension", "generated-describer", "generated-routed-judge",
            "generated-subject",
            "mimo-v2.6-flash", "nora-gate", "nora-judge", "ollamacloud/deepseek-v4-flash:0731",
            "ollamacloud/glm-5.3-flash",
        ],
    }


def test_live_plan_refuses_two_upstreams(inputs_for, capsys):
    inputs = inputs_for(declared_case("a"))
    configure_live_models(inputs.config)
    with inputs.config.open("a") as config:
        config.write('provider = "other"\n[providers.other]\n'
                     'base_url = "http://127.0.0.1:1/v1"\napi_key_env = "GENERATED_OTHER_KEY"\n')
    assert prepare(inputs, "--live", "--max-requests", "20", "--config", str(inputs.config)) == 2
    assert "requires one model gateway upstream" in capsys.readouterr().err
    assert not inputs.plan.exists()


def test_live_plan_refuses_direct_provider_media(inputs_for, capsys):
    inputs = inputs_for(declared_case("a"))
    assert prepare(inputs, "--live", "--max-requests", "20", "--config", str(inputs.config)) == 2
    assert "direct-provider media lane" in capsys.readouterr().err
    assert not inputs.plan.exists()


@pytest.mark.parametrize("change", ["route", "upstream"])
def test_run_refuses_changed_live_gateway(tmp_path, inputs_for, capsys, change):
    inputs = inputs_for(declared_case("a", judge=True))
    configure_live_models(inputs.config)
    _, options = declare_restore(tmp_path)
    assert prepare(
        inputs, "--live", "--max-requests", "20", "--config", str(inputs.config), *options) == 0
    approved(inputs)
    original = ROUTED_JUDGE if change == "route" else MODEL_UPSTREAM
    changed = "generated-new-route" if change == "route" else "http://127.0.0.1:1/v1"
    inputs.config.write_text(inputs.config.read_text().replace(original, changed))
    assert run(inputs, diagnose=lambda *_: False) == 2
    assert "model gateway changed" in capsys.readouterr().err
    assert not list(inputs.evidence.glob("run-*"))


def test_plan_refuses_legacy_only_corpora(inputs_for, capsys):
    inputs = inputs_for()
    (inputs.corpora / "generated.yaml").write_text("cases: []\n")
    assert prepare(inputs) == 2
    assert "no v1 corpus found" in capsys.readouterr().err
    assert not inputs.plan.exists()


def test_live_plan_requires_request_cap_before_reading_source_cut(inputs_for, capsys):
    inputs = inputs_for(declared_case("a"))
    configure_live_models(inputs.config)
    reads = []

    async def read_cut(source):
        reads.append(source)
        return CUT

    options = ("--live", "--config", str(inputs.config))
    assert prepare(inputs, *options, read_cut=read_cut) == 2
    assert "--max-requests" in capsys.readouterr().err
    assert reads == [] and not inputs.plan.exists()
    assert prepare(inputs, *options, "--max-requests", "20", read_cut=read_cut) == 0
    assert reads == [SOURCE]


def test_planning_estimate_counts_message_advance_and_judged_row_per_trial(inputs_for, capsys):
    scenario = declared_case("a", judge=True)
    scenario["stimuli"].append({"id": "advance", "advance": {"by": "1s"}})
    inputs = inputs_for(scenario, k=2)
    assert prepare(inputs) == 0
    assert "planning estimate: 6 requests" in capsys.readouterr().out
    assert Plan.read(inputs.plan.read_bytes()).budget.estimated_requests == 6


def test_plan_refuses_a_name_that_is_both_a_corpus_and_suite(inputs_for, capsys):
    inputs = inputs_for(declared_case("a"))
    manifest = inputs.corpora / "generated.yaml"
    manifest.write_text(manifest.read_text().replace("corpus: generated", "corpus: smoke"))
    assert prepare(inputs, selector="smoke") == 2
    assert "names both a corpus and a suite" in capsys.readouterr().err


def test_dirty_checkout_refuses_plan_and_run(inputs_for, capsys):
    inputs = inputs_for(declared_case("a"))
    assert prepare(inputs) == 0
    approved(inputs)
    (inputs.root / "untracked").write_text("generated")
    assert prepare(inputs) == run(inputs) == 2
    assert capsys.readouterr().err.count("checkout is dirty") == 2


def test_run_refuses_without_a_run_plan(capsys):
    with pytest.raises(SystemExit) as stop:
        runner_cli.run_main([])
    assert stop.value.code == 2
    assert "--plan" in capsys.readouterr().err


@pytest.mark.parametrize("approval", ["missing", "other", "plan_only"])
def test_run_refuses_a_plan_nobody_approved(inputs_for, capsys, approval):
    inputs = inputs_for(declared_case("a"))
    assert prepare(inputs) == 0
    if approval == "other":
        append_approval("plan", hashlib.sha256(b"another plan").hexdigest(), path=inputs.approvals)
    if approval == "plan_only":
        inputs.approvals.unlink()
        approved(inputs)
    model = GeneratedModel()
    assert run(inputs, model=model) == 2
    guard = ("lock lacks its operator approval" if approval == "plan_only"
             else "operator approval for plan")
    assert guard in capsys.readouterr().err
    assert model.requests == [] and not list(inputs.evidence.glob("run-*"))


@pytest.mark.parametrize(("changes", "error"), [
    ({"lock_hash": "f" * 64}, "lock hash changed"),
    ({"subject_sha": "f" * 40}, "subject SHA changed"),
    ({"subject_pins": {"relevance_gate": True, "participation": False}}, "subject pins changed"),
    ({"source_cut": CUT.model_dump() | {"watermark_ms": 43}}, "source cut changed"),
    ({"source_cut": CUT.model_dump() | {"alembic_head": "other"}}, "source cut changed"),
    ({"model_gateway": {"upstream": "generated", "models": {}}},
     "run plan is malformed or noncanonical"),
], ids=["lock", "sha", "pins", "watermark", "alembic", "gateway"])
def test_run_refuses_a_mismatching_plan(inputs_for, capsys, changes, error):
    inputs = inputs_for(declared_case("a"))
    assert prepare(inputs) == 0
    approved(inputs, **changes)
    assert run(inputs) == 2
    assert error in capsys.readouterr().err
    assert not list(inputs.evidence.glob("run-*"))


@pytest.mark.parametrize("action", ["run", "build"])
def test_run_and_build_refuse_a_changed_authority(inputs_for, capsys, monkeypatch, action):
    inputs = inputs_for(declared_case("a"))
    assert prepare(inputs) == 0
    approved(inputs)
    monkeypatch.setenv("NORA_EVAL_REVOCATION_AUTHORITY_URL",
                       AUTHORITY.replace("generated_authority", "other_authority"))
    if action == "run":
        rc = run(inputs)
    else:
        monkeypatch.setattr(templates_cli, "build", partial(templates_cli.build, root=inputs.root))
        rc = templates_cli.templates_main(
            ["build", "--plan", str(inputs.plan), "--source-url", SOURCE])
    assert rc == 2
    error = capsys.readouterr().err
    assert "revocation authority changed" in error
    assert AUTHORITY_SENTINEL not in error
    assert not list(inputs.evidence.glob("run-*"))


def test_templates_build_requests_each_distinct_moment(inputs_for, monkeypatch, capsys):
    first, latest, last = (declared_case(name) for name in ("a", "b", "c"))
    latest_ms = CUT_MS + 7_200_000
    latest["anchor"]["before_ms"] = latest_ms
    last["anchor"]["before_ms"] = CUT_MS + 3_600_000
    inputs = inputs_for(first, latest, last)
    assert prepare(inputs) == 0
    capsys.readouterr()
    requested = []

    async def register(_templates, _source, cut, **_kwargs):
        requested.append(cut)
        return "generated-template"

    async def rewind(_templates, _source, root, cuts):
        assert root == "generated-template"
        requested.append(tuple(cuts))
        return tuple(f"generated-cut-{index}" for index, _ in enumerate(cuts))

    monkeypatch.setattr(templates_cli.RegisteredTemplates, "get", register)
    monkeypatch.setattr(templates_cli.RegisteredTemplates, "rewind_moments", rewind)
    monkeypatch.setattr(templates_cli, "OfflineRun",
                        partial(runner_cli.OfflineRun, corpora=inputs.corpora))
    monkeypatch.setattr(templates_cli, "build",
                        partial(templates_cli.build, root=inputs.root, read_cut=source_cut))

    assert templates_cli.templates_main([
        "build", "--plan", str(inputs.plan), "--source-url", SOURCE,
        "--config", str(inputs.config), "--identity", str(inputs.identity),
        "--policy", str(inputs.policy), "--evidence-root", str(inputs.evidence),
        "--no-production-watch",
    ]) == 0
    moments = tuple(datetime.fromtimestamp(ms / 1000, UTC)
                    for ms in (latest_ms, CUT_MS + 3_600_000, CUT_MS))
    assert requested == [moments[0], moments]
    assert "build: 4 kept template(s)" in capsys.readouterr().out


@pytest.mark.parametrize(("options", "enabled", "container"), [
    ([], True, "nora"),
    (["--no-production-watch", "--production-container", "generated"], False, "generated"),
])
def test_template_build_watch_flags(monkeypatch, tmp_path, options, enabled, container):
    async def build(args):
        assert args.production_watch is enabled
        assert args.production_container == container
        assert args.parallel == 1
        assert args.pause_seconds == 600
        return ()

    monkeypatch.setattr(templates_cli, "build", build)
    assert templates_cli.templates_main([
        "build", "--plan", str(tmp_path / "plan.json"), "--source-url", SOURCE, *options,
    ]) == 0


async def test_production_watch_refuses_missing_docker_before_build(monkeypatch, tmp_path):
    async def missing(*_args, **_kwargs):
        raise FileNotFoundError

    async def build():
        pytest.fail("started a build without the Docker CLI")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", missing)
    with (evidence_run(tmp_path) as evidence,
          pytest.raises(template_watchdog.ProductionWatchError, match="cannot start the Docker")):
        await template_watchdog.watch_build("nora", evidence, build)


@pytest.mark.parametrize(("logger", "level", "trigger"), [
    ("nora.app.wake", "ERROR", "wake_error"),
    ("nora.app.wake_poller", "ERROR", "wake_error"),
    ("nora.app.wake_pass", "WARNING", None),
    ("nora.app.wakeful", "ERROR", None),
])
def test_wake_errors_stop_builds_under_either_logger_shape(logger, level, trigger):
    line = json.dumps({"logger": logger, "level": level, "message": "generated"}).encode()
    assert template_watchdog._trigger(line) == trigger


async def test_high_io_wait_delays_next_cut(monkeypatch, tmp_path):
    samples = iter(((0, 0), (100, 10), (200, 20), (300, 61), (400, 71)))
    reads = []

    def cpu_ticks():
        reads.append(next(samples))
        return reads[-1]

    monkeypatch.setattr(template_watchdog, "_cpu_ticks", cpu_ticks)
    monkeypatch.setattr(template_watchdog, "_SAMPLE_SECONDS", 0)
    with evidence_run(tmp_path) as evidence:
        pacing = template_watchdog.CutPacing(evidence=evidence, pause_seconds=0, watch_io=True)
        await pacing.before_build()
        assert reads == [(0, 0), (100, 10)]
        await pacing.before_build()
        assert reads[-3:] == [(200, 20), (300, 61), (400, 71)]
    paused, = [row for row in read_events(evidence.path) if row["kind"] == "watchdog.paused"]
    assert paused["seconds"] >= 0


def test_run_refuses_a_plan_without_an_authority(inputs_for, capsys):
    inputs = inputs_for(declared_case("a"))
    assert prepare(inputs) == 0
    legacy = json.loads(inputs.plan.read_bytes())
    del legacy["revocation_authority"]
    inputs.plan.write_bytes(canonical_bytes(legacy))
    approved(inputs)

    assert run(inputs) == 2
    assert "plan has no revocation authority; create a new plan" in capsys.readouterr().err
    assert not list(inputs.evidence.glob("run-*"))


def test_run_refuses_an_unreachable_cut(inputs_for, capsys):
    inputs = inputs_for(declared_case("a"))
    assert prepare(inputs) == 0
    approved(inputs)
    assert run(inputs, source="unavailable") == 2
    assert "source cut unavailable" in capsys.readouterr().err


def test_run_refuses_changed_restore_input(tmp_path, inputs_for, capsys):
    inputs = inputs_for(declared_case("a"))
    prefill, options = declare_restore(tmp_path)
    assert prepare(inputs, *options) == 0
    assert json.loads(inputs.plan.read_bytes())["restore_check"] == {
        "argv": options[1:],
        "inputs": {"--prefill": hashlib.sha256(prefill.read_bytes()).hexdigest()},
    }
    approved(inputs)
    prefill.write_text("changed bytes")
    assert run(inputs) == 2
    assert "restore check inputs changed" in capsys.readouterr().err


@pytest.mark.parametrize("missing", [True, False], ids=["receipt", "gate"])
def test_run_refuses_missing_calibration_evidence(inputs_for, capsys, missing):
    inputs = inputs_for(declared_case("a", judge=True), family_status="fail")
    assert prepare(inputs) == 0
    approved(inputs)
    if missing:
        inputs.calibration_receipt.unlink()
    assert run(inputs) == 2
    error = "receipt missing" if missing else "family failed or is missing: controls"
    assert error in capsys.readouterr().err
    assert not list(inputs.evidence.glob("run-*"))


def test_run_refuses_a_credential_too_short_to_redact(inputs_for, capsys, monkeypatch):
    inputs = inputs_for(declared_case("a", smoke=True))
    assert prepare(inputs) == 0
    approved(inputs)
    monkeypatch.setenv("OMNIROUTE_API_KEY", "a")
    model = GeneratedModel()
    assert run(inputs, model=model) == 2
    assert "too short to redact" in capsys.readouterr().err
    assert model.requests == [] and not list(inputs.evidence.glob("run-*/receipt.json"))


def test_check_only_preflight_reaches_restore_and_stops_on_validity_fail(tmp_path, inputs_for):
    inputs = inputs_for(declared_case("a", smoke=True), family_status="fail")
    prefill, options = declare_restore(tmp_path)
    assert prepare(inputs, *options) == 0
    approved(inputs)
    diagnostics = []
    model = GeneratedModel()

    def diagnostic(check, source, workdir):
        from nora.subject.sandbox import eval_host_lock

        with eval_host_lock():
            diagnostics.append((check.argv, source, workdir))
        return False

    assert run(inputs, model=model, diagnose=diagnostic) == 1
    [receipt_path] = inputs.evidence.glob("run-*/receipt.json")
    assert diagnostics == [(["--prefill", str(prefill)], SOURCE, receipt_path.parent)]
    receipt = json.loads(receipt_path.read_bytes())
    assert receipt["validity"] == {"restore_check": "fail"}
    assert receipt["stopped"] == {"reason": "restore_check_failed", "trial": "a@1/1"}
    assert receipt["trials"] == [] and model.requests == []


def test_cli_lock_preflight_reads_calibration_root_and_requires_approval(
    tmp_path, inputs_for, capsys, monkeypatch,
):
    inputs = inputs_for(declared_case("a", smoke=True, judge=True))
    assert inputs.calibration_receipt.parent != inputs.evidence
    original = judge_lock.load_lock(inputs.lock_path)
    inputs.lock_path.unlink()
    inputs.approvals.unlink()
    monkeypatch.setattr(judge_lock, "LOCK_PATH", inputs.lock_path)
    monkeypatch.setattr(judge_lock, "CALIBRATION_PATH", inputs.calibration)
    monkeypatch.setattr("sys.argv", ["evals", "lock", "--receipt", original.receipt_id,
                                   "--judge", original.judge_alias,
                                   "--subject", original.subject_model])
    assert eval_main() == 0
    lock = judge_lock.load_lock(inputs.lock_path)
    digest = judge_lock.lock_hash(lock)
    assert lock == original and digest in capsys.readouterr().out
    _, options = declare_restore(tmp_path)
    assert prepare(inputs, *options) == 0
    approved(inputs)
    diagnostics = []

    def diagnose(*args):
        diagnostics.append(args)
        return False

    assert run(inputs, diagnose=diagnose) == 2
    assert "lock lacks its operator approval" in capsys.readouterr().err
    assert not diagnostics
    append_approval("lock", digest, path=inputs.approvals)
    assert run(inputs, diagnose=diagnose) == 1
    assert len(diagnostics) == 1
    [path] = inputs.evidence.glob("run-*/receipt.json")
    assert json.loads(path.read_bytes())["stopped"]["reason"] == "restore_check_failed"


def test_restore_diagnostic_redacts_output_before_retaining_log(tmp_path, inputs_for, monkeypatch):
    inputs = inputs_for(declared_case("a", smoke=True))
    _, options = declare_restore(tmp_path)
    assert prepare(inputs, *options) == 0
    approved(inputs)
    sentinel = "generated-restore-key-sentinel"
    monkeypatch.setenv("OMNIROUTE_API_KEY", sentinel)
    real_run = subprocess.run

    def run_diagnostic(command, **kwargs):
        if command[1:3] != ["-m", "scripts.snapshot_block_equivalence"]:
            return real_run(command, **kwargs)
        output = f"restore unavailable for {sentinel}\n".encode()
        stdout = kwargs["stdout"]
        if stdout != subprocess.PIPE:
            stdout.write(output)
        return subprocess.CompletedProcess(command, 1, stdout=output)

    monkeypatch.setattr(subprocess, "run", run_diagnostic)
    assert run(inputs) == 1
    [log] = inputs.evidence.glob("run-*/restore.log")
    assert log.read_text() == "restore unavailable for ***REDACTED***\n"


def test_retained_eval_diagnostic_redacts_json_escaped_credentials(tmp_path):
    value = 'generated-"é"-sentinel'
    with evidence_run(tmp_path) as evidence:
        evidence.protect_credentials([value])
        evidence.retain("diagnostic.json", json.dumps({"error": f"rejected {value}"}).encode())
    assert json.loads((evidence.path / "diagnostic.json").read_bytes()) == {
        "error": "rejected ***REDACTED***",
    }


def test_plan_loads_a_pseudonym_structurally_that_the_runner_refuses(inputs_for, capsys):
    inputs = inputs_for(declared_case("a", sender="generated-unknown"))
    assert prepare(inputs) == 0
    approved(inputs)
    assert run(inputs) == 2
    assert "unknown case sender pseudonym" in capsys.readouterr().err


def test_silence_binds_only_if_every_planned_trial_passes(inputs_for):
    inputs = inputs_for(declared_case("spoken"), declared_case("quiet"), k=3)
    assert prepare(inputs) == 0
    plan = Plan.read(inputs.plan.read_bytes())
    anchored = case((say("input"),), (check("input", "outcome", **{"is": "delivered"}),),
                    name="spoken")
    quiet = replace(
        case((say("input"),), (check("input", "outcome", **{"is": "silent:no_trigger"}),),
             name="quiet"),
        counterfactual=Counterfactual("stimulus", "generated variation"))
    projection = Projection((), None, (), (), (), (), None, EvidenceItem("sp:final", ""), ())
    mixed = (Trial(PASS, (projection,), usage={"requests": 2}),
             Trial(ERROR, error="generated"), Trial(UNKNOWN, (projection,), usage={"requests": 3}))
    records = [RecordedTrial(trial_name(item, n), "generated", item, result)
               for item in (anchored, quiet) for n, result in enumerate(mixed, 1)]
    directory = ReceiptDirectory(inputs.evidence)
    receipt = directory.write(plan, records, restore_check="not_run", stopped=None)
    assert receipt == json.loads((directory.path / "receipt.json").read_bytes())
    assert set(receipt) == {"schema_version", "plan_digest", "subject_sha", "lock_hash",
                            "source_cut", "validity", "stopped", "trials", "cases", "corpora",
                            "usage", "receipt_id", "revocation_authority"}
    assert receipt["revocation_authority"] == AUTHORITY_ID
    assert receipt["cases"] == [
        {"id": "quiet@1", "corpus": "generated", "group": "counterfactual",
         "pass_at_k": True, "pass_hat_k": False},
        {"id": "spoken@1", "corpus": "generated", "group": "anchored",
         "pass_at_k": True, "pass_hat_k": False},
    ]
    assert receipt["corpora"] == [{"corpus": "generated", "k": 3, "bind": "pass@k", "bound": False}]
    assert receipt["usage"] == dict.fromkeys(USAGE)
    assert [tuple(row[key] for key in AXES) for row in receipt["trials"]][:3] == [
        (PASS, PASS, PASS), (ERROR, UNKNOWN, ERROR), (PASS, PASS, UNKNOWN)]
    assert receipt["trials"][0]["usage"] == dict.fromkeys(USAGE) | {"requests": 2}
    assert receipt["trials"][0]["id"] == "spoken@1/1"
    assert set(receipt["trials"][0]) == {"id", "corpus", "usage", "subject_served_models", *AXES}
    assert receipt["receipt_id"] == receipt_content_id(receipt)
    plan_path = directory.path / "plan.json"
    assert plan_path.read_bytes() == inputs.plan.read_bytes()
    assert receipt["plan_digest"] == hashlib.sha256(plan_path.read_bytes()).hexdigest()
    assert stat.S_IMODE(directory.path.stat().st_mode) == 0o700
    assert stat.S_IMODE(plan_path.stat().st_mode) == 0o600
    assert stat.S_IMODE((directory.path / "receipt.json").stat().st_mode) == 0o600
    all_passing = [row if row.case is anchored else row._replace(result=mixed[0])
                   for row in records]
    passing = ReceiptDirectory(inputs.evidence).write(
        plan, all_passing, restore_check="not_run", stopped=None)
    assert passing["cases"][0]["pass_hat_k"]
    assert passing["corpora"][0]["bound"]


def test_receipt_path_inside_checkout_is_refused(inputs_for):
    inputs = inputs_for()
    with pytest.raises(ValueError, match="inside a checkout"):
        ReceiptDirectory(inputs.root / "receipts")
    assert not (inputs.root / "receipts").exists()


@pytest.mark.parametrize(("models", "reason"), [
    (("generated-subject-served", "generated-background"), None),
    (("generated-subject-served", "generated-judge-served"), "subject_served_model_matches_judge"),
    ((None,), "subject_served_model_missing"),
    ((), None),
], ids=["distinct", "matching", "missing", "no-subject-dispatch"])
async def test_smoke_receipt_checks_subject_served_identity(tmp_path, inputs_for, models, reason):
    inputs = inputs_for(declared_case("a", smoke=True), declared_case("b"))
    assert await asyncio.to_thread(prepare, inputs) == 0
    plan = Plan.read(inputs.plan.read_bytes())
    projection = Projection((), None, (), (), (), (), None, EvidenceItem("sp:final", ""), ())
    subject_case = case((say("input"),), (), name="a")
    later_case = replace(subject_case, id="b")

    def response(model, status=200, *, judge=False):
        extensions = {"nora.model.role": "judge"} if judge else {}
        request = httpx.Request("POST", "http://localhost", extensions=extensions)
        headers = {"x-omniroute-model": model} if model is not None else {}
        reply = httpx.Response(status, headers=headers)
        attempt = WireAttempt(request, b"{}")
        attempt.received(reply, record_served_headers(reply))
        attempt.finish(b"{}")

    class CapturedRunner(Runner):
        async def _restore(self, scenario):
            if scenario.id == "a":
                response("generated-judge-served", judge=True)
                if models:
                    response("generated-judge-served", status=429)
                for model in models:
                    response(model)
            return Trial(PASS, (projection,))

    runner = CapturedRunner(
        source_url=SOURCE, subject=SubjectSpec("", tmp_path), model=GeneratedModel(),
        template_cut=datetime.fromtimestamp(CUT_MS / 1000, UTC),
        judge_model="generated-judge", served_judge_model="generated-judge-served",
        budget=RunBudget(max_requests=20, max_output_tokens=1000),
    )
    with evidence_run(tmp_path):
        records, stopped = await runner_cli._execute(
            runner, [("generated", subject_case, 1)], [("generated", later_case, 1)])
    directory = ReceiptDirectory(inputs.evidence)
    directory.write(plan, records, restore_check="not_run", stopped=stopped)
    receipt = json.loads((directory.path / "receipt.json").read_bytes())
    trial = receipt["trials"][0]
    status = ERROR if reason else PASS
    assert (trial["execution"], trial["validity"], trial["behavior"]) == (PASS, status, status)
    assert trial.get("validity_reason") == reason
    assert trial["subject_served_models"] == sorted(model for model in models if model)
    assert trial["usage"]["requests"] == len(models) + 1 + bool(models)
    if reason:
        assert receipt["stopped"] == {"reason": "smoke_error", "trial": "a@1/1"}
        assert len(receipt["trials"]) == 1
    else:
        assert receipt["stopped"] is None
        assert len(receipt["trials"]) == 2


def test_plan_excludes_the_cases_another_selector_names(inputs_for, capsys):
    inputs = inputs_for(declared_case("z"), declared_case("a"), declared_case("m"))
    options = ("--config", str(inputs.config))
    assert prepare(inputs, *options, "--exclude", "z", "--exclude", "m") == 0
    assert json.loads(inputs.plan.read_bytes())["corpora"][0]["cases"] == ["a@1"]
    capsys.readouterr()
    assert prepare(inputs, *options, "--exclude", "generated-unknown") == 2
    assert prepare(inputs, *options, "--exclude", "generated") == 2
    assert "exclusions remove every selected case" in capsys.readouterr().err


def test_keep_templates_is_an_explicit_run_option():
    seen = []

    class Recording:
        async def run(self, args):
            seen.append(args.keep_templates)
            return 0

    assert runner_cli.run_main(["--plan", "p.json"], offline=Recording()) == 0
    assert runner_cli.run_main(["--plan", "p.json", "--keep-templates"], offline=Recording()) == 0
    assert seen == [False, True]


def test_live_run_refuses_explicit_template_reuse(inputs_for, capsys):
    inputs = inputs_for(declared_case("a"))
    configure_live_models(inputs.config)
    assert prepare(inputs, "--live", "--max-requests", "20", "--config", str(inputs.config)) == 0
    approved(inputs)
    assert run(inputs, options=("--reuse-template", "generated-kept")) == 2
    assert "--reuse-template requires an offline plan" in capsys.readouterr().err
    assert not list(inputs.evidence.glob("run-*"))


def test_offline_receipt_names_the_reused_template_build(inputs_for, monkeypatch):
    inputs = inputs_for(declared_case("a"))
    assert prepare(inputs) == 0
    approved(inputs)

    async def run_trials(_offline, _prepared, _source, _directory, _stack, templates, _scope):
        assert templates.reuse_template == "generated-kept"
        templates.reused_template_commit = "a" * 40
        return [], None

    monkeypatch.setattr(runner_cli.OfflineRun, "_run_trials", run_trials)
    run(inputs, options=("--reuse-template", "generated-kept"))
    receipt_path, = inputs.evidence.glob("run-*/receipt.json")
    assert json.loads(receipt_path.read_bytes())["template_reuse"] == {
        "name": "generated-kept", "commit": "a" * 40, "reused": True,
    }



@pytest.mark.parametrize("host", ["127.0.0.1", "127.9.0.1", "[::1]", "localhost"])
def test_offline_reuse_accepts_loopback_embedder(host, inputs_for, monkeypatch):
    inputs = inputs_for(declared_case("a"))
    config = tomllib.loads(inputs.config.read_text())
    config["memory"]["index"].update(embed=True, embedder_url=f"http://{host}:8092")
    inputs.config.write_text(tomli_w.dumps(config))
    assert prepare(inputs, "--config", str(inputs.config)) == 0
    approved(inputs)

    async def run_trials(_offline, prepared, _source, _directory, _stack, templates, _scope):
        assert prepared.plan.embedder is not None
        Runner(
            source_url=SOURCE, subject=prepared.subject, model=GeneratedModel(),
            template_cut=datetime.fromtimestamp(CUT_MS / 1000, UTC), judge_model="generated",
            budget=RunBudget(max_requests=1, max_output_tokens=1), embedder=prepared.plan.embedder,
            registered_templates=templates,
        )
        templates.reused_template_commit = "a" * 40
        return [], None

    monkeypatch.setattr(runner_cli.OfflineRun, "_run_trials", run_trials)
    run(inputs, options=("--reuse-template", "generated-kept"))
    receipt_path, = inputs.evidence.glob("run-*/receipt.json")
    receipt = json.loads(receipt_path.read_bytes())
    assert receipt["template_reuse"]["embedder_host"] == host.strip("[]")


@pytest.mark.parametrize("host", ["192.0.2.1", "localhost.generated.invalid"])
def test_offline_reuse_rejects_remote_embedder(host, inputs_for):
    inputs = inputs_for(declared_case("a"))
    assert prepare(inputs) == 0
    embedder = EmbedderDependency("generated", f"http://{host}:8092")
    plan = Plan.read(inputs.plan.read_bytes()).model_copy(update={"embedder": embedder})
    with pytest.raises(ValueError, match="stubbed or loopback embedder"):
        runner_cli.require_offline_reuse(plan, "generated-kept")
    with pytest.raises(ValueError, match="stubbed or loopback embedder"):
        Runner(
            source_url=SOURCE, subject=SubjectSpec("", inputs.root), model=GeneratedModel(),
            template_cut=datetime.fromtimestamp(CUT_MS / 1000, UTC), judge_model="generated",
            budget=RunBudget(max_requests=1, max_output_tokens=1), embedder=embedder,
            registered_templates=sandbox_registration.RegisteredTemplates(
                AsyncExitStack(), reuse_template="generated-kept",
            ),
        )


def test_template_survey_requires_a_reusable_root(inputs_for, monkeypatch, capsys):
    inputs = inputs_for(declared_case("a"))
    assert prepare(inputs) == 0
    monkeypatch.setattr(templates_cli, "build", partial(templates_cli.build, root=inputs.root))
    assert templates_cli.templates_main([
        "build", "--survey", "--plan", str(inputs.plan), "--source-url", SOURCE,
    ]) == 2
    assert "--survey requires --reuse-template" in capsys.readouterr().err
