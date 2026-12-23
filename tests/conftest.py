"""Shared fixtures.

The record store is PostgreSQL, so DB-touching tests run against a
REAL Postgres in a testcontainer — never a mock, never an in-memory shim that
would answer every query the same way (CLAUDE.md). Each requesting xdist worker
shares one container; ordinary `clean_pg_url` callers reuse a module database,
restoring its migrated baseline between cases. Dedicated `pg_url` callers keep
fresh clones; `pg_module_url` also supports existing explicit module owners.

The container starts lazily on the first `pg_url` request, so the pure-unit
majority of the suite (which uses `FakeRecordStore`) pays nothing for it.
"""

from __future__ import annotations

import asyncio
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

import boto3
import psycopg
import pytest
from sqlalchemy import event
from testcontainers.core.container import DockerContainer
from testcontainers.postgres import PostgresContainer
from testcontainers.redis import RedisContainer

from scripts.ci_images import image_for_ci
from scripts.ci_shards import NAMED_TEST_FILES
from tests.infra.pg_baseline import PgBaseline
from tests.isolation_hooks import (
    OBTAIN,
    SANDBOX_LOCK,
    after_import,
    load_template_inputs,
    when_template_needed,
)

pytest_plugins = ["scripts.pytest_gate"]
collect_ignore = sorted(path.removeprefix("tests/") for path in NAMED_TEST_FILES)

_SPAN_EXPORT_THREADS = pytest.StashKey[set[threading.Thread]]()


def _span_export_threads() -> set[threading.Thread]:
    return {thread for thread in threading.enumerate()
            if thread.name == "OtelBatchSpanRecordProcessor"}


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    item.stash[_SPAN_EXPORT_THREADS] = _span_export_threads()


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown(item: pytest.Item) -> Iterator[None]:
    try:
        yield
    finally:
        before = item.stash[_SPAN_EXPORT_THREADS]
        del item.stash[_SPAN_EXPORT_THREADS]
        leaked = _span_export_threads() - before
        if leaked:
            threads = ", ".join(sorted(thread.name for thread in leaked))
            pytest.fail(f"OpenTelemetry span export thread still alive after teardown: {threads}")

# The deployment's Postgres image, read from `deploy/postgres/image` — the one
# place the digest-pinned reference is stated. `docker-compose.yml`'s `db`
# service names the same literal and
# `tests/architecture/test_postgres_image_is_pinned.py` is what proves they
# agree; `test_the_test_container_tracks_the_deployment` still checks the
# MAJOR. A test container on a different major version than production makes
# `tests/infra/test_schema_parity.py` — the gate every migration passes
# through — validate against a version other than the one it guards, and makes
# `scripts/gen_pg_baseline.py` generate its oracle there too.
#
# The image is Debian/glibc, not Alpine/musl: the two sort `en_US.utf8`
# DIFFERENTLY, so collation-dependent indexes built under one give silently
# wrong range scans when read under the other.
#
# The test container tracking the deployment is also what makes the `vector`
# extension available here at all: `postgres:18-alpine` does not carry it, so
# every migration touching a vector column would fail in CI while working in
# production.
PG_IMAGE = (
    Path(__file__).resolve().parents[1] / "deploy/postgres/image"
).read_text(encoding="utf-8").strip()

@pytest.fixture
def doctrine_store():
    from tests.doctrine_helpers import build_test_doctrine_store

    return build_test_doctrine_store()


@pytest.fixture
def example_config_path(tmp_path: Path) -> Path:
    """R-B: a test's config file is a copy of `config.example.toml` in
    `tmp_path`. Take THIS when the test edits the TOML before loading it
    (`tests/test_config.py`'s probes, the tomllib-and-rewrite fixtures); take
    `example_config` when it only needs the loaded `Config`. The template is
    the contract `nora/config.py` is written against, so a test that loads it
    tests the code — a test that loaded the deployment's `config.toml` would
    test the operator's choices, and go red when they changed. Only a test
    whose SUBJECT is the deployment reads the real file; those are pinned in
    `tests/architecture/test_config_comes_from_the_template.py`."""
    from tests.builders import copy_example_config

    return copy_example_config(tmp_path)


@pytest.fixture
def example_config(example_config_path: Path, monkeypatch):
    """`example_config_path`, loaded through the production loader. The load
    is fail-closed on the LLM key exactly as the daemon's startup is
    (`nora/config.py`: «refusing to start»), so a placeholder is set here —
    nothing loading the template reaches a provider. A test asserting the
    refusal itself takes `example_config_path` and clears the variable."""
    from nora.config import load as load_config

    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    return load_config(example_config_path)


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def registered_trace_providers(monkeypatch, request):
    """Capture providers at registration and shut them down even on assertion failure, with all
    else a start of tracing sets for the process: the propagator and the instrumented libraries."""
    from opentelemetry import propagate, trace
    from opentelemetry.instrumentation.aiohttp_client import AioHttpClientInstrumentor
    from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
    from opentelemetry.instrumentation.redis import RedisInstrumentor

    providers = []

    def register(provider):
        request.addfinalizer(provider.shutdown)
        providers.append(provider)

    def undo():
        propagate.set_global_textmap(propagator)
        for used in (AsyncPGInstrumentor(), RedisInstrumentor(), AioHttpClientInstrumentor()):
            if used.is_instrumented_by_opentelemetry:
                used.uninstrument()

    propagator = propagate.get_global_textmap()
    request.addfinalizer(undo)
    monkeypatch.setattr(trace, "set_tracer_provider", register)
    return providers


@pytest.fixture
def local_tracer(request):
    from opentelemetry.sdk.trace import TracerProvider

    provider = TracerProvider()
    request.addfinalizer(provider.shutdown)
    return provider.get_tracer("test")


@pytest.fixture
def local_eval_tracer_provider(monkeypatch, request):
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from strands.telemetry import tracer

    from evals import backbone

    provider = TracerProvider()
    request.addfinalizer(provider.shutdown)
    monkeypatch.setattr(trace, "get_tracer_provider", lambda: provider)
    monkeypatch.setattr(trace, "set_tracer_provider",
                        lambda candidate: request.addfinalizer(candidate.shutdown))
    monkeypatch.setattr(tracer, "_tracer_instance", None)
    monkeypatch.setattr(backbone, "_prefill_exporter", None)
    return provider


@pytest.fixture
def exported_spans(monkeypatch) -> Iterator[Any]:
    """Every span `nora.obs.tracing.span` opens during this test, as EXPORTED
    spans — names, attributes, parents and TRACE IDS.

    Trace ids are the point. A rootless span IS a trace, so «is this one trace
    or three» is a question only the exported ids can answer; asserting that a
    helper was called cannot see the defect at all.

    **It is built with `build_sampler()` — production's own rule.** A test
    provider that sampled everything would export spans the deployment drops,
    so every assertion about «what reaches the collector» would be reading a
    provider no deployment has: the silent-match failure, inside the instrument
    that exists to find silent matches. R-76's ingest half is invisible without
    this, and so is the proof that the tag turn survives it.

    **It patches `get_tracer` rather than installing a global
    `TracerProvider`**, and that is not a style preference.
    `trace.set_tracer_provider` is ONE-SHOT per process — a second call is
    ignored with a warning — so a provider-based fixture silently hands every
    file after the first the FIRST file's exporter, and a provider that has been
    shut down exports nothing at all for the rest of the run. Patching the
    lookup keeps the capture local to one test and leaves the global provider
    untouched.
    """
    from opentelemetry.sdk.trace import TracerProvider as _TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    from nora.obs import tracing as _tracing

    exporter = InMemorySpanExporter()
    provider = _TracerProvider(sampler=_tracing.build_sampler())
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(_tracing.trace, "get_tracer", provider.get_tracer)
    try:
        yield exporter
    finally:
        provider.shutdown()


@dataclass(frozen=True)
class _PgAdmin:
    host: str
    port: int
    user: str
    password: str
    maintenance_db: str
    container_id: str

    def dsn(self, dbname: str) -> str:
        return (
            f"host={self.host} port={self.port} user={self.user} "
            f"password={self.password} dbname={dbname}"
        )


@pytest.fixture(scope="session")
def _pg_container() -> Iterator[PostgresContainer]:
    container = (
        PostgresContainer(image_for_ci(PG_IMAGE), driver="psycopg")
        .with_tmpfs_mount("/var/lib/postgresql", "size=2g")
        .with_command([
            "postgres", "-c", "fsync=off", "-c", "synchronous_commit=off",
            "-c", "full_page_writes=off", "-c", "max_wal_size=128MB",
        ])
    )
    with container as pg:
        yield pg


# MUST track docker-compose.yml's rustfs image (the same reason PG_IMAGE
# tracks its `db` image, above).
RUSTFS_IMAGE = "rustfs/rustfs:1.0.0-rc.1"
# Test-only credentials for an ephemeral, throwaway container — never the
# real deployment's RUSTFS_ROOT_USER/PASSWORD, which this fixture never reads.
RUSTFS_TEST_USER = "contract-test-root"
RUSTFS_TEST_PASSWORD = "contract-test-password"  # noqa: S105 — a throwaway test credential


def _wait_until_rustfs_is_serving(host: str, port: int) -> None:
    """The same readiness signal `docker-compose.yml`'s own healthcheck
    settled for: ANY HTTP response means the process is up, because RustFS's
    IAM subsystem answers every route — health path included — with an
    unsigned 403 until it finishes initializing (that healthcheck's own
    comment). A connection-level failure means "not
    listening yet" and is retried; an HTTP error status is still "up"."""
    deadline = time.monotonic() + 30
    url = f"http://{host}:{port}/"
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(url, timeout=2)
            return
        except urllib.error.HTTPError:
            return
        except OSError:
            time.sleep(0.5)
    raise TimeoutError(f"rustfs did not start serving on {url} within 30s")


@pytest.fixture(scope="session")
def rustfs_container() -> Iterator[DockerContainer]:
    """A REAL `rustfs/rustfs` container, not a mock or a MinIO stand-in — the
    same "make the fake behave like the real server" posture this file
    already takes for Postgres. Starts lazily, on the first test that asks
    for it (or for `rustfs_client` below), exactly like `pg_url` above."""
    container = (
        DockerContainer(image_for_ci(RUSTFS_IMAGE))
        .with_env("RUSTFS_ROOT_USER", RUSTFS_TEST_USER)
        .with_env("RUSTFS_ROOT_PASSWORD", RUSTFS_TEST_PASSWORD)
        .with_exposed_ports(9000)
    )
    with container as c:
        _wait_until_rustfs_is_serving(
            c.get_container_host_ip(), int(c.get_exposed_port(9000))
        )
        yield c


@pytest.fixture(scope="session")
def rustfs_client(rustfs_container: DockerContainer) -> Any:
    """A `boto3` S3 client against the session's `rustfs_container` — the same
    client shape `nora.app.composition_media._build_blob_store` constructs, so a
    test using this fixture is exercising the real wire protocol, not an
    approximation of it."""
    return boto3.client(
        "s3",
        endpoint_url=f"http://{rustfs_container.get_container_host_ip()}:"
                     f"{rustfs_container.get_exposed_port(9000)}",
        aws_access_key_id=RUSTFS_TEST_USER,
        aws_secret_access_key=RUSTFS_TEST_PASSWORD,
    )


@pytest.fixture(scope="session")
def pg_admin(_pg_container: PostgresContainer) -> _PgAdmin:
    return _PgAdmin(
        host=_pg_container.get_container_host_ip(),
        port=int(_pg_container.get_exposed_port(5432)),
        user=_pg_container.username,
        password=_pg_container.password,
        maintenance_db=_pg_container.dbname,
        container_id=_pg_container.get_wrapped_container().id,
    )


def _async_url(admin: _PgAdmin, dbname: str) -> str:
    return (
        f"postgresql+asyncpg://{admin.user}:{admin.password}"
        f"@{admin.host}:{admin.port}/{dbname}"
    )


@pytest.fixture(scope="session")
def pg_template(pg_admin: _PgAdmin) -> str:
    """One database with the WHOLE migration chain applied, built once per
    session and used as a `CREATE DATABASE ... TEMPLATE` source.

    Cloning avoids replaying the migration chain, but still writes database
    blocks and WAL; dropping a clone forces a checkpoint. Ordinary callers
    therefore use clean_pg_url's module clone and complete baseline reset.

    Session-scoped on purpose. It is never written to — Postgres refuses to
    copy a template with other sessions connected, and the only connection it
    ever has is the one that migrates it here.
    """
    dbname = "t_template_" + uuid.uuid4().hex
    with psycopg.connect(pg_admin.dsn(pg_admin.maintenance_db), autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{dbname}"')
    from nora.infra.sql.migrations_runner import run_migrations

    run_migrations(_async_url(pg_admin, dbname))
    return dbname


@contextmanager
def _pg_database(pg_admin: _PgAdmin, pg_template: str | None) -> Iterator[str]:
    """Own a migrated clone or empty DB, including cleanup when its consumer raises."""
    dbname = "t_" + uuid.uuid4().hex
    with psycopg.connect(pg_admin.dsn(pg_admin.maintenance_db), autocommit=True) as conn:
        # Terminate stragglers on the TEMPLATE first: Postgres refuses to copy a
        # database that has any other session connected, and a pooled handle
        # from a previous clone is exactly the kind of thing that lingers.
        if pg_template is None:
            conn.execute(f'CREATE DATABASE "{dbname}"')
        else:
            conn.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = %s AND pid <> pg_backend_pid()",
                (pg_template,),
            )
            conn.execute(f'CREATE DATABASE "{dbname}" TEMPLATE "{pg_template}"')
    url = _async_url(pg_admin, dbname)
    try:
        yield url
    finally:
        with psycopg.connect(
            pg_admin.dsn(pg_admin.maintenance_db), autocommit=True
        ) as conn:
            conn.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = %s AND pid <> pg_backend_pid()",
                (dbname,),
            )
            conn.execute(f'DROP DATABASE IF EXISTS "{dbname}"')


@pytest.fixture(scope="module")
def pg_module_url(pg_admin: _PgAdmin, pg_template: str) -> Iterator[str]:
    """Opt-in module database; consumers own their table reset and engine disposal.

    Raw ownership only; clean_pg_url adds DATABASE_URL export and baseline reset.
    Deliberate schema changes and migration/bootstrap properties stay dedicated.
    """
    with _pg_database(pg_admin, pg_template) as url:
        yield url


@pytest.fixture(scope="session")
def _pg_baseline(pg_admin: _PgAdmin, pg_template: str) -> PgBaseline:
    with psycopg.connect(pg_admin.dsn(pg_template)) as conn:
        return PgBaseline.capture(conn)


@pytest.fixture
async def _pg_engine_scope():
    """Keep pytest's loop alive until dynamic synchronous URL teardown completes."""
    yield asyncio.get_running_loop()


@pytest.fixture
def clean_pg_url(request, pg_admin: _PgAdmin, monkeypatch, _pg_engine_scope) -> Iterator[str]:
    """Real committed module DB, reset after all dependent engines/tasks close.

    A named fresh_database case changes schema or database-level state, so owns
    a dedicated clone. Other cases share only their module/worker's database.
    """
    if request.node.get_closest_marker("fresh_database"):
        yield request.getfixturevalue("pg_url")
        return
    url = request.getfixturevalue("pg_module_url")
    baseline = request.getfixturevalue("_pg_baseline")
    monkeypatch.setenv("DATABASE_URL", url)
    from nora.infra.sql import engine as engine_module

    create = engine_module.create_async_engine
    owned = []

    def create_owned(*args, **kwargs):
        engine = create(*args, **kwargs)
        state = {"engine": engine, "loop": None, "closed": False}

        def connected(connection):
            state.update(loop=asyncio.get_running_loop(), closed=False)

        def disposed(sync_engine):
            state["closed"] = True

        event.listen(engine.sync_engine, "engine_connect", connected)
        event.listen(engine.sync_engine, "engine_disposed", disposed)
        owned.append((state, connected, disposed))
        return engine

    # Keep real engines/commits, but own even partially constructed graphs.
    monkeypatch.setattr(engine_module, "create_async_engine", create_owned)
    try:
        yield url
    finally:
        try:
            for state, connected, disposed in reversed(owned):
                engine = state["engine"]
                if not state["closed"]:
                    loop = state["loop"]
                    if loop is None:
                        engine.sync_engine.dispose()  # never connected
                    elif loop.is_closed() or loop.is_running():
                        raise RuntimeError("Close test-owned engines before their event loop ends")
                    else:
                        loop.run_until_complete(engine.dispose())
                event.remove(engine.sync_engine, "engine_connect", connected)
                event.remove(engine.sync_engine, "engine_disposed", disposed)
            with psycopg.connect(pg_admin.dsn(url.rsplit('/', 1)[1])) as conn:
                truncated = baseline.reset(conn)
            from scripts.pytest_cost import cost

            receipt = cost(request.config)
            receipt["ordinary_resets"] += 1
            receipt["truncated_tables"] += truncated
        except Exception as exc:
            request.session.shouldstop = f"Module DB reset unavailable: {exc}"
            raise RuntimeError(request.session.shouldstop) from exc


@pytest.fixture
def record_pg_url(clean_pg_url: str) -> str:
    """Compatibility name for the record-only callers; use the complete reset."""
    return clean_pg_url


@pytest.fixture
def empty_pg_url(pg_admin: _PgAdmin, monkeypatch) -> Iterator[str]:
    """A genuinely empty database for bootstrap/migration properties."""
    with _pg_database(pg_admin, None) as url:
        monkeypatch.setenv("DATABASE_URL", url)
        yield url


@pytest.fixture
def pg_url(pg_admin: _PgAdmin, pg_template: str, monkeypatch) -> Iterator[str]:
    """Dedicated migrated database for schema/non-row-state test properties."""
    with _pg_database(pg_admin, pg_template) as url:
        monkeypatch.setenv("DATABASE_URL", url)
        yield url


@pytest.fixture
def no_build_stamp():
    """Force `nora/version.json` ABSENT for the duration of a test.

    `scripts/build-image.sh` writes that file into the working tree, and it is
    gitignored — so once anyone runs a real build it stays there silently, and
    every test that assumed "a source checkout has no stamp" quietly starts
    exercising the STAMPED path while claiming to prove the unstamped one. Any
    test asserting unstamped behaviour takes this rather than trusting the
    machine's mood.
    """
    stamp = Path(__file__).resolve().parents[1] / "nora" / "version.json"
    # RENAMED aside, not read-into-memory-and-deleted. The file is gitignored,
    # so if the process is SIGKILLed between the delete and the restore, git
    # cannot bring it back and the next build silently ships unstamped. A
    # sibling rename survives process death — the file is still there to move
    # back by hand.
    parked = stamp.with_suffix(".json.parked-by-test")
    moved = stamp.exists()
    if moved:
        stamp.replace(parked)
    try:
        yield stamp
    finally:
        if moved:
            parked.replace(stamp)


#: A deployment-shaped config for tests that COMPOSE A SUBJECT.
#:
#: `nora/subject/obtain.py` points every subject at `config.evaluation.toml`,
#: which is gitignored and written ONLY by `python -m evals`. So on a fresh
#: clone, in CI, or in a new worktree the file does not exist and every such
#: test dies with `FileNotFoundError`. Where it DOES exist, those tests would
#: compose whatever a previous run left behind, from whatever deployment that
#: run pointed at, with no freshness check — the staleness `materialise()`'s
#: own docstring says must never happen.
#:
#: NOT a second composition path. It is the SAME generator, fed a STATED
#: deployment instead of a discovered one — which is what a fixture is. A test
#: run always uses public stated inputs; the live eval CLI explicitly materialises
#: the requested deployment separately.
_STATED_DEPLOYMENT = """\
identity_file = "identity.toml"
policy_file = "policy.toml"
[llm]
model = "nora"
base_url = "http://llm.generated:11434/v1"
reasoning_effort = "none"
timeout_seconds = 360
temperature = 0.7
max_tokens = 2000
[llm.limits]
turns = 20
total_tokens = 1024000
output_tokens = 12000
[doctrine]
dir = "nora/doctrine"
language_hint = "yue-Hant-HK"
reload = "mtime"
strict = true
[engagement]
policy = "trigger_text"
[engagement.trigger]
enabled = false
text = "nora"
min_interval_seconds = 5
[platforms.signal]
account = "generated-signal-account"
base_url = "http://signal-bridge.generated:18090"
[dreamer]
model = "nora-reflection"
reasoning_effort = "low"
[store]
data_dir = "/generated/data"
max_per_conversation = 100
context_window = 50
prune_enabled = false
"""


@pytest.fixture(autouse=True)
def eval_host_lock_is_this_test_s(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """An eval test takes its own locks and reads and writes only its own eval state."""
    def isolate_lock(locks: ModuleType) -> None:
        monkeypatch.setattr(locks, "EVAL_LOCK_DIR", tmp_path)

    monkeypatch.setenv("NORA_EVAL_EXCHANGES", str(tmp_path / "eval-evidence"))
    monkeypatch.setenv("NORA_EVAL_STATE_DIR", str(tmp_path / "eval-state"))
    for name in ("NORA_EVAL_EMBEDDER_URL", "NORA_EVAL_MAX_CONCURRENT", "NORA_EVAL_SUBJECT_CONFIG"):
        monkeypatch.delenv(name, raising=False)
    with after_import((SANDBOX_LOCK,), isolate_lock):
        yield


@pytest.fixture(scope="session", autouse=True)
def isolated_evaluation_template(request: pytest.FixtureRequest) -> Iterator[None]:
    with when_template_needed(lambda: request.getfixturevalue("evaluation_config")):
        yield


@pytest.fixture(scope="session")
def evaluation_config(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """Public stated input, generated once in each requesting pytest worker."""
    root = Path(__file__).resolve().parents[1]
    target = tmp_path_factory.mktemp("evaluation") / "config.evaluation.toml"
    example = root / "config.example.toml"
    target.write_text(
        load_template_inputs().build(example.read_text(encoding="utf-8"), _STATED_DEPLOYMENT),
        encoding="utf-8",
    )
    with (
        pytest.MonkeyPatch.context() as patch,
        after_import((OBTAIN,), lambda module: patch.setattr(module, "_TEMPLATE", target)),
    ):
        yield target


# The platform-bridge durable handoff's other half: a REAL Redis for the
# consumer-group/dedupe Lua the queue contract is built on. Session-scoped like
# `_pg_container`; each test flushes the keyspace so orderings never leak.
@pytest.fixture(scope="session")
def _redis_container() -> Iterator[RedisContainer]:
    with RedisContainer(image_for_ci("redis:7.4-alpine")) as r:
        yield r


@pytest.fixture
async def redis_client(_redis_container: RedisContainer):
    import redis.asyncio as aioredis

    client = aioredis.Redis(
        host=_redis_container.get_container_host_ip(),
        port=int(_redis_container.get_exposed_port(6379)),
    )
    await client.flushall()
    yield client
    await client.aclose()
