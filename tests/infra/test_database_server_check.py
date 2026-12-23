"""An address that says `sslmode=verify-full` connects only to a server that proves its certificate
and its name, on every kind of connection Nora opens."""

from __future__ import annotations

import asyncio
import traceback
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from testcontainers.postgres import PostgresContainer

from nora.infra.sql.engine import (
    connect_listener,
    create_readonly_sql_engine,
    create_sql_engine,
    listen_dsn,
)
from nora.infra.sql.migrations_runner import alembic_config, current_heads
from scripts.ci_images import image_for_ci
from tests.conftest import PG_IMAGE

PASSWORD = "generated-database-password"  # noqa: S105 — a throwaway container's


def _certificate(name: str, issuer: tuple[x509.Certificate, ec.EllipticCurvePrivateKey] | None):
    """A certificate for `name` and its key: an authority when nobody issues it."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(UTC)
    built = (
        x509.CertificateBuilder().subject_name(subject)
        .issuer_name(issuer[0].subject if issuer else subject)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=issuer is None, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
    )
    return built.sign(issuer[1] if issuer else key, hashes.SHA256()), key


def _pem(certificate: x509.Certificate) -> bytes:
    return certificate.public_bytes(serialization.Encoding.PEM)


@dataclass(frozen=True)
class _Server:
    """One database that takes only encrypted connections, and the two authority files."""

    port: int
    trusted: Path
    unknown: Path

    def url(self, *, host: str = "localhost", query: str = "") -> str:
        return f"postgresql+asyncpg://nora:{PASSWORD}@{host}:{self.port}/nora{query}"


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Server]:
    folder = tmp_path_factory.mktemp("authorities")
    authority = _certificate("Generated Authority", None)
    other, _ = _certificate("Another Authority", None)
    certificate, key = _certificate("localhost", authority)
    (folder / "trusted.pem").write_bytes(_pem(authority[0]))
    (folder / "unknown.pem").write_bytes(_pem(other))
    private = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    container = (
        PostgresContainer(image_for_ci(PG_IMAGE), username="nora", password=PASSWORD,
                          dbname="nora", driver="psycopg")
        .with_env("SERVER_CERTIFICATE", _pem(certificate).decode())
        .with_env("SERVER_KEY", private.decode())
        .with_command(["bash", "-c", (
            'cd /tmp && echo "$SERVER_CERTIFICATE" > server.crt && echo "$SERVER_KEY" > server.key'
            ' && printf "local all all trust\\nhostssl all all all scram-sha-256\\n" > hba.conf'
            " && chown postgres server.* hba.conf && chmod 600 server.key"
            " && exec docker-entrypoint.sh postgres -c ssl=on -c ssl_cert_file=/tmp/server.crt"
            " -c ssl_key_file=/tmp/server.key -c hba_file=/tmp/hba.conf")])
    )
    with container as running:
        yield _Server(port=int(running.get_exposed_port(5432)),
                      trusted=folder / "trusted.pem", unknown=folder / "unknown.pem")


async def _async_engine(engine) -> None:
    try:
        async with engine.connect() as conn:
            assert await conn.scalar(sa.text("SELECT 1")) == 1
    finally:
        await engine.dispose()


async def _read_write(url: str) -> None:
    await _async_engine(create_sql_engine(url))


async def _read_only(url: str) -> None:
    await _async_engine(create_readonly_sql_engine(url))


async def _migration_reads(url: str) -> None:
    await asyncio.to_thread(current_heads, url)


async def _alembic(url: str) -> None:
    await asyncio.to_thread(command.current, alembic_config(url))


async def _listener(url: str) -> None:
    conn = await connect_listener(listen_dsn(url), "generated")
    await conn.close()


every_kind = pytest.mark.parametrize(
    "connect", [_read_write, _read_only, _migration_reads, _alembic, _listener])
Connect = Callable[[str], Awaitable[None]]


async def _refused(connect: Connect, url: str, reason: str) -> None:
    with pytest.raises(Exception, match=reason) as refusal:
        await connect(url)
    told = "".join(traceback.format_exception(refusal.value))
    assert PASSWORD not in told


@every_kind
async def test_a_server_that_proves_itself_connects(connect: Connect, server: _Server):
    await connect(server.url(query=f"?sslmode=verify-full&sslrootcert={server.trusted}"))


async def test_an_address_taken_back_from_an_engine_still_checks_the_server(server: _Server):
    """A snapshot reopens its database from the engine it was given."""
    url = server.url(query=f"?sslmode=verify-full&sslrootcert={server.unknown}")
    for engine in (create_sql_engine(url), create_readonly_sql_engine(url)):
        await _refused(_migration_reads, engine.url.render_as_string(hide_password=False),
                       "certificate verify failed")


@every_kind
async def test_the_systems_authorities_are_used_when_no_file_is_named(
    connect: Connect, server: _Server, monkeypatch,
):
    url = server.url(query="?sslmode=verify-full")
    await _refused(connect, url, "certificate verify failed")
    monkeypatch.setenv("SSL_CERT_FILE", str(server.trusted))
    await connect(url)


@every_kind
async def test_a_server_no_authority_vouches_for_is_refused(connect: Connect, server: _Server):
    await _refused(connect, server.url(
        query=f"?sslmode=verify-full&sslrootcert={server.unknown}"), "certificate verify failed")


@every_kind
async def test_a_server_with_another_name_is_refused(connect: Connect, server: _Server):
    await _refused(
        connect,
        server.url(host="127.0.0.1", query=f"?sslmode=verify-full&sslrootcert={server.trusted}"),
        r"not valid for '127\.0\.0\.1'|does not match host name")


@every_kind
async def test_a_server_without_encryption_is_refused(connect: Connect, server: _Server, pg_admin):
    url = (f"postgresql+asyncpg://{pg_admin.user}:{PASSWORD}@{pg_admin.host}:{pg_admin.port}"
           f"/{pg_admin.maintenance_db}?sslmode=verify-full&sslrootcert={server.trusted}")
    await _refused(connect, url, "rejected SSL upgrade|server does not support SSL")


@every_kind
@pytest.mark.parametrize(("query", "reason"), [
    ("?sslmode=require", "sslmode=verify-full"),
    ("?sslmode=", "sslmode=verify-full"),
    ("?sslmode=disable&sslmode=verify-full", "sslmode=verify-full"),
    ("?sslrootcert=/generated.pem", "sslmode=verify-full"),
    ("?sslmode=verify-full&host=elsewhere", "one server name"),
    ("?ssl=disable", "not ssl="),
    ("?ssl=require", "not ssl="),
    ("?sslmode=verify-full&ssl=disable", "not ssl="),
    ("?%73slmode=disable&%73slrootcert=/generated.pem", "sslmode=verify-full"),
    ("?SSLMODE=verify-full", "sslmode=verify-full"),
    ("?sslmode=verify-full&sslrootcert=", "name one file"),
])
async def test_an_address_that_asks_for_less_is_refused_before_connecting(
    connect: Connect, query: str, reason: str,
):
    await _refused(connect, f"postgresql+asyncpg://nora:{PASSWORD}@localhost:1/nora{query}",
                   reason)
