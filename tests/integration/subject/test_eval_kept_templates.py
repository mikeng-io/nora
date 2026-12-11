"""Registered templates a keeping run leaves for the next run with the same key."""

from __future__ import annotations

import asyncio
import json
import re
from argparse import Namespace
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from functools import partial
from itertools import count
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy import event, text
from sqlalchemy.engine import URL, Engine, make_url

from evals import template_watchdog, templates_cli
from evals.plan import SUBJECT_PINS, Plan, RevocationAuthority, read_source_cut
from nora.infra.embedder import fingerprint
from nora.infra.sql import create_sql_engine, snapshot_at
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH, REGISTRY
from nora.infra.sql.graph_exchanges import SqlExchanges
from nora.infra.sql.migrations_runner import alembic_config, current_revision, head_revision
from nora.infra.sql.schema import MESSAGES
from nora.subject import sandbox_registration
from nora.subject.eval_evidence import EvidenceError, read_events
from nora.subject.obtain import SubjectSpec
from nora.subject.reflection_sandbox import drop_disposable_clone
from nora.subject.sandbox import _sibling, sandbox_database
from nora.subject.sandbox_index import index_sandbox
from nora.subject.sandbox_registration import (
    RegisteredTemplates,
    _exists,
    drop_kept,
    kept_templates,
)
from nora.subject.sandbox_trial import is_disposable_clone
from tests.integration.subject.eval_runner_support import (
    CUT_MS,
    IDENTITY,
    POLICY,
    ROOM,
    evidence_run,
    exchange_id,
)
from tests.integration.subject.test_eval_index_restore import (
    BODY,
    GRAPH_ID,
    MODEL,
    UNIT,
    _cut_before_registration,
)

pytestmark = pytest.mark.fresh_database
CUT = datetime.fromtimestamp(CUT_MS / 1000, UTC)
KEPT_NAME = re.compile(r"nora_e6_kept_[0-9a-f]{12}_[0-9a-f]{24}")
HEAD_NAME = re.compile(r"nora_e6_head_[0-9a-f]{12}_[0-9a-f]{24}")
BEHIND = "0184_presence_fix_unit"


@pytest.fixture
async def behind_source(empty_pg_url):
    await asyncio.to_thread(command.upgrade, alembic_config(empty_pg_url), BEHIND)
    return empty_pg_url


async def test_source_cut_checks_forgets_before_the_overlay_migration(behind_source):
    engine = create_sql_engine(behind_source)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("""
                INSERT INTO registry (id, unit, kind)
                VALUES ('visible-id', 'unit-a', 'item'), ('forgotten-id', 'unit-a', 'item'),
                       ('hidden-id', 'unit-a', 'item'), ('forget-id', 'unit-a', 'item')
            """))
            await conn.execute(text("""
                INSERT INTO messages (platform, conversation_id, conversation_type, sender_id,
                                      sender_name, ts, body, unit, graph_id, hidden_at)
                VALUES ('signal', 'generated-room', 'group', 'actor', 'Generated',
                        11, 'visible', 'unit-a', 'visible-id', NULL),
                       ('signal', 'generated-room', 'group', 'actor', 'Generated',
                        22, 'forgotten', 'unit-a', 'forgotten-id', NULL),
                       ('signal', 'generated-room', 'group', 'actor', 'Generated',
                        33, 'hidden', 'unit-a', 'hidden-id', 99)
            """))
        assert (await read_source_cut(behind_source)).watermark_ms == 22
        async with engine.begin() as conn:
            await conn.execute(text("""
                INSERT INTO forget_request (author, targets, delete_now, graph_id, unit)
                VALUES ('actor', ARRAY['forgotten-id'], false, 'forget-id', 'unit-a')
            """))
        assert (await read_source_cut(behind_source)).watermark_ms == 11
    finally:
        await engine.dispose()


def _userinfo(url: str) -> str:
    """The `user:password@` part every rendered authority URL would carry."""
    address = make_url(url)
    return f"{address.username}:{address.password}@"


def _registration_kinds(events):
    return [event["kind"] for event in events if event["kind"].startswith("registration.")]


async def _template(source_url, blank, *, code_sha, cut=CUT):
    async with AsyncExitStack() as stack:
        templates = RegisteredTemplates(
            stack, source_cut=(await read_source_cut(source_url)).model_dump_json(),
            code_sha=code_sha, keep=True, revocation_authority_url=source_url)
        return await templates.get(
            source_url, cut, blank=blank, policy=POLICY, identity=IDENTITY, channels=None)


async def test_a_kept_template_outlives_its_run_and_only_its_key_reuses_it(
    clean_pg_url, pg_template, tmp_path,
):
    await _cut_before_registration(clean_pg_url, tmp_path)
    with evidence_run(tmp_path) as evidence:
        first = await _template(clean_pg_url, pg_template, code_sha="a" * 40)
        second = await _template(clean_pg_url, pg_template, code_sha="a" * 40)
        changed = await _template(clean_pg_url, pg_template, code_sha="b" * 40)
        async with AsyncExitStack() as stack:
            # The startup sweep drops run-owned leftovers and never a kept template.
            assert await RegisteredTemplates(stack).sweep(clean_pg_url) == ()
        events = read_events(evidence.path)

    assert first == second != changed
    assert await kept_templates(clean_pg_url) == tuple(sorted((first, changed)))
    # The authority's credentials reach neither the kept names nor the retained evidence.
    assert all(KEPT_NAME.fullmatch(name) for name in (first, changed))
    retained = "".join(f.read_text(encoding="utf-8", errors="replace")
                       for f in evidence.path.rglob("*") if f.is_file())
    assert retained and _userinfo(clean_pg_url) not in retained
    assert _registration_kinds(events) == [
        "registration.restored", "registration.kept", "registration.reused",
        "registration.restored", "registration.kept",
    ]
    assert await drop_kept(clean_pg_url) == tuple(sorted((first, changed)))
    assert await kept_templates(clean_pg_url) == ()


async def test_registered_template_adopts_history_before_the_trial_seed(
    clean_pg_url, pg_template, tmp_path,
):
    await _cut_before_registration(clean_pg_url, tmp_path, embed_pointers=True)
    async with AsyncExitStack() as stack:
        templates = RegisteredTemplates(stack, keep=True, revocation_authority_url=clean_pg_url)
        stack.push_async_callback(drop_kept, clean_pg_url)
        with evidence_run(tmp_path):
            template = await templates.get(
                clean_pg_url, CUT, blank=pg_template, policy=POLICY, identity=IDENTITY,
                channels=None, model_id=MODEL,
            )
        url = await stack.enter_async_context(sandbox_database(clean_pg_url, template=template))
        await templates.verify_trial(clean_pg_url, url)
        engine = create_sql_engine(url)
        row = GRAPH_SEARCH.c
        state = sa.select(
            row.graph_id, row.embedding_model, row.embedded_at, sa.literal_column("xmin::text"),
        )
        try:
            async with engine.begin() as conn:
                source_exchange = await exchange_id(conn, GRAPH_ID)
                inherited = (await conn.execute(
                    state.where(row.graph_id == source_exchange),
                )).one()
                assert tuple(inherited)[:3] == (source_exchange, fingerprint(MODEL), CUT_MS)
                # Give the trial one fresh message; its exchange is the search input.
                await conn.execute(sa.insert(REGISTRY).values(
                    id="trial-seed", unit=UNIT, kind="item", table_name="messages",
                ))
                await conn.execute(sa.insert(MESSAGES).values(
                    platform=ROOM[0], conversation_id=ROOM[1], conversation_type="group",
                    ts=CUT_MS + 601_000, body=BODY, sender_id="generated-seed",
                    sender_name="Miles", is_nora=0, graph_id="trial-seed", unit=UNIT,
                    origin_room=ROOM[1], occurred_at=CUT + timedelta(seconds=601),
                    asserted_at=CUT + timedelta(seconds=601),
                ))
                await SqlExchanges().rebuild_exchanges(conn)
                trial_exchange = await exchange_id(conn, "trial-seed")
                assert trial_exchange is not None and trial_exchange != source_exchange
                assert await conn.scalar(sa.select(row.graph_id).where(
                    row.graph_id == trial_exchange, row.embedding.is_(None),
                    row.embed_attempts == 0,
                )) == trial_exchange
            await index_sandbox(
                url, source_url=clean_pg_url, model_id=MODEL, projection="inherit",
                revocation_authority_url=clean_pg_url,
            )
            async with engine.connect() as conn:
                results = {row.graph_id: tuple(row) for row in await conn.execute(state)}
                assert results[source_exchange] == tuple(inherited)
                assert results[trial_exchange][:3] == (
                    trial_exchange, fingerprint(MODEL), CUT_MS,
                )
        finally:
            await engine.dispose()


async def test_prebuild_keeps_a_registered_template_for_later_reuse(
    clean_pg_url, pg_template, tmp_path,
):
    await _cut_before_registration(clean_pg_url, tmp_path)
    with evidence_run(tmp_path) as evidence:
        async with AsyncExitStack() as stack:
            templates = RegisteredTemplates(
                stack, source_cut=(await read_source_cut(clean_pg_url)).model_dump_json(),
                code_sha="a" * 40, keep=True, revocation_authority_url=clean_pg_url)
            built, = await templates.prebuild(
                clean_pg_url, (CUT,), blank=pg_template, policy=POLICY,
                identity=IDENTITY, channels=None)
        reused = await _template(clean_pg_url, pg_template, code_sha="a" * 40)
        events = read_events(evidence.path)

    assert reused == built
    assert await kept_templates(clean_pg_url) == (built,)
    assert _registration_kinds(events) == [
        "registration.restored", "registration.kept", "registration.reused",
    ]
    assert await drop_kept(clean_pg_url) == (built,)


async def test_an_unavailable_revocation_source_keeps_the_kept_template(
    clean_pg_url, pg_template, tmp_path,
):
    await _cut_before_registration(clean_pg_url, tmp_path)
    source_cut = (await read_source_cut(clean_pg_url)).model_dump_json()
    with evidence_run(tmp_path):
        async with AsyncExitStack() as stack:
            async with sandbox_database(
                clean_pg_url, template=make_url(clean_pg_url).database,
                disconnect_template=False,
            ) as authority:
                templates = RegisteredTemplates(
                    stack, source_cut=source_cut, code_sha="a" * 40, keep=True,
                    revocation_authority_url=authority)
                kept = await templates.get(clean_pg_url, CUT, blank=pg_template, policy=POLICY,
                                           identity=IDENTITY, channels=None)
            with pytest.raises(EvidenceError, match="revocation source is unavailable") as failed:
                await templates.get(clean_pg_url, CUT, blank=pg_template, policy=POLICY,
                                    identity=IDENTITY, channels=None)
    # The failure names the source, never its address or credentials, and chains no cause.
    assert _userinfo(authority) not in str(failed.value)
    assert failed.value.__cause__ is None

    # Unavailable is not a changed overlay: the kept template survives for its key.
    assert await kept_templates(clean_pg_url) == (kept,)
    assert await drop_kept(clean_pg_url) == (kept,)


@pytest.mark.parametrize("action", ["get", "prebuild"])
async def test_templates_refuse_unset_authority_before_connecting(action, monkeypatch):
    monkeypatch.delenv("NORA_EVAL_REVOCATION_AUTHORITY_URL", raising=False)
    source = URL.create("postgresql+asyncpg", host="127.0.0.1", database="generated_eval")

    def refuse_connect(*_):
        pytest.fail("attempted a database connection without a revocation authority")

    event.listen(Engine, "do_connect", refuse_connect)
    try:
        async with AsyncExitStack() as stack:
            templates = RegisteredTemplates(stack, keep=True)
            kwargs = {"blank": None, "policy": POLICY, "identity": IDENTITY, "channels": None}
            with pytest.raises(EvidenceError, match=(
                r"no revocation authority is configured \(NORA_EVAL_REVOCATION_AUTHORITY_URL\)"
            )):
                if action == "get":
                    await templates.get(str(source), CUT, **kwargs)
                else:
                    await templates.prebuild(str(source), (CUT,), **kwargs)
    finally:
        event.remove(Engine, "do_connect", refuse_connect)


async def test_two_registrations_share_one_migrated_source(
    behind_source, pg_template, tmp_path, monkeypatch,
):
    seed = snapshot_at.seed
    settings = []

    async def check_seed(source, target, *args, **kwargs):
        async with target.connect() as conn:
            settings.append([
                await conn.scalar(text(f"SHOW {key}"))
                for key in ("synchronous_commit", "maintenance_work_mem",
                            "max_parallel_maintenance_workers")
            ])
        return await seed(source, target, *args, **kwargs)

    monkeypatch.setattr(snapshot_at, "seed", check_seed)
    with evidence_run(tmp_path) as evidence:
        async with AsyncExitStack() as stack:
            templates = RegisteredTemplates(stack, revocation_authority_url=behind_source)
            for policy in (POLICY, POLICY + "\n"):
                await templates.get(behind_source, CUT, blank=pg_template, policy=policy,
                                    identity=IDENTITY, channels=None)
        events = read_events(evidence.path)
    assert sum(row["kind"] == "source_copy.built" for row in events) == 1
    assert _registration_kinds(events) == ["registration.restored"] * 2
    assert settings == [["off", "256MB", "0"]] * 2
    async with AsyncExitStack() as stack:
        assert await RegisteredTemplates(stack).sweep(behind_source) == ()
    assert await kept_templates(behind_source) == ()
    assert await asyncio.to_thread(current_revision, behind_source) == BEHIND


async def test_kept_source_copy_uses_the_whole_key_and_follows_template_cleanup(
    behind_source, pg_template, tmp_path, monkeypatch, capsys,
):
    source_cut = await read_source_cut(behind_source)

    async def build(cut, *, code_sha="a" * 40, source=source_cut):
        async with AsyncExitStack() as stack:
            templates = RegisteredTemplates(
                stack, source_cut=source.model_dump_json(), code_sha=code_sha,
                keep=True, revocation_authority_url=behind_source,
            )
            return await templates.get(behind_source, cut, blank=pg_template, policy=POLICY,
                                       identity=IDENTITY, channels=None)

    try:
        with evidence_run(tmp_path) as evidence:
            first = await build(CUT)
            second = await build(CUT + timedelta(hours=1))
            await build(CUT, code_sha="b" * 40)
            await build(CUT, source=source_cut.model_copy(update={
                "watermark_ms": source_cut.watermark_ms + 1,
            }))
            monkeypatch.setattr(sandbox_registration, "head_revision", lambda: "new-key-head")
            await build(CUT + timedelta(hours=2))
            copies = [(row["kind"], row["database"]) for row in read_events(evidence.path)
                      if row["kind"].startswith("source_copy.")]

        assert [kind for kind, _ in copies] == [
            "source_copy.built", "source_copy.reused", *["source_copy.built"] * 3,
        ]
        names = {name for _, name in copies}
        assert copies[0][1] == copies[1][1] and len(names) == 4
        assert all(HEAD_NAME.fullmatch(name) for name in names)
        async with AsyncExitStack() as stack:
            orphan = f"{copies[0][1].rsplit('_', 1)[0]}_{'1' * 12}_{'2' * 12}"
            await stack.enter_async_context(
                sandbox_database(behind_source, template=pg_template, name=orphan))
            assert await RegisteredTemplates(stack).sweep(behind_source) == (orphan,)
        assert await asyncio.to_thread(
            templates_cli.templates_main, ["list", "--source-url", behind_source]) == 0
        assert {first, second, *names} <= set(capsys.readouterr().out.splitlines())
        assert await asyncio.to_thread(
            templates_cli.templates_main, ["drop", "--source-url", behind_source]) == 0
        assert await kept_templates(behind_source) == ()
    finally:
        await drop_kept(behind_source)


@pytest.mark.parametrize(("logger", "level", "message", "trigger"), [
    ("nora.app.wake", "ERROR", "private log body", "wake_error"),
    ("nora.app.bridge_queue", "WARNING", "private transient failure", "bridge_transient_failure"),
    ("nora.app.other", "ERROR", "private transient failure", None),
], ids=["wake-error", "bridge-transient", "unrelated"])
async def test_watchdog_stops_in_progress_build(
    behind_source, pg_template, tmp_path, monkeypatch, logger, level, message, trigger,
):
    source_cut = await read_source_cut(behind_source)
    plan = Plan(
        schema_version=2, subject_sha="a" * 40, subject_pins=SUBJECT_PINS,
        lock_hash="b" * 64, source_cut=source_cut,
        budget={"estimated_requests": 1, "max_requests": 1, "max_output_tokens": 1},
        corpora=[{"corpus": "generated", "k": 1, "bind": "pass@k", "cases": ["generated"]}],
        model_gateway=None, restore_check=None,
        revocation_authority=RevocationAuthority.from_url(behind_source),
    )
    path = tmp_path / "plan.json"
    path.write_bytes(plan.canonical())
    subject = SubjectSpec(database_url="", workdir=tmp_path, policy=POLICY, identity=IDENTITY)
    case = SimpleNamespace(anchor=SimpleNamespace(before_ms=CUT_MS))
    monkeypatch.setattr(templates_cli, "clean_head", lambda _: plan.subject_sha)
    monkeypatch.setattr(templates_cli.OfflineRun, "_load_trials",
                        lambda *_: (subject, [("generated", case, 1)]))
    monkeypatch.delenv("NORA_EVAL_DISCORD_CHANNELS", raising=False)
    monkeypatch.setattr(template_watchdog, "_SAMPLE_SECONDS", 0)
    ticks = count(start=10, step=10)
    monkeypatch.setattr(template_watchdog, "_cpu_ticks", lambda: (next(ticks), 0))

    ignored = asyncio.Event()

    class Logs(asyncio.StreamReader):
        async def readline(self):
            if self.line_read:
                ignored.set()
            line = await super().readline()
            self.line_read = True
            return line

        line_read = False

    logs = Logs()
    async def inspect():
        return b"true\n", None

    def kill():
        process.returncode = -9
        logs.feed_eof()

    async def wait():
        return process.returncode

    process = SimpleNamespace(stdout=logs, returncode=None, kill=kill, wait=wait)

    async def docker(action, *args):
        if action == "inspect":
            return SimpleNamespace(communicate=inspect, returncode=0, stdout=None, wait=wait)
        assert (action, *args) == ("logs", "-f", "--since", "0s", "--", "nora")
        return process

    monkeypatch.setattr(template_watchdog, "_docker", docker)
    register = sandbox_registration._register
    cancelled = False

    async def in_progress(*args, **kwargs):
        nonlocal cancelled
        logs.feed_data(json.dumps({"logger": logger, "level": level, "message": message}).encode()
                       + b"\n")
        try:
            await ignored.wait()
        except asyncio.CancelledError:
            cancelled = True
            raise
        await register(*args, **kwargs)

    monkeypatch.setattr(sandbox_registration, "_register", in_progress)
    args = Namespace(plan=path, source_url=behind_source, config=None, parallel=1,
                     revocation_authority_url=behind_source, evidence_root=tmp_path / "evidence",
                     pause_seconds=0, batch_size=2, batch_pause_seconds=0,
                     production_watch=True, production_container="nora")
    try:
        if trigger is None:
            names = await templates_cli.build(args, template=pg_template)
            root, moment = names
            assert root.startswith("nora_e6_kept_")
            assert moment.startswith("nora_e6_moment_")
            assert not cancelled
            kept = set(await kept_templates(behind_source))
            assert {root, moment} <= kept
            source_copy, = kept - {root, moment}
            assert source_copy.startswith("nora_e6_head_")
        else:
            with pytest.raises(EvidenceError, match=trigger):
                await templates_cli.build(args, template=pg_template)
            assert cancelled
            assert await kept_templates(behind_source) == ()
            async with AsyncExitStack() as stack:
                assert await RegisteredTemplates(stack).sweep(behind_source) == ()
        path, = args.evidence_root.glob("templates-*")
        events = read_events(path)
        summary, = [row for row in events if row["kind"] == "registration.pacing"]
        assert summary["batch_size"] == 2
        assert (summary["seconds"] > 0) is (trigger is None)
        stopped = [row for row in events if row["kind"] == "watchdog.stopped"]
        assert [row["trigger"] for row in stopped] == ([] if trigger is None else [trigger])
        assert all(row["timestamp"] and message not in json.dumps(row) for row in stopped)
    finally:
        await drop_kept(behind_source)
    assert await kept_templates(behind_source) == ()


async def test_explicit_reuse_recovers_a_kept_template_build_commit(
    clean_pg_url, pg_template, tmp_path,
):
    await _cut_before_registration(clean_pg_url, tmp_path)
    source_cut = (await read_source_cut(clean_pg_url)).model_dump_json()
    older, current = "a" * 40, "b" * 40
    with evidence_run(tmp_path) as evidence:
        try:
            async with AsyncExitStack() as stack:
                builder = RegisteredTemplates(
                    stack, source_cut=source_cut, code_sha=older, keep=True,
                    revocation_authority_url=clean_pg_url,
                )
                built, = await builder.prebuild(
                    clean_pg_url, (CUT,), blank=pg_template, policy=POLICY,
                    identity=IDENTITY, channels=None,
                )
                reader = RegisteredTemplates(
                    stack, source_cut=source_cut, code_sha=current, reuse_template=built,
                    reuse_commits=(current, older), revocation_authority_url=clean_pg_url,
                )
                with pytest.raises(EvidenceError, match="reuse-template: existing kept template"):
                    await reader.get(
                        clean_pg_url, CUT, blank=pg_template, policy=POLICY + "\n",
                        identity=IDENTITY, channels=None,
                    )
                reused = await reader.get(
                    clean_pg_url, CUT, blank=pg_template, policy=POLICY,
                    identity=IDENTITY, channels=None,
                )
            assert reused == built
            assert reader.reused_template_commit == older
            receipts = [row for row in read_events(evidence.path)
                        if row["kind"] == "registration.reused"]
            assert [row["template_commit"] for row in receipts] == [older]
            assert await kept_templates(clean_pg_url) == (built,)
        finally:
            await drop_kept(clean_pg_url)


_REPLAY_TABLES = frozenset({
    "graph_replay_receipt",
    "graph_replay_receipt_input",
    "graph_replay_ready_input",
    "graph_replay_ready_state",
    "graph_replay_unknown_input",
})


def _parse_sandbox_output(stdout: str) -> dict[str, str]:
    pairs = {}
    for line in stdout.splitlines():
        if ": " in line:
            key, value = line.split(": ", 1)
            pairs[key] = value
    return pairs


async def test_reflection_sandbox_builds_one_template_and_keeps_its_clone(
    behind_source, pg_template, tmp_path, monkeypatch, capsys, example_config_path,
):
    identity = tmp_path / "identity.toml"
    policy = tmp_path / "policy.toml"
    identity.write_text(IDENTITY, encoding="utf-8")
    policy.write_text(POLICY, encoding="utf-8")
    evidence_root = tmp_path / "evidence"
    monkeypatch.setattr(templates_cli, "clean_head", lambda _: "a" * 40)
    monkeypatch.setattr(
        templates_cli, "build_reflection_sandbox",
        partial(templates_cli.build_reflection_sandbox, template=pg_template),
    )
    monkeypatch.delenv("NORA_EVAL_DISCORD_CHANNELS", raising=False)
    argv = [
        "--source-url", behind_source,
        "--until", CUT.isoformat(),
        "--config", str(example_config_path),
        "--identity", str(identity),
        "--policy", str(policy),
        "--evidence-root", str(evidence_root),
        "--revocation-authority-url", behind_source,
        "--pause-seconds", "0",
        "--batch-pause-seconds", "0",
        "--no-production-watch",
    ]
    clones: list[str] = []
    try:
        assert await asyncio.to_thread(templates_cli.reflection_sandbox_main, argv) == 0
        out = capsys.readouterr().out
        assert _userinfo(behind_source) not in out
        assert "postgresql" not in out
        first = _parse_sandbox_output(out)
        template_name, clone_name = first["template"], first["clone"]
        clones.append(clone_name)

        kept = await kept_templates(behind_source)
        registered = [name for name in kept if name.startswith("nora_e6_kept_")]
        moments = [name for name in kept if name.startswith("nora_e6_moment_")]
        assert registered == [template_name]
        assert moments == []
        assert is_disposable_clone(clone_name)
        assert await _exists(behind_source, clone_name)

        clone_url = _sibling(behind_source, clone_name)
        assert await asyncio.to_thread(current_revision, clone_url) == head_revision()
        assert await asyncio.to_thread(current_revision, behind_source) == BEHIND
        engine = create_sql_engine(clone_url)
        try:
            async with engine.connect() as conn:
                tables = set(await conn.scalars(text(
                    "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
                )))
        finally:
            await engine.dispose()
        assert tables >= _REPLAY_TABLES

        # A second run reuses the registered template and creates a second persistent clone.
        assert await asyncio.to_thread(templates_cli.reflection_sandbox_main, argv) == 0
        second = _parse_sandbox_output(capsys.readouterr().out)
        assert second["template"] == template_name
        assert second["clone"] != clone_name
        assert is_disposable_clone(second["clone"])
        clones.append(second["clone"])
        assert await _exists(behind_source, second["clone"])

        # Dropping a disposable clone removes only that clone.
        assert await asyncio.to_thread(
            templates_cli.reflection_sandbox_main,
            ["drop", clone_name, "--source-url", behind_source],
        ) == 0
        assert not await _exists(behind_source, clone_name)
        assert await _exists(behind_source, second["clone"])
    finally:
        for name in clones:
            if await _exists(behind_source, name):
                await drop_disposable_clone(behind_source, name)
        await drop_kept(behind_source)


@pytest.mark.parametrize("bad_name", [
    "nora",
    "nora_e6_eval",
    f"nora_e6_kept_{'a' * 12}_{'b' * 24}",
    "postgres",
    "",
    "nora_sb_nothex000000",
])
def test_reflection_sandbox_drop_refuses_a_non_clone(bad_name, capsys):
    credential = "-".join(("generated", "secret"))
    source = URL.create(
        "postgresql+asyncpg", username="nora", password=credential,
        host="127.0.0.1", database="nora_e6_eval",
    ).render_as_string(hide_password=False)

    def refuse_connect(*_):
        pytest.fail("attempted a database connection for a non-clone drop")

    event.listen(Engine, "do_connect", refuse_connect)
    try:
        rc = templates_cli.reflection_sandbox_main(["drop", bad_name, "--source-url", source])
    finally:
        event.remove(Engine, "do_connect", refuse_connect)
    assert rc == 2
    err = capsys.readouterr().err
    assert "not a disposable eval clone" in err
    assert credential not in err
