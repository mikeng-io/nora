"""`nora migrate` brings the schema to head, and with `[store] migrate_at_start = false` a process
only checks it: each one starts on a current or newer schema and refuses one that is behind."""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

import psycopg
import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

import nora.memory as memory
import nora.people as people
from nora.__main__ import build_parser
from nora.analytics.composition import build_rollup, open_rollup
from nora.app import cli
from nora.app.composition import build_dependencies
from nora.config import Config, load
from nora.config.identity import IdentityBackendConfig, ManagedOryConfig
from nora.infra.sql.engine import DatabaseRefusedError, listen_dsn
from nora.infra.sql.migrations_runner import (
    alembic_config,
    current_heads,
    database_use_from_env,
    head_revision,
    refuse_schema_behind,
)
from nora.presence.composition import build_collector, open_collector
from tests.builders import override_config
from tests.process_logins import own_logins

ROOT = Path(__file__).resolve().parents[2]
EARLIER = "0192_group_music"
NEWER = "9999_from_a_newer_build"


@dataclass(frozen=True)
class Process:
    """What a process under test starts from: its config file and its environment."""

    config: Path
    monkeypatch: pytest.MonkeyPatch

    def load(self, **changes: object) -> Config:
        return override_config(load(self.config), {
            "store.data_dir": self.config.parent, "platforms.signal.mode": "direct",
            "platforms.signal.base_url": "http://127.0.0.1:18080",
            "platforms.signal.account": "+85290000100",
            "doctrine.dir": ROOT / "nora" / "doctrine",
            "dreamer.dir": ROOT / "nora" / "prompts" / "reflection", **changes})


class _OpenedError(BaseException):
    """Stops a start right after it opened its database, past what turns failures to words."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine


@asynccontextmanager
async def _nora(process: Process) -> AsyncIterator[AsyncEngine]:
    deps = await build_dependencies(process.load())
    try:
        yield deps.record_store._engine
    finally:
        await deps.background.cancel_all()
        await deps.record_store.aclose()


@asynccontextmanager
async def _presence(process: Process) -> AsyncIterator[AsyncEngine]:
    deps = build_collector(process.load(**{"presence.enabled": True}))
    try:
        yield deps.store._engine
    finally:
        await deps.store.aclose()


@asynccontextmanager
async def _analytics(process: Process) -> AsyncIterator[AsyncEngine]:
    deps = build_rollup(process.load(**{"analytics.enabled": True}))
    try:
        yield deps.engine
    finally:
        await deps.engine.dispose()


def _module(path: str) -> ModuleType:
    name = "started_" + Path(path).parent.name.replace("-", "_")
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@asynccontextmanager
async def _stopped(process: Process, next_step: tuple[object, str],
                   run: Callable[[], Awaitable[object]]) -> AsyncIterator[AsyncEngine]:
    """Run a start until `next_step`, the first call that is given the engine it opened."""
    def opened(engine: AsyncEngine, **_rest: object) -> None:
        raise _OpenedError(engine)

    process.monkeypatch.setattr(*next_step, opened)
    try:
        await run()
    except _OpenedError as stop:
        try:
            yield stop.engine
        finally:
            await stop.engine.dispose()


def _bridge(process: Process, run: Callable[[], Awaitable[object]]):
    return _stopped(process, (memory.wire, "bridge_act_envelope"), run)


def _discord(process: Process):
    process.monkeypatch.setattr(sys, "argv", ["entry.py", "--config", str(process.config)])
    return _bridge(process, lambda: _module("deploy/discord-bridge/entry.py").main())


def _signal(process: Process):
    return _bridge(process, lambda: _module("deploy/signal-bridge/wrapper.py").supervise())


def _telegram(process: Process):
    import os

    entry, env = _module("deploy/telegram-bridge/entry.py"), dict(os.environ)
    return _bridge(process, lambda: entry.run(entry.config_from_env(env), env))


def _managed(process: Process, area: str) -> Config:
    cfg = process.load(**{f"{area}.enabled": True}, **(
        {"presence.managed_circle_ids": ("generated-circle",)} if area == "presence" else {}))
    return cfg.model_copy(update={"identity": IdentityBackendConfig(
        backend="managed", managed=ManagedOryConfig(
            **dict.fromkeys(("kratos_admin_url", "kratos_public_url", "keto_read_url",
                             "keto_write_url"), "http://127.0.0.1:1")))})


def _entered(process: Process, opening: AbstractAsyncContextManager[object]):
    async def run() -> None:
        async with opening:
            pass

    return _stopped(process, (people, "managed_services"), run)


def _managed_presence(process: Process):
    return _entered(process, open_collector(_managed(process, "presence")))


def _managed_analytics(process: Process):
    return _entered(process, open_rollup(_managed(process, "analytics")))


STARTS = [_nora, _presence, _analytics, _managed_presence, _managed_analytics,
          _discord, _signal, _telegram]


@pytest.fixture
def process(example_config_path: Path, tmp_path: Path, monkeypatch) -> Process:
    """One process that migrates nothing, by its config file or, for two bridges, its
    environment; each test sets the database it is pointed at."""
    text = example_config_path.read_text()
    assert "\n[store]\n" in text
    example_config_path.write_text(
        text.replace("\n[store]\n", "\n[store]\nmigrate_at_start = false\n"))
    (tmp_path / "identity.toml").write_text(
        '[persons.miles]\nname = "Miles"\n'
        '[[persons.miles.life360]]\nmember_id = "m_alpha"\ncircle_id = "c_one"\n')
    (tmp_path / "policy.toml").write_text(
        'default = "deny"\n[[conversations]]\nplatform = "signal"\n'
        'id = "g1"\nlabel = "g1"\npersons = "*"\n')
    for name, value in {
        "NORA_STORE_MIGRATE_AT_START": "false", "OMNIROUTE_API_KEY": "generated",
        "LIFE360_AUTH_TOKEN": "generated", "NORA_BRIDGE_ACCOUNT_KEY": "acct-1",
        "NORA_BRIDGE_CORRELATION_KEY": "00" * 32,
        "NORA_BRIDGE_JOURNAL": str(tmp_path / "journal.jsonl"),
        "NORA_BRIDGE_ATTACH_DIR": str(tmp_path / "attachments"),
        "NORA_BRIDGE_INTAKE_URL": "http://127.0.0.1:1",
        "NORA_BRIDGE_INTAKE_CREDENTIAL": "generated", "DISCORD_BOT_TOKEN": "generated",
        "TELEGRAM_BOT_TOKEN": "7000000001:generated", "SIGNAL_ACCOUNT": "+85290000100",
    }.items():
        monkeypatch.setenv(name, value)
    return Process(example_config_path, monkeypatch)


def _run_sql(url: str, *statements: str) -> None:
    with psycopg.connect(listen_dsn(url), autocommit=True) as conn:
        for statement in statements:
            conn.execute(statement)


def _at_revision(url: str, revision: str) -> None:
    with psycopg.connect(listen_dsn(url)) as conn:
        conn.execute("UPDATE alembic_version SET version_num = %s", (revision,))


def _schema(url: str) -> list[tuple[object, ...]]:
    with psycopg.connect(listen_dsn(url)) as conn:
        return conn.execute(
            "SELECT 'column', table_name || '.' || column_name, data_type "
            "FROM information_schema.columns WHERE table_schema = 'public' "
            "UNION ALL SELECT 'index', indexname, indexdef FROM pg_indexes "
            "WHERE schemaname = 'public' "
            "UNION ALL SELECT 'revision', version_num, '' FROM alembic_version "
            "ORDER BY 1, 2, 3").fetchall()


#: Whose login each start has; a process under managed identity has the same.
_LOGIN = {_nora: "main", _presence: "presence", _analytics: "analytics",
          _managed_presence: "presence", _managed_analytics: "analytics",
          _discord: "discord_bridge", _signal: "signal_bridge", _telegram: "telegram_bridge"}


@pytest.fixture
def logins(pg_url: str) -> Iterator[dict[str, str]]:
    """Each process's own login, which reads and writes rows and cannot create a table."""
    with own_logins(pg_url) as made:
        for url in made.values():
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                _run_sql(url, "CREATE TABLE refused (id int)")
        yield made


@pytest.mark.parametrize("revision", [None, NEWER], ids=["current", "ahead"])
@pytest.mark.parametrize("start", STARTS)
async def test_a_process_that_does_not_migrate_starts_on_a_current_or_newer_schema(
    start, revision, process, pg_url, logins, caplog,
):
    if revision:
        _at_revision(pg_url, revision)
    before = _schema(pg_url)
    process.monkeypatch.setenv("DATABASE_URL", logins[_LOGIN[start]])
    with caplog.at_level(logging.WARNING, logger="nora.infra.sql.migrations_runner"):
        async with start(process) as engine, engine.connect() as conn:
            assert await conn.scalar(sa.text("SELECT current_user")) == make_url(
                logins[_LOGIN[start]]).username
    assert (NEWER in caplog.text) is bool(revision)
    assert _schema(pg_url) == before


@pytest.mark.parametrize("start", STARTS)
async def test_a_process_told_nothing_starts_with_its_own_login_on_a_current_schema(
    start, process, pg_url, logins,
):
    process.config.write_text(
        process.config.read_text().replace("migrate_at_start = false\n", ""))
    process.monkeypatch.delenv("NORA_STORE_MIGRATE_AT_START")
    process.monkeypatch.setenv("DATABASE_URL", logins[_LOGIN[start]])
    async with start(process) as engine, engine.connect() as conn:
        assert await conn.scalar(sa.text("SELECT current_user")) != make_url(pg_url).username


@pytest.mark.parametrize("start", STARTS)
async def test_a_process_that_does_not_migrate_refuses_a_schema_that_is_behind(
    start, process, pg_url,
):
    """Its role could migrate, so an unchanged schema shows that the start did not try."""
    _at_revision(pg_url, EARLIER)
    before = _schema(pg_url)
    with pytest.raises(Exception, match=f"{EARLIER}.*{head_revision()}.*run `nora migrate`"):
        async with start(process):
            pass
    assert _schema(pg_url) == before


@pytest.mark.parametrize("tips", [
    (), (EARLIER,), (NEWER, EARLIER), (EARLIER, NEWER), (head_revision(), EARLIER)])
def test_any_tip_this_build_has_passed_makes_the_schema_behind(tips):
    with pytest.raises(DatabaseRefusedError, match="run `nora migrate`"):
        refuse_schema_behind(tips)


@pytest.mark.parametrize("tips", [(NEWER,), (NEWER, head_revision())])
def test_an_unknown_tip_beside_none_that_is_behind_is_newer(tips, caplog):
    refuse_schema_behind(tips)
    assert NEWER in caplog.text


async def test_an_empty_database_is_behind(process, empty_pg_url):
    with pytest.raises(Exception, match=r"no revision.*run `nora migrate`"):
        async with _presence(process):
            pass
    assert current_heads(empty_pg_url) == ()


@pytest.mark.parametrize("start", STARTS)
async def test_a_process_told_nothing_migrates_at_its_start(start, process, empty_pg_url):
    text = process.config.read_text()
    process.config.write_text(text.replace("migrate_at_start = false\n", ""))
    process.monkeypatch.delenv("NORA_STORE_MIGRATE_AT_START")
    async with start(process) as engine:
        assert engine.pool.size() == 5
        async with engine.connect() as conn:
            used = await conn.scalar(sa.text("SELECT pg_backend_pid()"))
        async with engine.connect() as conn:  # and it keeps its connections open
            assert await conn.scalar(
                sa.text("SELECT count(*) FROM pg_stat_activity WHERE pid = :used"), {"used": used})
    assert current_heads(empty_pg_url) == (head_revision(),)


@pytest.mark.parametrize("start", STARTS)
async def test_each_process_closes_its_connections_after_use_when_told(start, process, pg_url):
    text = process.config.read_text()
    process.config.write_text(text.replace("[store]\n", "[store]\nkeep_connections = false\n"))
    process.monkeypatch.setenv("NORA_STORE_KEEP_CONNECTIONS", "false")
    async with start(process) as engine:
        pids = set()
        for _ in range(2):
            async with engine.connect() as conn:
                pids.add(await conn.scalar(sa.text("SELECT pg_backend_pid()")))
        assert len(pids) == 2


async def _migrate(process: Process) -> int:
    args = build_parser().parse_args(["--config", str(process.config), "migrate"])
    return await cli.execute(args)


@pytest.mark.parametrize("start_at", [None, EARLIER, "head"], ids=["empty", "behind", "current"])
async def test_migrate_brings_a_database_to_head(start_at, process, empty_pg_url, capsys):
    if start_at:
        await asyncio.to_thread(command.upgrade, alembic_config(empty_pg_url), start_at)
    assert await _migrate(process) == 0
    assert current_heads(empty_pg_url) == (head_revision(),)
    assert head_revision() in capsys.readouterr().out


async def test_two_migrations_at_once_both_end_well(process, empty_pg_url):
    assert await asyncio.gather(_migrate(process), _migrate(process)) == [0, 0]
    assert current_heads(empty_pg_url) == (head_revision(),)


async def test_a_migration_that_cannot_connect_says_so_without_the_password(process, capsys):
    process.monkeypatch.setenv(
        "DATABASE_URL", "postgresql+asyncpg://nora:generated-secret@127.0.0.1:1/nora")
    assert await _migrate(process) == 1
    told = capsys.readouterr()
    assert "migration failed" in told.err
    assert "generated-secret" not in told.err + told.out


@pytest.mark.parametrize("name", ["NORA_STORE_MIGRATE_AT_START", "NORA_STORE_KEEP_CONNECTIONS"])
def test_a_bridge_refuses_a_setting_that_is_neither_true_nor_false(name):
    assert database_use_from_env({name: ""}) == {"migrate_at_start": True, "keep_connections": True}
    with pytest.raises(SystemExit, match=name):
        database_use_from_env({name: "no"})
