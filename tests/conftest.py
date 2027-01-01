"""Shared fixtures. The record store is PostgreSQL, so a test that touches it runs on a real
one, never on a mock or an in-memory shim that would answer every query the same way. The
server is joined on the first request; a test on `FakeRecordStore` pays nothing for it
(`tests/README.md`, Test PostgreSQL).
"""

from __future__ import annotations

import asyncio
import logging
import socket
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from typing import Any

import boto3
import psycopg
import pytest
from sqlalchemy import event
from testcontainers.core.container import DockerContainer

from scripts.ci_images import image_for_ci
from scripts.ci_shards import NAMED_TEST_FILES
from tests import hang_guard, limits
from tests.infra import postgres_servers
from tests.infra.postgres_servers import PgAdmin, PgServers, copy_database
from tests.isolation_hooks import (
    OBTAIN,
    SANDBOX_LOCK,
    after_import,
    load_template_inputs,
    when_template_needed,
)
from tests.ports import lease_port

pytest_plugins = ["scripts.pytest_gate"]
collect_ignore = sorted(path.removeprefix("tests/") for path in NAMED_TEST_FILES)

_SPAN_EXPORT_THREADS = pytest.StashKey[set[threading.Thread]]()
_PG_SERVERS = pytest.StashKey[PgServers]()


def _span_export_threads() -> set[threading.Thread]:
    return {thread for thread in threading.enumerate()
            if thread.name == "OtelBatchSpanRecordProcessor"}


def pytest_configure(config: pytest.Config) -> None:
    """Name the run's PostgreSQL servers; each starts when a test first needs it."""
    config.pluginmanager.register(hang_guard)
    limits.install()
    config.stash[_PG_SERVERS] = postgres_servers.this_run = PgServers(image_for_ci(PG_IMAGE))


def pytest_unconfigure(config: pytest.Config) -> None:
    config.stash[_PG_SERVERS].close()


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    item.stash[_SPAN_EXPORT_THREADS] = _span_export_threads()
    limits.graph_reads_last()


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown(item: pytest.Item) -> Iterator[None]:
    try:
        yield
    finally:
        before = item.stash[_SPAN_EXPORT_THREADS]
        del item.stash[_SPAN_EXPORT_THREADS]
        faults = []
        if leaked := _span_export_threads() - before:
            threads = ", ".join(sorted(thread.name for thread in leaked))
            faults.append(f"OpenTelemetry span export thread still alive after teardown: {threads}")
        servers = item.config.stash[_PG_SERVERS]
        if servers.guard is not None:
            # The refusal raised too, but the code under test may have handled it.
            faults += servers.guard.take()
        if faults:
            pytest.fail("\n".join(faults))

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

@pytest.fixture(autouse=True)
def _beside_closed_rows(request: pytest.FixtureRequest) -> Iterator[None]:
    """Runs a marked test beside rows that are kept back."""
    marked = request.node.get_closest_marker("beside_closed_rows")
    if marked is None:
        yield
        return
    from tests.infra.nothing_lost import watched

    with watched(request.getfixturevalue("monkeypatch"), marked.args) as what:
        yield
    what.right()
    for reader in marked.args:
        what.met(reader)


@pytest.fixture
def unused_tcp_port() -> int:
    """In place of pytest-asyncio's, whose port anybody can take before the test does."""
    return lease_port()


@pytest.fixture
def unused_tcp_port_factory() -> Callable[[], int]:
    return lease_port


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
    else a start of tracing sets for the process: the propagator, the instrumented libraries and
    the tracer Strands keeps, which would send a later test's spans to a provider shut down here."""
    from opentelemetry import propagate, trace
    from opentelemetry.instrumentation.aiohttp_client import AioHttpClientInstrumentor
    from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
    from opentelemetry.instrumentation.httpx import (
        HTTPX2ClientInstrumentor,
        HTTPXClientInstrumentor,
    )
    from opentelemetry.instrumentation.urllib import URLLibInstrumentor
    from opentelemetry.instrumentation.urllib3 import URLLib3Instrumentor
    from strands.telemetry import tracer

    monkeypatch.setattr(tracer, "_tracer_instance", None)
    providers = []

    def register(provider):
        request.addfinalizer(provider.shutdown)
        providers.append(provider)

    def undo():
        propagate.set_global_textmap(propagator)
        for used in (AsyncPGInstrumentor(), AioHttpClientInstrumentor(),
                     HTTPXClientInstrumentor(), HTTPX2ClientInstrumentor(),
                     URLLibInstrumentor(), URLLib3Instrumentor()):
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

    from evals import backbone_trace

    provider = TracerProvider()
    request.addfinalizer(provider.shutdown)
    monkeypatch.setattr(trace, "get_tracer_provider", lambda: provider)
    monkeypatch.setattr(trace, "set_tracer_provider",
                        lambda candidate: request.addfinalizer(candidate.shutdown))
    monkeypatch.setattr(tracer, "_tracer_instance", None)
    monkeypatch.setattr(backbone_trace, "_prefill_exporter", None)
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


@pytest.fixture(scope="session")
def _pg_servers(pytestconfig: pytest.Config) -> PgServers:
    return pytestconfig.stash[_PG_SERVERS]


# The server fixtures are per module because the choice of server is; the servers and
# their templates live as long as the run.
@pytest.fixture(scope="module")
def _pg_container(request: pytest.FixtureRequest, _pg_servers: PgServers) -> Any:
    from scripts.pytest_gate import TIMING_TESTS

    path = request.path.relative_to(request.config.rootpath).as_posix()
    if request.node.get_closest_marker("own_postgres") or path in TIMING_TESTS:
        return _pg_servers.own()
    return _pg_servers.shared()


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


@pytest.fixture(scope="module")
def pg_admin(_pg_container: Any, _pg_servers: PgServers) -> PgAdmin:
    return _pg_servers.admin(_pg_container)


@pytest.fixture(scope="module")
def pg_template(pg_admin: PgAdmin, _pg_servers: PgServers) -> str:
    """This run's own database with the WHOLE migration chain applied, a
    `CREATE DATABASE ... TEMPLATE` source. A test may read it and never writes to it:
    Postgres refuses to copy a database that has other sessions connected."""
    return _pg_servers.template(pg_admin)


@contextmanager
def _pg_database(pg_admin: PgAdmin, pg_template: str | None) -> Iterator[str]:
    """Own a migrated copy or empty DB, including cleanup when its consumer raises."""
    dbname = pg_admin.database_name()
    with psycopg.connect(pg_admin.dsn(pg_admin.maintenance_db), autocommit=True) as conn:
        if pg_template is None:
            conn.execute(f'CREATE DATABASE "{dbname}"')
        else:
            # Terminate stragglers on the TEMPLATE first: a pooled handle from a
            # previous reader is exactly the kind of thing that lingers.
            conn.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = %s AND pid <> pg_backend_pid()",
                (pg_template,),
            )
            copy_database(conn, dbname, pg_template)
    try:
        yield pg_admin.url(dbname)
    finally:
        with psycopg.connect(
            pg_admin.dsn(pg_admin.maintenance_db), autocommit=True
        ) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)')


@pytest.fixture(scope="module")
def pg_module_url(pg_admin: PgAdmin, pg_template: str) -> Iterator[str]:
    """One migrated database for the module; its consumers own their table reset and
    engine disposal, and `DATABASE_URL` is not exported."""
    with _pg_database(pg_admin, pg_template) as url:
        yield url


@pytest.fixture
async def _pg_engine_scope():
    """Keep pytest's loop alive until dynamic synchronous URL teardown completes."""
    yield asyncio.get_running_loop()


@pytest.fixture
def clean_pg_url(pg_url: str, monkeypatch, _pg_engine_scope) -> Iterator[str]:
    """`pg_url`, closing every engine the test made on the loop that opened it."""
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
        yield pg_url
    finally:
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


@pytest.fixture
def record_pg_url(clean_pg_url: str) -> str:
    """Compatibility name for the record-only callers."""
    return clean_pg_url


@pytest.fixture
def empty_pg_url(pg_admin: PgAdmin, monkeypatch) -> Iterator[str]:
    """A genuinely empty database for bootstrap/migration properties."""
    with _pg_database(pg_admin, None) as url:
        monkeypatch.setenv("DATABASE_URL", url)
        yield url


@pytest.fixture
def before_the_drop_url(empty_pg_url: str) -> str:
    """A database one step before the drop of the oldest tables, over which no way leads back:
    where a test of an earlier migration starts."""
    from tests.infra.old_tables import up_to_the_drop

    up_to_the_drop(empty_pg_url)
    return empty_pg_url


@pytest.fixture
def pg_url(request, pg_admin: PgAdmin, pg_template: str, monkeypatch) -> Iterator[str]:
    """A fresh migrated database, exported as DATABASE_URL."""
    early = request.node.get_closest_marker("before_the_drop") is not None
    with _pg_database(pg_admin, None if early else pg_template) as url:
        if early:
            from tests.infra.old_tables import up_to_the_drop
            up_to_the_drop(url)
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
enabled = true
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


@pytest.fixture(autouse=True)
def no_eval_environment_outlives_its_test(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A run that ends by a failure can leave its environment open. The next test to open one
    retires it, and writes this test's variables back in the middle of its own. So it is retired
    here, before `monkeypatch` puts the variables back."""
    yield
    left = getattr(socket.socket.connect, "_nora_eval_environment", None)
    if left is not None and left._released():
        left._unwind_guard()


@pytest.fixture(autouse=True)
def no_log_handler_outlives_its_test() -> Iterator[None]:
    """A program started inside a test logs to that test's output. Left behind, its handler finds
    that output closed and writes a logging error into the output of whichever test logs next."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)


@pytest.fixture(autouse=True)
def isolate_native_tool_catalogue() -> Iterator[None]:
    """Tests that wire a plugin extend the process-global catalogue; restore it afterwards so
    later tests in the same worker never see tools their registry did not load."""
    import sys

    entries = sys.modules.get("nora.agent.catalog.entries")
    groups = sys.modules.get("nora.agent.catalog.groups")
    saved_tools = dict(entries.NATIVE_TOOLS) if entries is not None else None
    saved_budgets = dict(groups.NATIVE_TOOL_BUDGETS) if groups is not None else None
    yield
    entries = sys.modules.get("nora.agent.catalog.entries")
    groups = sys.modules.get("nora.agent.catalog.groups")
    if entries is not None:
        if saved_tools is None:
            saved_tools = {k: v for k, v in entries.NATIVE_TOOLS.items()
                           if k in entries.CORE_TOOL_NAMES}
        if saved_tools != entries.NATIVE_TOOLS:
            entries.NATIVE_TOOLS.clear()
            entries.NATIVE_TOOLS.update(saved_tools)
    if groups is not None:
        if saved_budgets is None:
            saved_budgets = {k: v for k, v in groups.NATIVE_TOOL_BUDGETS.items()
                             if entries is None or k in entries.CORE_TOOL_NAMES}
        if saved_budgets != groups.NATIVE_TOOL_BUDGETS:
            groups.NATIVE_TOOL_BUDGETS.clear()
            groups.NATIVE_TOOL_BUDGETS.update(saved_budgets)


@pytest.fixture(scope="session", autouse=True)
def no_forgotten_client_is_closed_in_another_test() -> Iterator[None]:
    """OpenAI's library closes a client nobody closed as soon as Python collects it, in whatever
    loop runs then: that of another test, whose log gets the error."""
    with after_import(
            ("openai._base_client",), lambda m: delattr(m.AsyncHttpxClientWrapper, "__del__")):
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
