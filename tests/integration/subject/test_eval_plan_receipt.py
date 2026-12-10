"""Run an approved plan through the restored subject and local model endpoint."""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import signal
import sys
import tomllib
from argparse import Namespace
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID

import pytest
import sqlalchemy as sa
import tomli_w
from aiohttp import web

from evals import judge_lock, runner_cli
from evals.approvals import append_approval
from evals.cli import subject_config_main
from evals.outcome import ERROR, FAIL, PASS, UNKNOWN
from evals.plan import plan_main, read_source_cut
from evals.runner import Runner
from evals.runner_cli import OfflineRun, run_main
from nora.app import composition_stores
from nora.domain.run_budget import RunBudget
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import create_readonly_sql_engine, create_sql_engine
from nora.infra.sql.item_registration import item_graph_id
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.subject.eval_evidence import EvidenceError, read_events
from nora.subject.model_gateway import ModelGateway
from nora.subject.obtain import SubjectSpec
from nora.subject.sandbox_registration import RegisteredTemplates
from tests.infra.test_item_registration import _AT, _PERSON, _UNIT, _registration, _Writer
from tests.integration.subject.eval_runner_support import (
    CUT_MS,
    IDENTITY,
    POLICY,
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
from tests.integration.subject.test_eval_journey_runner import _REPLAY_TEXT, _source_message

pytestmark = pytest.mark.fresh_database


@pytest.fixture(autouse=True)
def _revocation_authority(clean_pg_url, monkeypatch):
    monkeypatch.setenv("NORA_EVAL_REVOCATION_AUTHORITY_URL", clean_pg_url)


async def _approve_plan(
    inputs, source, *, max_requests=20, live=False, expected_upstream=None, prefill=None,
):
    plan_argv = [
        "generated", "--out", str(inputs.plan), "--source-url", source,
        "--config", str(inputs.config),
        "--max-requests", str(max_requests), "--max-output-tokens", "400000",
    ]
    if live:
        plan_argv.append("--live")
    if prefill is not None:
        plan_argv.extend(["--restore-check", "--prefill", str(prefill)])
    assert await asyncio.to_thread(plan_main, plan_argv, root=inputs.root, corpora=inputs.corpora,
                                   lock_path=inputs.lock_path) == 0
    if expected_upstream is not None:
        gateway = json.loads(inputs.plan.read_bytes())["model_gateway"]
        assert gateway["upstream"] == expected_upstream
    append_approval("plan", hashlib.sha256(inputs.plan.read_bytes()).hexdigest(),
                    path=inputs.approvals)


def _run_args(inputs, source):
    return ["--plan", str(inputs.plan), "--source-url", source, "--config", str(inputs.config),
            "--identity", str(inputs.identity), "--policy", str(inputs.policy),
            "--evidence-root", str(inputs.evidence)]


async def _run(
    inputs, source, template, *, max_requests=20, live=False, expected_upstream=None,
    prefill=None, diagnose=None,
):
    await _approve_plan(inputs, source, max_requests=max_requests, live=live,
                        expected_upstream=expected_upstream, prefill=prefill)
    model = GeneratedModel()
    runner = OfflineRun(
        model=model, root=inputs.root, corpora=inputs.corpora, rubrics=inputs.rubrics,
        lock_path=inputs.lock_path, calibration_path=inputs.calibration,
        approvals_path=inputs.approvals, template=template, diagnose=diagnose)
    rc = await asyncio.to_thread(run_main, _run_args(inputs, source), offline=runner)
    [receipt_path] = inputs.evidence.glob("run-*/receipt.json")
    [evidence] = receipt_path.parent.glob("*/events.jsonl")
    events = read_events(evidence.parent)
    started = [row["name"] for row in events if row["kind"] == "case_started"]
    stimuli = [row["input"].get("text") for row in events if row["kind"] == "stimulus.started"]
    return rc, json.loads(receipt_path.read_bytes()), model.requests, started, stimuli


_PAUSE_IN_TRIAL = """
import asyncio
import sys
from functools import partial
from pathlib import Path

from evals import runner_cli
from evals.__main__ import main
from nora.subject import sandbox

lock, template, *paths = sys.argv[1:9]
root, corpora, rubrics, lock_path, calibration, approvals = map(Path, paths)
sandbox.EVAL_HOST_LOCK = Path(lock)
offline = runner_cli.OfflineRun(
    root=root, corpora=corpora, rubrics=rubrics, lock_path=lock_path,
    calibration_path=calibration, approvals_path=approvals, template=template,
)
runner_cli.run_main = partial(runner_cli.run_main, offline=offline)
execute = runner_cli._execute

async def pause(runner, smoke, rest):
    async def hold(*args):
        print("restore-ready", flush=True)
        await asyncio.Event().wait()

    runner._compose = hold
    return await execute(runner, smoke, rest)

runner_cli._execute = pause
sys.argv[1:] = ["run", *sys.argv[9:]]
raise SystemExit(main())
"""


async def _eval_databases(source):
    engine = create_readonly_sql_engine(source)
    try:
        async with engine.connect() as conn:
            return set(await conn.scalars(sa.text(
                "SELECT datname FROM pg_database WHERE starts_with(datname, 'nora_e6_')"
            )))
    finally:
        await engine.dispose()


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGKILL], ids=["term", "kill"])
async def test_interrupted_restore_releases_its_databases(
    clean_pg_url, pg_template, inputs_for, tmp_path, signum,
):
    inputs = inputs_for(declared_case("interrupted"))
    await _approve_plan(inputs, clean_pg_url)
    before = await _eval_databases(clean_pg_url)
    child = await asyncio.create_subprocess_exec(
        sys.executable, "-c", _PAUSE_IN_TRIAL, str(tmp_path / "nora-eval-run.lock"), pg_template,
        *(str(path) for path in (inputs.root, inputs.corpora, inputs.rubrics, inputs.lock_path,
                                 inputs.calibration, inputs.approvals)),
        *_run_args(inputs, clean_pg_url),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        assert child.stdout is not None
        ready = await asyncio.wait_for(child.stdout.readline(), timeout=30)
        assert ready == b"restore-ready\n"
        owned = await _eval_databases(clean_pg_url) - before
        assert Counter(name.split("_")[2] for name in owned) == {"template": 2, "trial": 1}
        child.send_signal(signum)
        await asyncio.wait_for(child.communicate(), timeout=30)
    finally:
        if child.returncode is None:
            child.kill()
            await child.wait()

    if signum == signal.SIGTERM:
        assert child.returncode == 143
        assert await _eval_databases(clean_pg_url) == before
        return

    assert child.returncode == -signal.SIGKILL
    assert owned <= await _eval_databases(clean_pg_url)
    inputs.evidence = tmp_path / "next-run"
    inputs.evidence.mkdir(mode=0o700)
    prefill = tmp_path / "prefill.txt"
    prefill.write_text("generated restore check", encoding="utf-8")

    def diagnose(_check, _source, directory):
        sweep = json.loads((directory / "registration-sweep.json").read_bytes())
        assert set(sweep["dropped"]) == owned
        return True

    rc, receipt, *_ = await _run(
        inputs, clean_pg_url, pg_template, prefill=prefill, diagnose=diagnose)
    assert rc == 0
    assert receipt["validity"] == {"restore_check": "pass"}
    assert await _eval_databases(clean_pg_url) == before


@pytest.fixture(autouse=True)
def _credentials(monkeypatch):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")


@pytest.fixture
async def model_upstream(request):
    model = GeneratedModel(judge_model=ROUTED_JUDGE)
    authenticated = []
    app = web.Application()

    async def respond(http_request):
        authorization = http_request.headers.get("Authorization")
        authenticated.append(authorization)
        if getattr(request, "param", None) == "reject_judge":
            body = await http_request.json()
            if body["model"] == ROUTED_JUDGE:
                return web.json_response(
                    {"error": {"message": f"rejected {authorization}", "code": "invalid_api_key"}},
                    status=401,
                )
        return await model(http_request)

    app.router.add_post("/v1/chat/completions", respond)
    listener = web.AppRunner(app, access_log=None)
    await listener.setup()
    try:
        await web.TCPSite(listener, "127.0.0.1", 0).start()
        port = listener.addresses[0][1]
        yield f"http://127.0.0.1:{port}/v1", model, authenticated
    finally:
        await listener.cleanup()


async def test_live_plan_admits_subject_and_judge_once_without_serializing_credentials(
    inputs_for, clean_pg_url, pg_template, model_upstream, monkeypatch,
):
    url, upstream, authenticated = model_upstream
    inputs = inputs_for(declared_case("live", judge=True))
    deployment_url = url.replace("127.0.0.1", "host.docker.internal")
    obtain_module = importlib.import_module("nora.subject.obtain")
    monkeypatch.setattr(obtain_module, "_resolves", lambda _: False)
    configure_live_models(inputs.config, deployment_url)
    with inputs.config.open("a") as config:
        config.write(f'provider = "judge"\n[providers.judge]\nbase_url = "{deployment_url}"\n'
                     'api_key_env = "GENERATED_EVAL_JUDGE_KEY"\n'
                     '[providers.unused]\nbase_url = "http://127.0.0.1:1/v1"\n'
                     'api_key_env = "GENERATED_UNUSED_KEY"\n')
    subject_key = "generated-subject-key-sentinel"
    judge_key = "generated-judge-key-sentinel"
    monkeypatch.setenv("OMNIROUTE_API_KEY", subject_key)
    monkeypatch.setenv("GENERATED_EVAL_JUDGE_KEY", judge_key)
    budgets = []

    def observe_budget(**kwargs):
        budget = RunBudget(**kwargs)
        budgets.append(budget)
        return budget

    monkeypatch.setattr(runner_cli, "RunBudget", observe_budget)
    rc, receipt, local_requests, _, _ = await _run(
        inputs, clean_pg_url, pg_template, live=True, expected_upstream=url)
    assert local_requests == []
    models = [row["model"] for row in upstream.requests]
    # The reply, then the pass's own debrief unless its store or graph read
    # failed closed under load (no model call), then the judge once.
    assert models in (["generated-subject", ROUTED_JUDGE],
                      ["generated-subject", "generated-subject", ROUTED_JUDGE])
    assert authenticated == [f"Bearer {subject_key}"] * (len(models) - 1) + [
        f"Bearer {judge_key}"]
    assert rc == 0 and [row["behavior"] for row in receipt["trials"]] == [PASS]
    assert budgets[0].requests == receipt["usage"]["requests"] == len(models)
    [events_path] = inputs.evidence.glob("run-*/*/events.jsonl")
    [budget_record] = [row for row in read_events(events_path.parent)
                       if row["kind"] == "run_budget_final"]
    assert budget_record["requests_used"] == len(models)
    assert budget_record["indeterminate_attempts"] == 0
    assert budget_record["indeterminate_output_tokens"] == 0
    [receipt_path] = inputs.evidence.glob("run-*/receipt.json")
    retained = receipt_path.with_name("plan.json")
    assert retained.read_bytes() == inputs.plan.read_bytes()
    for artifact in (inputs.plan, retained, receipt_path):
        data = artifact.read_bytes()
        for field in (subject_key, judge_key, '"authorization"', '"api_key"'):
            assert field.encode() not in data.lower()


@pytest.mark.parametrize("model_upstream", ["reject_judge"], indirect=True)
async def test_live_auth_error_redacts_credential_from_all_evidence_and_output(
    inputs_for, clean_pg_url, pg_template, model_upstream, monkeypatch, capfd,
):
    url, _, authenticated = model_upstream
    inputs = inputs_for(declared_case("auth-error", judge=True))
    configure_live_models(inputs.config, url)
    with inputs.config.open("a") as config:
        config.write(f'provider = "judge"\n[providers.judge]\nbase_url = "{url}"\n'
                     'api_key_env = "GENERATED_EVAL_JUDGE_KEY"\n')
    sentinel = "generated-echo-key-sentinel"
    monkeypatch.setenv("GENERATED_EVAL_JUDGE_KEY", sentinel)
    rc, receipt, _, _, _ = await _run(inputs, clean_pg_url, pg_template, live=True)
    assert authenticated[-1] == f"Bearer {sentinel}"
    # A rejected judge credential is an unavailable judge: the case stops UNKNOWN.
    assert rc == 1 and receipt["trials"][0]["behavior"] == UNKNOWN
    [events_path] = inputs.evidence.glob("run-*/*/events.jsonl")
    events = read_events(events_path.parent)
    [response] = [row["response"] for row in events
                  if row["kind"] == "transport_response" and row["status"] == 401]
    assert response["error"]["code"] == "invalid_api_key"
    leaked_files = [path.name for path in inputs.evidence.rglob("*")
                    if path.is_file() and sentinel.encode() in path.read_bytes()]
    assert leaked_files == [], "configured credential was retained in evidence"
    out, err = capfd.readouterr()
    assert sentinel not in out and sentinel not in err
    assert response["error"]["message"] == "rejected Bearer ***REDACTED***"
    [body] = [row["body"] for row in events
              if row["kind"] == "transport_finished" and row["status"] == 401]
    assert json.loads(body) == response


async def test_live_trial_is_error_when_subject_names_an_undeclared_model(
    tmp_path, inputs_for, clean_pg_url, pg_template, model_upstream,
):
    url, upstream, _ = model_upstream
    inputs = inputs_for(declared_case("denied"))
    configure_live_models(inputs.config, url)
    budget = RunBudget(max_requests=20, max_output_tokens=400_000)
    runner = Runner(
        template_cut=datetime.fromtimestamp(CUT_MS / 1000, UTC),
        revocation_authority_url=clean_pg_url, source_url=clean_pg_url, subject=SubjectSpec(
            database_url="", workdir=tmp_path / "unused", config=inputs.config,
            policy=POLICY, identity=IDENTITY, overrides={"llm.model": "generated-undeclared"}),
        model=GeneratedModel(), judge_model=ROUTED_JUDGE, rubrics=inputs.rubrics,
        budget=budget, template=pg_template,
        model_gateway=ModelGateway(url, frozenset({ROUTED_JUDGE})),
    )
    stimulus = say("ask")
    trial_case = case((stimulus,), (check(stimulus.id, "outcome", **{"is": "delivered"}),))
    with pytest.raises(EvidenceError, match=r"^model_error$"), evidence_run(tmp_path):
        trial = await runner.run(trial_case)
        assert trial.verdict == ERROR
        assert "model_identity_undeclared" in (trial.error or "")
        assert not upstream.requests and budget.requests == 0


async def test_trials_share_the_latest_template_but_start_at_their_own_cut(
    inputs_for, clean_pg_url, pg_template, monkeypatch,
):
    later_ms = CUT_MS + 3_600_000
    earlier = declared_case("earlier", smoke=True)
    later = declared_case("later")
    later["anchor"]["before_ms"] = later_ms
    inputs = inputs_for(earlier, later)
    templates_used = []
    get = RegisteredTemplates.get

    async def record_template(templates, source_url, cut, **kwargs):
        name = await get(templates, source_url, cut, **kwargs)
        templates_used.append((cut, name))
        return name

    monkeypatch.setattr(RegisteredTemplates, "get", record_template)
    rc, receipt, _, _, _ = await _run(inputs, clean_pg_url, pg_template)
    assert rc == 0
    assert [trial["behavior"] for trial in receipt["trials"]] == [PASS, PASS]
    (root_cut, _), = templates_used
    assert root_cut == datetime.fromtimestamp(later_ms / 1000, UTC)

    [events] = inputs.evidence.glob("run-*/*/events.jsonl")
    rows = read_events(events.parent)
    rewinds = [row for row in rows if row["kind"] == "moment.rewound"]
    total, = [row for row in rows if row["kind"] == "moments.finished"]
    assert len(rewinds) == total["count"] == 2
    assert "root_indexes" in rewinds[0]["steps_seconds"]
    assert "root_indexes" not in rewinds[1]["steps_seconds"]
    assert all(sum(row["mobility_deleted"].values()) == 0 for row in rewinds)
    assert all(row["vacuum_seconds"] > 0 for row in rewinds)
    assert all({"clone", "stage", "sources", "history", "gate"} <= row["steps_seconds"].keys()
               for row in rewinds)
    assert total["trim_seconds"] == sum(row["trim_seconds"] for row in rewinds)
    assert total["order"] < min(row["order"] for row in rows if row["kind"] == "case_started")
    gates = [row for row in rows if row["kind"] == "trial.cut" and row["case_id"] is not None]
    assert len(gates) == 2
    assert all(row["status"] == "PASS" and "seconds" not in row for row in gates)
    startup = [row for row in rows if row["kind"] == "trial.startup"]
    assert len(startup) == 2
    assert all(row[key] > 0 for row in startup
               for key in ("clone_seconds", "gate_seconds", "compose_seconds"))
    early_ms, late_ms = (row["at_ms"] for row in rows if row["kind"] == "stimulus.started")
    assert CUT_MS <= early_ms < CUT_MS + 60_000
    assert later_ms <= late_ms < later_ms + 60_000


@pytest.mark.parametrize("smoke_fails", [False, True], ids=["passes", "fails"])
async def test_smoke_runs_first_and_valid_behavioral_failure_continues(
    inputs_for, clean_pg_url, pg_template, smoke_fails,
):
    cases = [
        declared_case("a-rest", judge=True),
        declared_case("z-smoke", smoke=True, outcome="silent:no_trigger" if smoke_fails
                      else "delivered"),
    ]
    rc, receipt, requests, started, stimuli = await _run(
        inputs_for(*cases), clean_pg_url, pg_template)
    assert receipt["validity"] == {"restore_check": "not_run"}
    assert requests and requests[0]["model"] == "generated-subject"
    rows = [(row["id"], row["behavior"]) for row in receipt["trials"]]
    assert rc == int(smoke_fails)
    assert rows == [("z-smoke@1/1", FAIL if smoke_fails else PASS), ("a-rest@1/1", PASS)]
    assert started == stimuli == ["z-smoke", "a-rest"]
    assert receipt["stopped"] is None
    assert receipt["usage"]["requests"] == len(requests)
    assert receipt["usage"]["input_tokens"] == 20 * len(requests)
    assert receipt["usage"]["output_tokens"] == 10 * len(requests)
    assert receipt["usage"]["db_read_ms"] is None


async def test_offline_entry_point_records_a_seeded_case(inputs_for, clean_pg_url, pg_template):
    row = declared_case("generated-seed")
    document_id = str(UUID(int=13))
    row.update(counterfactual={"varies": "initial document", "why": "generated proof"},
               seed={"documents": [{"id": document_id, "title": "Generated plan",
                                    "body": "Generated plan body."}]})
    inputs = inputs_for(row)
    config = inputs.config.read_text(encoding="utf-8")
    inputs.config.write_text(config.replace("[documents]\nenabled = false",
                                            "[documents]\nenabled = true"), encoding="utf-8")
    rc, receipt, _, started, stimuli = await _run(inputs, clean_pg_url, pg_template)
    assert rc == 0 and started == stimuli == ["generated-seed"]
    assert [row["behavior"] for row in receipt["trials"]] == [PASS]
    [path] = inputs.evidence.glob("run-*/*/events.jsonl")
    events = read_events(path.parent)
    [seed] = [event for event in events if event["kind"] == "seeded"]
    [stimulus] = [event for event in events if event["kind"] == "stimulus.started"]
    assert (seed["store"], seed["row_id"]) == ("documents", document_id)
    assert seed["order"] < stimulus["order"]


async def test_offline_plan_and_run_compose_the_generated_subject_pair(
    inputs_for, clean_pg_url, pg_template, tmp_path, monkeypatch,
):
    person = "generated_member"
    inputs = inputs_for(declared_case("cutover", sender=person))
    deployed = tmp_path / "deployment"
    deployed.mkdir()
    config, identity, policy = (deployed / name for name in ("settings", "roster", "rules"))
    tree = tomllib.loads(inputs.config.read_text())
    tree.update(identity_file="roster", policy_file="rules")
    tree["notes"] = {"enabled": True}
    config.write_text(tomli_w.dumps(tree))
    identity.write_text(
        inputs.identity.read_text().replace("miles_novak", person)
        + '\n[workspaces.generated]\nname = "retired"\n')
    policy.write_text(inputs.policy.read_text().replace("miles_novak", person))
    unchanged_policy = policy.read_bytes()
    out = tmp_path / "subject"
    monkeypatch.setattr(judge_lock, "LOCK_PATH", inputs.lock_path)
    assert subject_config_main([
        "--deployment-config", str(config), "--deployment-identity", str(identity),
        "--out", str(out),
    ]) == 0
    inputs.config = out / "config.toml"
    inputs.identity = out / "identity.toml"
    inputs.policy = policy

    opened = []
    reload_files = composition_stores.ReloadFiles

    def observe_files(*, identity_path, policy_path, **kwargs):
        files = reload_files(identity_path=identity_path, policy_path=policy_path, **kwargs)
        opened.append((identity_path, policy_path, identity_path.read_bytes(),
                       policy_path.read_bytes(), set(files.persons.by_person)))
        return files

    monkeypatch.setattr(composition_stores, "ReloadFiles", observe_files)
    rc, receipt, _, started, _ = await _run(inputs, clean_pg_url, pg_template)
    assert rc == 0 and started == ["cutover"]
    assert [row["behavior"] for row in receipt["trials"]] == [PASS]
    assert opened
    for roster, rules, identity_bytes, policy_bytes, people in opened:
        assert roster.parent == rules.parent and roster.parent not in (deployed, out)
        assert (roster.name, rules.name) == ("identity.toml", "policy.toml")
        assert identity_bytes == inputs.identity.read_bytes() and person in people
        assert policy_bytes == unchanged_policy
    assert policy.read_bytes() == unchanged_policy


async def test_offline_entry_point_records_only_replay_identity_and_digest(
    inputs_for, clean_pg_url, pg_template,
):
    source = await _source_message(clean_pg_url)
    row = declared_case("generated-replay")
    row["stimuli"] = [{"id": "ask", "message": {"replay": source}}]
    inputs = inputs_for(row)
    rc, receipt, requests, started, _ = await _run(inputs, clean_pg_url, pg_template)
    assert rc == 0 and started == ["generated-replay"]
    assert receipt["trials"][0]["behavior"] == PASS
    replay, = receipt["trials"][0]["replays"]
    assert set(replay) == {"replay", "sha256"} and replay["replay"] == source
    assert len(bytes.fromhex(replay["sha256"])) == hashlib.sha256().digest_size
    assert _REPLAY_TEXT in json.dumps(requests)
    assert _REPLAY_TEXT not in json.dumps(receipt)


async def test_exhaustion_makes_every_remaining_trial_error(inputs_for, clean_pg_url, pg_template):
    cases = [declared_case("a"), declared_case("b"), declared_case("c")]
    rc, receipt, requests, started, stimuli = await _run(
        inputs_for(*cases), clean_pg_url, pg_template, max_requests=1)
    assert rc == 1 and len(requests) == 1
    assert started == ["a", "b", "c"] and stimuli == ["a"]
    assert len(receipt["trials"]) == 3
    assert [(row["id"], row["execution"], row["behavior"]) for row in receipt["trials"][1:]] == [
        ("b@1/1", ERROR, ERROR), ("c@1/1", ERROR, ERROR)]
    assert receipt["usage"]["requests"] is None


async def test_a_failed_case_has_one_trial_even_with_budget_left(
    inputs_for, clean_pg_url, pg_template,
):
    cases = [declared_case("a", outcome="silent:no_trigger"), declared_case("b")]
    rc, receipt, requests, started, stimuli = await _run(
        inputs_for(*cases), clean_pg_url, pg_template)
    assert started == stimuli == ["a", "b"] and receipt["stopped"] is None
    assert rc == 1 and [row["behavior"] for row in receipt["trials"]] == [FAIL, PASS]
    assert 1 < len(requests) < 20


async def test_source_cut_reads_database_name_revision_and_watermark(clean_pg_url):
    from sqlalchemy import text

    before = await read_source_cut(clean_pg_url)
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE alembic_version SET version_num = 'generated'"))
            await conn.execute(text(
                "INSERT INTO messages (platform, conversation_id, conversation_type, "
                "sender_id, sender_name, ts, body)"
                " VALUES ('signal', 'generated-room', 'group', 'generated-sender', "
                "'Generated', 42, 'sample')"
            ))
        after = await read_source_cut(clean_pg_url)
    finally:
        await engine.dispose()
    assert before.source == after.source == clean_pg_url.rsplit("/", 1)[1]
    assert before.alembic_head != after.alembic_head == "generated"
    assert before.watermark_ms == 0 and after.watermark_ms == 42


async def test_signed_source_cut_uses_the_latest_visible_message(inputs_for, clean_pg_url):
    inputs = inputs_for(declared_case("visible-source-cut"))
    model = GeneratedModel()
    run = OfflineRun(
        model=model, root=inputs.root, corpora=inputs.corpora, rubrics=inputs.rubrics,
        lock_path=inputs.lock_path, calibration_path=inputs.calibration,
        approvals_path=inputs.approvals,
    )
    args = Namespace(
        plan=inputs.plan, config=inputs.config, source_url=clean_pg_url,
        revocation_authority_url=clean_pg_url,
        identity=inputs.identity, policy=inputs.policy, evidence_root=inputs.evidence,
    )
    engine = create_sql_engine(clean_pg_url)
    try:
        registration = _registration()
        records = SqlRecordStore(engine, registration=registration)
        message = _Writer(engine, registration)._message()
        earlier, forgotten, new_visible = (message.timestamp + offset for offset in (1, 9, 4))
        await records.append(message=replace(message, timestamp=earlier), person_id=_PERSON)
        gone = await records.append(
            message=replace(message, timestamp=forgotten), person_id=_PERSON,
        )
        await _approve_plan(inputs, clean_pg_url)
        assert (await run.preflight(args)).plan.source_cut.watermark_ms == forgotten

        revoked = item_graph_id("messages", (gone,), _UNIT)
        await SqlMemoryIntake(engine, registration, SqlCognitiveGraph(engine)).forget(
            unit=_UNIT, author=_PERSON, targets=(revoked,), at=_AT,
        )
        assert (await read_source_cut(clean_pg_url)).watermark_ms == earlier
        with pytest.raises(ValueError, match="source cut changed"):
            await run.preflight(args)

        await _approve_plan(inputs, clean_pg_url)
        assert (await run.preflight(args)).plan.source_cut.watermark_ms == earlier
        assert str(forgotten) not in inputs.plan.read_text()
        await records.append(message=replace(message, timestamp=new_visible), person_id=_PERSON)
        with pytest.raises(ValueError, match="source cut changed"):
            await run.preflight(args)
        assert (await read_source_cut(clean_pg_url)).watermark_ms == new_visible
        assert not model.requests
    finally:
        await engine.dispose()
