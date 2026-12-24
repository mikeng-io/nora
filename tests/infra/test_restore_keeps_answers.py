"""A restore never brings back an older answer to being recognised: the real script against a
database server of its own, with `docker ps` alone answered here."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from testcontainers.postgres import PostgresContainer

from nora.infra.sql.schema_managed import MANAGED_PERSON
from nora.infra.sql.schema_recognition import PERSON_CONSENT
from scripts.ci_images import image_for_ci
from tests.conftest import PG_IMAGE

SCRIPT = Path(__file__).parents[2] / "scripts" / "restore_database.sh"


@pytest.fixture(scope="module")
def server() -> Iterator[PostgresContainer]:
    with PostgresContainer(image_for_ci(PG_IMAGE), username="nora", password="generated",  # noqa: S106 — a throwaway container's
                           dbname="nora", driver="psycopg") as running:
        yield running


def _said(server: PostgresContainer, *rows: tuple[str, str, str]) -> None:
    engine = sa.create_engine(server.get_connection_url())
    with engine.begin() as conn:
        for person, state, at in rows:
            conn.execute(sa.delete(PERSON_CONSENT).where(PERSON_CONSENT.c.person_id == person))
            conn.execute(sa.insert(PERSON_CONSENT).values(
                person_id=person, consent="recognition", state=state, set_by=person, set_at=at))
    engine.dispose()


def _read(server: PostgresContainer) -> dict[str, tuple[str, str]]:
    engine = sa.create_engine(server.get_connection_url())
    with engine.connect() as conn:
        rows = conn.execute(sa.select(PERSON_CONSENT)).all()
    engine.dispose()
    return {row.person_id: (row.state, row.set_by) for row in rows}


@pytest.fixture
def dump(server: PostgresContainer, tmp_path: Path) -> Path:
    """The database as it was: ada and cy said yes, dee said no, and bea had not answered."""
    engine = sa.create_engine(server.get_connection_url())
    with engine.begin() as conn:
        for table in (PERSON_CONSENT, MANAGED_PERSON):
            table.drop(conn, checkfirst=True)
            table.create(conn)
        conn.execute(sa.text("DROP TABLE IF EXISTS alembic_version"))
        conn.execute(sa.text("CREATE TABLE alembic_version AS SELECT 'generated' AS version_num"))
        conn.execute(sa.insert(MANAGED_PERSON), [
            {"person_id": person} for person in ("ada", "bea", "cy", "dee")])
    engine.dispose()
    _said(server, ("ada", "on", "2026-12-01T00:00Z"), ("cy", "on", "2026-12-01T00:00Z"),
          ("dee", "off", "2026-12-01T00:00Z"))
    taken = subprocess.run(  # noqa: S603 — fixed arguments
        ["docker", "exec", server.get_wrapped_container().id, "pg_dump", "-U", "nora", "-Fc",
         "nora"], check=True, capture_output=True)
    path = tmp_path / "nora.dump"
    path.write_bytes(taken.stdout)
    return path


def _restore(server: PostgresContainer, dump: Path, tmp_path: Path) -> str:
    container, docker = server.get_wrapped_container().id, shutil.which("docker")
    shim = tmp_path / "bin" / "docker"
    shim.parent.mkdir()
    shim.write_text(f'#!/bin/sh\n[ "$1" = ps ] && exec echo {container}\nexec {docker} "$@"\n')
    shim.chmod(0o755)
    done = subprocess.run(  # noqa: S603 — fixed arguments
        [str(SCRIPT), "production", "--confirm-production", container, "--dump", str(dump)],
        env={**os.environ, "PATH": f"{shim.parent}:{os.environ['PATH']}"},
        capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_a_no_said_after_the_dump_stands_and_so_does_a_later_yes(
    server: PostgresContainer, dump: Path, tmp_path: Path,
) -> None:
    _said(server, ("ada", "off", "2026-12-02T00:00Z"), ("bea", "off", "2026-12-02T00:00Z"),
          ("dee", "on", "2026-12-02T00:00Z"))
    _restore(server, dump, tmp_path)
    assert _read(server) == {"ada": ("off", "ada"), "bea": ("off", "bea"), "cy": ("on", "cy"),
                             "dee": ("on", "dee")}


def test_where_the_replaced_database_is_gone_nobody_is_taken_for_a_yes(
    server: PostgresContainer, dump: Path, tmp_path: Path,
) -> None:
    subprocess.run(  # noqa: S603 — fixed arguments
        ["docker", "exec", server.get_wrapped_container().id, "dropdb", "-U", "nora", "--force",
         "nora"], check=True)
    assert "nobody is recognised until they turn it on" in _restore(server, dump, tmp_path)
    assert _read(server) == {"ada": ("off", "operator"), "bea": ("off", "operator"),
                             "cy": ("off", "operator"), "dee": ("off", "dee")}
