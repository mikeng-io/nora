"""Disposable pinned Ory services for the tests, each over a PostgreSQL database of its own.

Production keeps them on PostgreSQL too. On SQLite, or in memory, which is the same, one writes at
a time: of two people at once Kratos may refuse one or answer nobody (`tests/README.md`).
"""

from __future__ import annotations

import shutil
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Literal

import aiohttp
import pytest
from sqlalchemy.engine import make_url

from scripts.ci_images import image_for_ci
from tests.conftest import _pg_database
from tests.infra import postgres_servers
from tests.ports import lease_port

KRATOS_IMAGE = image_for_ci(
    "oryd/kratos:v26.2.0"
    "@sha256:2a13bb8d362c7a7ae33bd7c0f5168aee46921f15c916a06346db91c06dc76643"
)

KETO_IMAGE = image_for_ci(
    "oryd/keto:v26.2.0"
    "@sha256:bfdb8b9e283aedbd9e1d005c44eb1bbefd2096b2cb5b5aa0b7360b6e39c178d2"
)

HYDRA_IMAGE = image_for_ci(
    "oryd/hydra:v26.2.0"
    "@sha256:ff67c7fb5f95074fa53374d41151713554960504b340cd3f95b09e65deaea2a9"
)


ORY = Path(__file__).resolve().parents[2] / "deploy/ory"


@dataclass(frozen=True)
class _Service:
    """How one Ory service is migrated and served on its configuration in `deploy/ory`."""

    name: str
    image: str
    migrate: tuple[str, ...]
    serve: tuple[str, ...]
    ready: tuple[int, str]
    ports: tuple[int, ...]
    listen: tuple[str, str]


_KETO = _Service(
    "keto", KETO_IMAGE, ("migrate", "up", "-c", "/etc/keto/keto.dev.yaml", "--yes"),
    ("serve", "-c", "/etc/keto/keto.dev.yaml"), (4466, "/health/ready"), (4466, 4467),
    ("SERVE_READ_HOST", "SERVE_WRITE_HOST"))
_KRATOS = _Service(
    "kratos", KRATOS_IMAGE, ("migrate", "sql", "-e", "--yes"),
    ("serve", "--dev", "-c", "/etc/kratos/kratos.dev.yaml"), (4434, "/admin/health/ready"),
    (4433, 4434), ("SERVE_PUBLIC_HOST", "SERVE_ADMIN_HOST"))
_HYDRA = _Service(
    "hydra", HYDRA_IMAGE, ("migrate", "sql", "up", "-e", "--yes"),
    ("serve", "all", "--dev", "-c", "/etc/hydra/hydra.dev.yaml"), (4445, "/health/ready"),
    (4444, 4445), ("SERVE_PUBLIC_HOST", "SERVE_ADMIN_HOST"))


def _docker(*args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 — fixed docker argv, owned names
        ["docker", *args], check=True, capture_output=True, text=True,
        timeout=timeout,
    )


def pg_tool(command: Literal["dump", "restore"], database: str, archive: Path) -> None:
    """Dump a database of the test server into `archive`, or restore it from there."""
    parsed = make_url(database)
    args = ["docker", "exec", "--interactive", "--env", f"PGPASSWORD={parsed.password}",
            postgres_servers.this_run.shared().container.id, f"pg_{command}",
            "--username", str(parsed.username), "--dbname", str(parsed.database), "--no-owner"]
    args += ["--format=custom"] if command == "dump" else ["--no-acl", "--exit-on-error"]
    with archive.open("wb" if command == "dump" else "rb") as stream:
        subprocess.run(  # noqa: S603 -- exact owned container and generated database
            args, stdin=subprocess.DEVNULL if command == "dump" else stream,
            stdout=stream if command == "dump" else subprocess.PIPE,
            stderr=subprocess.PIPE, check=True, timeout=60)


@dataclass(frozen=True)
class _Running:
    service: _Service
    container: str
    database: str = field(repr=False)

    def url(self, port: int) -> str:
        try:
            out = _docker("port", self.container, f"{port}/tcp").stdout.strip()
        except subprocess.CalledProcessError as error:
            state = _docker("inspect", "-f", "{{json .State}}", self.container).stdout
            said = _docker("logs", "--tail", "20", self.container)
            pytest.fail(f"{self.container} has no port {port}: {error.stderr} {state} "
                        f"{(said.stdout + said.stderr)[-1500:]}")
        return f"http://127.0.0.1:{out.rsplit(':', 1)[-1]}"


@contextmanager
def _started(
    service: _Service, configuration: Path | None = None, *, archive: Path | None = None,
    environment: Mapping[str, str] = MappingProxyType({}), ports: Mapping[int, int] | None = None,
    options: tuple[str, ...] = (),
) -> Iterator[_Running]:
    """One pinned service, started and not yet awaited, on a new database or one from `archive`."""
    name = f"nora-mit-{uuid.uuid4().hex[:10]}-{service.name}"
    mount = ("-v", f"{configuration or ORY / service.name}:/etc/{service.name}:ro")
    _docker("image", "inspect", service.image)
    servers = postgres_servers.this_run
    admin = servers.admin(servers.shared())
    # From container to container: the server's own port is on the host's loopback alone.
    server = _docker("inspect", "-f", "{{.NetworkSettings.Networks.bridge.IPAddress}}",
                     admin.container_id).stdout.strip()
    with _pg_database(admin, None) as database:
        dsn = (f"DSN=postgres://{admin.user}:{admin.password}@{server}:5432/"
               f"{make_url(database).database}?sslmode=disable")
        if archive is None:
            _docker("run", "--pull=never", "--rm", *mount, "-e", dsn,
                    "--entrypoint", service.name, service.image, *service.migrate)
        else:
            pg_tool("restore", database, archive)
        told = {**dict.fromkeys(service.listen, "0.0.0.0"), **environment}
        try:
            _docker("run", "--pull=never", "-d", "--name", name, *options, *mount, "-e", dsn,
                    *(part for item in told.items() for part in ("-e", "=".join(item))),
                    *(part for port in service.ports
                      for part in ("-p", f"127.0.0.1:{(ports or {}).get(port, 0)}:{port}")),
                    service.image, *service.serve)
            yield _Running(service, name, database)
        finally:
            subprocess.run(  # noqa: S603 — exact owned container name, with its unnamed volumes
                ["docker", "rm", "-f", "-v", name], capture_output=True, timeout=60)
            remaining = _docker("ps", "-aq", "--filter", f"name={name}")
            assert not remaining.stdout.split(), f"teardown left {name} behind"


def _wait_ready(*services: _Running, deadline_seconds: float = 90.0) -> None:
    """Wait only for owned service readiness, never to order journey state."""
    started = time.monotonic()
    pending = {}
    for running in services:
        port, path = running.service.ready  # the endpoint the compose healthcheck uses
        pending[running.container] = running.url(port) + path
    while pending:
        for name, url in list(pending.items()):
            try:
                with urllib.request.urlopen(  # noqa: S310 — owned loopback health URLs
                        url, timeout=2) as response:
                    if response.status == 200:
                        pending.pop(name)
            except (OSError, urllib.error.URLError):
                pass
        if not pending:
            return
        if time.monotonic() - started > deadline_seconds:
            logs = {name: _docker("logs", "--tail", "20", name).stdout[-1500:]
                    for name in pending}
            pytest.fail(
                f"Ory containers not ready after {deadline_seconds}s: "
                f"{sorted(pending)}; tails: {logs}"
            )
        time.sleep(0.05)


@dataclass
class _Ory:
    kratos_admin: str
    kratos_public: str
    keto_read: str
    keto_write: str
    containers: tuple[str, str]
    databases: tuple[str, str] = field(repr=False)


@contextmanager
def ory_stack(snapshot: Path | None = None) -> Iterator[_Ory]:
    """Keto and Kratos, new or from what `snapshot_ory` kept in `snapshot`."""
    kept = {} if snapshot is None else {
        service.name: (snapshot / "configuration" / service.name, snapshot / f"{service.name}.dump")
        for service in (_KETO, _KRATOS)}
    configuration, archive = kept.get("keto", (None, None))
    with _started(_KETO, configuration, archive=archive) as keto:
        configuration, archive = kept.get("kratos", (None, None))
        with _started(_KRATOS, configuration, archive=archive) as kratos:
            _wait_ready(keto, kratos)
            yield _Ory(
                kratos_admin=kratos.url(4434), kratos_public=kratos.url(4433),
                keto_read=keto.url(4466), keto_write=keto.url(4467),
                containers=(keto.container, kratos.container),
                databases=(keto.database, kratos.database),
            )


@pytest.fixture
def ory() -> Iterator[_Ory]:
    with ory_stack() as stack:
        yield stack


def snapshot_ory(stack: _Ory, directory: Path) -> None:
    """Stop the services, which stay stopped, and keep their configuration and databases."""
    _docker("stop", *stack.containers)
    for service, database in zip((_KETO, _KRATOS), stack.databases, strict=True):
        shutil.copytree(ORY / service.name, directory / "configuration" / service.name)
        archive = directory / f"{service.name}.dump"
        archive.touch(mode=0o600)
        pg_tool("dump", database, archive)


@contextmanager
def keto_service() -> Iterator[tuple[str, str]]:
    """Keto alone, for what needs its tuples and no Kratos. Yields (read_url, write_url)."""
    with _started(_KETO) as keto:
        _wait_ready(keto)
        yield keto.url(4466), keto.url(4467)


@pytest.fixture
def keto() -> Iterator[tuple[str, str]]:
    with keto_service() as urls:
        yield urls


@pytest.fixture(scope="module")
def keto_module() -> Iterator[tuple[str, str]]:
    with keto_service() as urls:
        yield urls


@dataclass
class _Kratos:
    admin_url: str
    public_url: str
    container: str


@contextmanager
def kratos_service(
    config_dir: Path | None = None, environment: Mapping[str, str] = MappingProxyType({}),
) -> Iterator[_Kratos]:
    """Kratos alone, optionally on a configuration directory of the test's own (leaving
    `deploy/ory/` untouched), and with settings from the environment as an installation gives
    them."""
    # A provider's stand-in runs in the test process, on the host.
    with _started(_KRATOS, config_dir, environment=environment,
                  options=("--add-host", "host.docker.internal:host-gateway")) as kratos:
        _wait_ready(kratos)
        yield _Kratos(admin_url=kratos.url(4434), public_url=kratos.url(4433),
                      container=kratos.container)


@dataclass
class _Hydra:
    admin_url: str
    public_url: str
    container: str


@contextmanager
def hydra_service(told: Mapping[str, str] | None = None) -> Iterator[_Hydra]:
    """Hydra with the committed development config. Its issuer must be the URL a client reaches,
    so the public port is chosen before it starts. `told` is what a release tells it of its own
    address and the portal's, where a test plays both hosts."""
    public_port = lease_port()
    public_url = f"http://127.0.0.1:{public_port}"
    environment = {
        "URLS_SELF_ISSUER": public_url,
        "WEBFINGER_OIDC_DISCOVERY_CLIENT_REGISTRATION_URL": f"{public_url}/oauth2/register",
        **(told or {})}
    with _started(_HYDRA, environment=environment, ports={4444: public_port}) as hydra:
        _wait_ready(hydra)
        yield _Hydra(admin_url=hydra.url(4445), public_url=public_url, container=hydra.container)


async def made_inactive(http: aiohttp.ClientSession, admin_url: str, external_id: str) -> None:
    """Leave somebody's identity as a release that suspended people at Kratos left it."""
    at = f"{admin_url}/admin/identities"
    async with http.get(f"{at}/by/external/{external_id}") as read:
        identity = (await read.json())["id"]
    change = [{"op": "replace", "path": "/state", "value": "inactive"}]
    async with http.patch(f"{at}/{identity}", json=change) as changed:
        assert (await changed.json())["state"] == "inactive"
