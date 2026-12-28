"""Edits reach the real composition's next admission without recreating it."""

import asyncio
import os
from datetime import UTC, datetime

import pytest

from nora.analytics.composition import build_rollup
from nora.app.composition import build_dependencies
from nora.config_reload import ReloadFiles
from nora.domain.models import NormalizedMessage
from nora.ingest.stages import scope
from nora.obs.metrics import Metrics
from nora.presence.composition import build_collector
from tests.builders import override_config
from tests.test_composition import cfg as cfg
from tests.test_composition import owned_dependencies as owned_dependencies


def room(room_id, label):
    return (
        '[[conversations]]\nplatform = "signal"\n'
        f'id = "{room_id}"\nlabel = "{label}"\npersons = "*"\n'
    )


@pytest.fixture
async def running(cfg, monkeypatch):
    monkeypatch.setattr("nora.config_reload.POLL_SECONDS", 0.01)
    deps = await build_dependencies(cfg)
    try:
        yield deps
    finally:
        await deps.background.cancel_all()
        await deps.audit.aclose()


async def reloaded(deps, file, outcome, count=1):
    async with asyncio.timeout(2):
        while deps.metrics.get(  # noqa: ASYNC110 — observe the real asynchronous poller
            "nora_config_reloads_total", file=file, outcome=outcome,
        ) < count:
            await asyncio.sleep(0.005)


async def reload_seen(deps, file):
    async with asyncio.timeout(2):
        while sum(  # noqa: ASYNC110 — observe the real asynchronous poller
            deps.metrics.get("nora_config_reloads_total", file=file, outcome=outcome)
            for outcome in ("applied", "refused", "restart_required")
        ) == 0:
            await asyncio.sleep(0.005)


async def admitted(deps, room_id):
    return await scope.run(
        message=NormalizedMessage(
            "signal", room_id, "group", "+85212345678", "Miles", 1, "hi", {},
        ),
        policy=deps.ingest._allowlist, metrics=deps.metrics,
    )


async def test_policy_reload_admits_the_next_message_from_a_new_room(running, cfg):
    assert not await admitted(running, "g2")
    old_stat = cfg.policy_file.stat()
    cfg.policy_file.write_text('default = "deny"\n' + room("g1", "First") + room("g2", "Second"))
    os.utime(cfg.policy_file, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    await reloaded(running, "policy.toml", "applied")  # positive control: poller ran
    assert await admitted(running, "g2")
    assert {r.label for r in running.assembler._lineage.rooms} == {"First", "Second"}
    assert not running.config_reload.status()["policy"]["stale"]


async def test_the_composed_reload_is_recorded_before_it_is_live(running, cfg):
    """The composition records every accepted reload (`ReloadFiles.record_with`):
    the revision of the text the next admission obeys is already written."""
    import sqlalchemy as sa

    from nora.infra.sql.revisions import content_sha256

    text = 'default = "deny"\n' + room("g1", "First") + room("g2", "Second")
    cfg.policy_file.write_text(text)
    await reloaded(running, "policy.toml", "applied")
    assert await admitted(running, "g2")
    async with running.audit._engine.connect() as conn:
        shas = set((await conn.execute(sa.text(
            "SELECT content_sha256 FROM config_revision WHERE file = 'policy.toml'"
        ))).scalars())
    assert content_sha256(text) in shas


async def test_the_agent_serves_nothing_until_its_boot_revisions_are_recorded(
    cfg, monkeypatch, tmp_path, caplog,
):
    """The agent records its boot config, policy and identity before it builds
    anything that serves, retrying a failed write; what lands is the bytes it
    parsed, even when the files are replaced after."""
    import logging

    import sqlalchemy as sa

    from nora.app.audience import audience_at
    from nora.infra.sql import create_sql_engine

    monkeypatch.setattr("nora.config_reload.BOOT_RETRY_SECONDS", 0.01)
    boot = tmp_path / "config.toml"
    boot.write_text("# booted\n")
    booted_config, booted_policy = boot.read_bytes(), cfg.policy_file.read_text()
    # Repointed after the agent parsed it and before anything is recorded.
    (tmp_path / "other.toml").write_text("# not what booted\n")
    boot.unlink()
    boot.symlink_to(tmp_path / "other.toml")
    engine = create_sql_engine(os.environ["DATABASE_URL"])
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text(
                "ALTER TABLE config_revision RENAME TO config_revision_away"))
        caplog.set_level(logging.ERROR, logger="nora.config_reload")
        starting = asyncio.ensure_future(build_dependencies(
            cfg, boot_config=(boot, booted_config)))
        async with asyncio.timeout(10):
            while sum("boot revision" in r.getMessage() for r in caplog.records) < 3:  # noqa: ASYNC110
                await asyncio.sleep(0.005)
        assert not starting.done()  # nothing composed: nothing can admit a message
        cfg.policy_file.write_text(booted_policy + room("g3", "Third"))  # rewritten while waiting
        async with engine.begin() as conn:
            await conn.execute(sa.text(
                "ALTER TABLE config_revision_away RENAME TO config_revision"))
        deps = await asyncio.wait_for(starting, 30)
        try:
            got = await audience_at(engine, platform="signal", conversation_id="g1",
                                    at=datetime.now(UTC))
            assert not {"policy.toml", "identity.toml", "config.toml"} & set(got.missing)
            async with engine.connect() as conn:
                first = dict((await conn.execute(sa.text(
                    "SELECT DISTINCT ON (r.file) r.file, b.content FROM config_revision r "
                    "JOIN revision_blob b ON b.sha256 = r.content_sha256 ORDER BY r.file, r.id"
                ))).all())
            assert first["config.toml"] == booted_config.decode()
            assert first["policy.toml"] == booted_policy
            assert await admitted(deps, "g1")
        finally:
            await deps.background.cancel_all()
            await deps.audit.aclose()
    finally:
        await engine.dispose()


async def test_a_failed_first_read_of_a_boot_file_refuses_the_agents_start(
    cfg, monkeypatch, tmp_path,
):
    """A boot file the agent cannot read is never parsed or recorded from a
    later read: startup refuses on the first failure."""
    import pathlib

    import sqlalchemy as sa

    from nora.app.startup import StartupError
    from nora.infra.sql import create_sql_engine

    boot = tmp_path / "config.toml"
    boot.write_text("# booted\n")
    target, reads, real = cfg.policy_file.resolve(), [], pathlib.Path.read_bytes

    def flaky(self):  # the filesystem boundary: the first read of policy.toml fails
        if self.resolve() == target:
            reads.append(self)
            if len(reads) == 1:
                raise PermissionError(13, "Permission denied")
        return real(self)

    engine = create_sql_engine(os.environ["DATABASE_URL"])
    try:
        async with engine.connect() as conn:
            before = (await conn.execute(sa.text("SELECT count(*) FROM config_revision"))).scalar()
        monkeypatch.setattr(pathlib.Path, "read_bytes", flaky)
        with pytest.raises(StartupError, match="policy file not readable"):
            await build_dependencies(cfg, boot_config=(boot, boot.read_bytes()))
        monkeypatch.setattr(pathlib.Path, "read_bytes", real)
        assert len(reads) == 1  # never retried by a second read
        async with engine.connect() as conn:
            after = (await conn.execute(sa.text("SELECT count(*) FROM config_revision"))).scalar()
        assert after == before
    finally:
        await engine.dispose()


@pytest.mark.parametrize("edit", ["malformed", "missing", "empty"])
async def test_invalid_policy_keeps_the_last_applied_policy_and_counts_refused(running, cfg, edit):
    cfg.policy_file.write_text('default = "deny"\n' + room("g2", "Second"))
    await reloaded(running, "policy.toml", "applied")
    if edit == "missing":
        cfg.policy_file.unlink()
    else:
        cfg.policy_file.write_text('default = "deny"\n' if edit == "empty" else "[[broken")
    await reloaded(running, "policy.toml", "refused")
    assert await admitted(running, "g2")
    assert not await admitted(running, "g1")
    await asyncio.sleep(0.04)
    assert running.metrics.get("nora_config_reloads_total", outcome="refused") == 1
    assert running.config_reload.status()["policy"]["stale"]


async def test_restart_only_policy_change_refuses_the_entire_candidate(running, cfg):
    cfg.policy_file.write_text(
        'default = "deny"\n[units.nora]\nworkspace = "home"\n'
        + room("g2", "Second")
    )
    await reloaded(running, "policy.toml", "restart_required")
    assert await admitted(running, "g1")
    assert not await admitted(running, "g2")
    assert not running.ingest._allowlist.units_declared
    assert running.metrics.get("nora_config_reloads_total", outcome="applied") == 0


async def test_identity_reload_resolves_a_new_person_and_keeps_last_good(running, cfg):
    assert running.persons.resolve("signal", "+85287654321") is None
    cfg.identity_file.write_text(
        '[persons.miles]\nname = "Miles"\n'
        '[persons.miles_old_id]\nname = "Miles"\n'
        '[[persons.miles_old_id.signal]]\nphone = "+85287654321"\n'
    )
    await reloaded(running, "identity.toml", "applied")
    assert running.persons.resolve("signal", "+85287654321").person_id == "miles_old_id"
    cfg.identity_file.write_text('[persons.nora]\nname = "Miles"\n')
    await reloaded(running, "identity.toml", "refused")
    assert running.persons.resolve("signal", "+85287654321").person_id == "miles_old_id"
    assert "nora" not in running.persons.by_person


async def test_a_reload_carrying_the_removed_workspaces_table_is_refused_without_changing_people(
    running, cfg,
):
    before = set(running.persons.by_person)
    assert before == {"miles"}
    cfg.identity_file.write_text(
        cfg.identity_file.read_text()
        + '[workspaces.home]\nhoncho_workspace = "nora-home"\n'
    )

    await reload_seen(running, "identity.toml")

    assert running.metrics.get(
        "nora_config_reloads_total", file="identity.toml", outcome="refused",
    ) == 1
    assert running.metrics.get(
        "nora_config_reloads_total", file="identity.toml", outcome="applied",
    ) == 0
    assert set(running.persons.by_person) == before


async def test_a_reload_carrying_an_unknown_identity_table_is_refused_without_changing_people(
    running, cfg,
):
    before = set(running.persons.by_person)
    assert before == {"miles"}
    cfg.identity_file.write_text(
        '[honcho]\nworkspace_id = "nora-home"\n'
        '[persons.miles]\nname = "Miles"\n'
        '[persons.miles_old_id]\nname = "Miles"\n'
    )

    await reload_seen(running, "identity.toml")

    assert running.metrics.get(
        "nora_config_reloads_total", file="identity.toml", outcome="refused",
    ) == 1
    assert running.metrics.get(
        "nora_config_reloads_total", file="identity.toml", outcome="applied",
    ) == 0
    assert set(running.persons.by_person) == before
    assert "miles_old_id" not in running.persons.by_person


async def test_presence_and_analytics_recompute_their_identity_and_room_scopes(cfg, monkeypatch):
    monkeypatch.setattr("nora.config_reload.POLL_SECONDS", 0.01)
    monkeypatch.setenv("LIFE360_AUTH_TOKEN", "synthetic-token")
    identity = (
        '[persons.miles]\nname = "Miles"\n'
        '[[persons.miles.life360]]\nmember_id = "m_alpha"\ncircle_id = "c_one"\n'
    )
    cfg.identity_file.write_text(identity)
    cfg = override_config(cfg, {"presence.enabled": True, "analytics.enabled": True})
    presence, analytics = build_collector(cfg), build_rollup(cfg)
    assert len(presence.collector.circle_summary()) == 1
    assert len(analytics.subjects) == 1
    tasks = [asyncio.create_task(presence.identity_reload.run()),
             asyncio.create_task(analytics.reload_files.run())]
    try:
        cfg.identity_file.write_text(identity + (
            '[persons.miles_old_id]\nname = "Miles"\n'
            '[[persons.miles_old_id.life360]]\nmember_id = "m_beta"\ncircle_id = "c_two"\n'
        ))
        cfg.policy_file.write_text('default = "deny"\n' + room("g2", "Second"))
        await reloaded(presence, "identity.toml", "applied")
        await reloaded(analytics, "identity.toml", "applied")
        await reloaded(analytics, "policy.toml", "applied")
        assert {s.subject_id for s in analytics.runner._subjects} == {"miles", "miles_old_id"}
        assert {s.subject_id for s in analytics.subjects} == {"miles", "miles_old_id"}
        assert presence.collector.circle_summary() == [
            {"circle_id": "c_one", "members": 1}, {"circle_id": "c_two", "members": 1},
        ]
        assert analytics.runner._units._units[0].rooms == (("signal", "g2"),)
        # These are the same startup checks, not a permissive reload-only parser.
        cfg.identity_file.write_text('[persons.miles]\n[[persons.miles.life360]]\nmember_id="m_alpha"')
        await reloaded(presence, "identity.toml", "refused")
        await reloaded(analytics, "identity.toml", "refused")
        assert len(presence.collector.circle_summary()) == 2
        assert len(analytics.subjects) == 2
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await presence.store.aclose()


async def test_removing_the_last_room_keeps_its_declared_workspace_binding(cfg, monkeypatch):
    monkeypatch.setattr("nora.config_reload.POLL_SECONDS", 0.01)
    declarations = (
        'default = "deny"\n[units.nora]\nworkspace = "home"\n'
        '[units.work]\nworkspace = "work"\n'
    )
    second = room("g2", "Second") + 'unit = "work"\n'
    cfg.policy_file.write_text(declarations + room("g1", "First") + second)
    cfg.identity_file.write_text('[persons.miles]\nname = "Miles"\n')
    deps = await build_dependencies(cfg)
    try:
        cfg.policy_file.write_text(declarations + second)
        await reloaded(deps, "policy.toml", "applied")
        assert not await admitted(deps, "g1")
        assert await admitted(deps, "g2")
        # The DECLARATION outlives the room: `workspace_of` reads `[units]`,
        # not the rooms, so adding a room back needs no new declaration.
        assert deps.ingest._allowlist.workspace_of("nora") == "home"
        assert deps.ingest._allowlist.workspace_of("work") == "work"
    finally:
        await deps.background.cancel_all()
        await deps.audit.aclose()


_PRIMARY_UNITS = """
[units.nora]
workspace = "home"
primary = true
direct_tools = ["first"]

[units.work]
workspace = "work"
primary = false
"""


@pytest.mark.parametrize("change", ["marked unit", "first private listing"])
async def test_a_change_in_effective_primary_refuses_the_whole_policy(cfg, monkeypatch, change):
    monkeypatch.setattr("nora.config_reload.POLL_SECONDS", 0.01)
    original = room("g1", "First")
    if change == "marked unit":
        original += _PRIMARY_UNITS
        candidate = (
            room("g2", "Second") + _PRIMARY_UNITS.replace("primary = true", "primary = false", 1)
            .replace('direct_tools = ["first"]\n', "")
            .replace('workspace = "work"\nprimary = false', 'workspace = "work"\nprimary = true')
        )
    else:
        candidate = room("g2", "Second") + '\n[dm]\npersons = ["miles"]\n'
    cfg.policy_file.write_text(original)
    deps = await build_dependencies(cfg)
    try:
        boot = deps.config_reload.policy.current
        cfg.policy_file.write_text(candidate)
        await reloaded(deps, "policy.toml", "restart_required")
        assert deps.config_reload.policy.current is boot
        assert deps.config_reload.status()["policy"]["stale"]
        assert await admitted(deps, "g1")
        assert not await admitted(deps, "g2")
    finally:
        await deps.background.cancel_all()
        await deps.audit.aclose()


async def test_direct_tools_and_listings_reload_without_moving_primary(cfg, monkeypatch):
    monkeypatch.setattr("nora.config_reload.POLL_SECONDS", 0.01)
    original = room("g1", "First") + _PRIMARY_UNITS
    cfg.policy_file.write_text(original)
    deps = await build_dependencies(cfg)
    try:
        registry = deps.config_reload.policy.registry
        assert registry.direct_tools == {"first"}
        primary = registry.primary_unit()
        assert primary is not None
        cfg.policy_file.write_text(
            original.replace('direct_tools = ["first"]', 'direct_tools = ["next"]')
            + '\n[dm]\npersons = ["miles"]\n'
        )
        await reloaded(deps, "policy.toml", "applied")
        assert deps.config_reload.policy.registry.primary_unit() == primary
        assert deps.config_reload.policy.registry.direct_tools == {"next"}
        assert deps.config_reload.policy.dm_persons == {"miles"}
        assert not deps.config_reload.status()["policy"]["stale"]
    finally:
        await deps.background.cancel_all()
        await deps.audit.aclose()


async def test_a_second_room_unit_reloads_without_a_primary(cfg, monkeypatch):
    monkeypatch.setattr("nora.config_reload.POLL_SECONDS", 0.01)
    deps = await build_dependencies(cfg)
    try:
        assert deps.config_reload.policy.registry.primary_unit() is None
        second = room("g2", "Second") + 'unit = "work"\n'
        cfg.policy_file.write_text(room("g1", "First") + second)
        await reloaded(deps, "policy.toml", "applied")
        assert deps.config_reload.policy.registry.primary_unit() is None
        assert deps.config_reload.policy.unit_workspaces() == {"nora": "default", "work": "default"}
        assert await admitted(deps, "g2")
    finally:
        await deps.background.cancel_all()
        await deps.audit.aclose()


_IN_A_UNIT = (
    'default = "deny"\n[units.home]\nworkspace = "home"\n'
    '[[conversations]]\nplatform = "signal"\nid = "g1"\nlabel = "g1"\npersons = "*"\n'
    'unit = "home"\n'
)


@pytest.mark.parametrize("emptied", [
    'default = "deny"\n[units.home]\nworkspace = "home"\n', "",
], ids=["units kept", "no bytes"])
async def test_a_reload_that_would_allow_nothing_is_refused_and_the_rooms_stay(
    tmp_path, caplog, emptied,
):
    policy, identity = tmp_path / "policy.toml", tmp_path / "identity.toml"
    policy.write_text(_IN_A_UNIT)
    identity.write_text("")
    metrics = Metrics()
    files = ReloadFiles(policy_path=policy, identity_path=identity, ai_peer="nora",
                        metrics=metrics)

    policy.write_text(emptied)
    await files.apoll()

    assert [room.primary_id for room in files.policy.rooms()] == ["g1"]
    assert metrics.get(
        "nora_config_reloads_total", file="policy.toml", outcome="refused") == 1
    assert "lists no conversation" in caplog.text
