"""A restore never brings back an older answer to being recognised: the real script against a
database server of its own, with `docker ps` alone answered here."""

from __future__ import annotations

import importlib
import os
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from testcontainers.postgres import PostgresContainer

from nora.infra.sql.schema_managed import MANAGED_ALIAS, MANAGED_PERSON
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
        for table in (PERSON_CONSENT, MANAGED_ALIAS, MANAGED_PERSON):
            table.drop(conn, checkfirst=True)
        conn.execute(sa.text("DROP TABLE IF EXISTS person_consent_kept"))
        for table in (MANAGED_PERSON, MANAGED_ALIAS, PERSON_CONSENT):
            table.create(conn)
        conn.execute(sa.text("DROP TABLE IF EXISTS alembic_version"))
        conn.execute(sa.text("CREATE TABLE alembic_version AS SELECT 'generated' AS version_num"))
        conn.execute(sa.insert(MANAGED_PERSON), [
            {"person_id": person} for person in ("ada", "bea", "cy", "dee")])
    engine.dispose()
    _said(server, ("ada", "on", "2026-12-01T00:00Z"), ("cy", "on", "2026-12-01T00:00Z"),
          ("dee", "off", "2026-12-01T00:00Z"))
    return _dumped(server, tmp_path / "nora.dump")


def _dumped(server: PostgresContainer, path: Path) -> Path:
    taken = subprocess.run(  # noqa: S603 — fixed arguments
        ["docker", "exec", server.get_wrapped_container().id, "pg_dump", "-U", "nora", "-Fc",
         "nora"], check=True, capture_output=True)
    path.write_bytes(taken.stdout)
    return path


def _sql(server: PostgresContainer, *statements: str) -> None:
    engine = sa.create_engine(server.get_connection_url())
    with engine.begin() as conn:
        for statement in statements:
            conn.execute(sa.text(statement))
    engine.dispose()


def _restore(
    server: PostgresContainer, dump: Path, tmp_path: Path, *more: str, refused: bool = False,
) -> str:
    container, docker = server.get_wrapped_container().id, shutil.which("docker")
    shim = tmp_path / "bin" / "docker"
    shim.parent.mkdir(exist_ok=True)
    shim.write_text(f'#!/bin/sh\n[ "$1" = ps ] && exec echo {container}\nexec {docker} "$@"\n')
    shim.chmod(0o755)
    done = subprocess.run(  # noqa: S603 — fixed arguments
        [str(SCRIPT), "production", "--confirm-production", container, "--dump", str(dump),
         *more],
        env={**os.environ, "PATH": f"{shim.parent}:{os.environ['PATH']}"},
        capture_output=True, text=True, check=False)
    assert (done.returncode != 0) == refused, done.stderr
    return done.stderr if refused else done.stdout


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


def test_a_no_reaches_every_id_that_the_dump_still_has_as_somebody_else(
    server: PostgresContainer, dump: Path, tmp_path: Path,
) -> None:
    """Linked after the dump: bea to ada, who said no, and cy, who once said yes, to dee."""
    _said(server, ("ada", "off", "2026-12-02T00:00Z"))
    _sql(server, "DELETE FROM managed_person WHERE person_id IN ('bea', 'cy')",
         "INSERT INTO managed_alias (former_person_id, person_id) "
         "VALUES ('bea', 'ada'), ('cy', 'dee')")
    _restore(server, dump, tmp_path)
    assert {person: state for person, (state, _) in _read(server).items()} == {
        "ada": "off", "bea": "off", "cy": "off", "dee": "off"}


def test_a_no_of_somebody_the_dump_does_not_know_is_not_passed_over(
    server: PostgresContainer, dump: Path, tmp_path: Path,
) -> None:
    """Eve joined and said no since: registered anew, she would be somebody who never answered."""
    _sql(server, "INSERT INTO managed_person (person_id) VALUES ('eve')")
    _said(server, ("eve", "off", "2026-12-02T00:00Z"))

    said = _restore(server, dump, tmp_path, refused=True)
    assert 'members = "asked"' in said and "--members-asked" in said
    assert _read(server)["eve"] == ("off", "eve"), "nothing was replaced"

    assert 'keep [media.recognition] members = "asked"' in _restore(
        server, dump, tmp_path, "--members-asked")
    assert _read(server)["eve"] == ("off", "eve")


def test_answers_wait_for_their_table_where_the_dump_is_older_than_it(
    server: PostgresContainer, dump: Path, tmp_path: Path,
) -> None:
    _sql(server, "DROP TABLE person_consent")
    older = _dumped(server, tmp_path / "older.dump")
    engine = sa.create_engine(server.get_connection_url())
    PERSON_CONSENT.create(engine)
    _said(server, ("ada", "off", "2026-12-02T00:00Z"), ("bea", "on", "2026-12-02T00:00Z"))
    engine.dispose()

    assert "are taken in when Nora has migrated" in _restore(server, older, tmp_path)

    engine = sa.create_engine(server.get_connection_url())
    PERSON_CONSENT.create(engine)
    taken_in = importlib.import_module(
        "nora.infra.sql.migrations.versions.0212_answers_kept_by_a_restore")
    for _ in range(2):  # Where nothing was kept it does nothing.
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            taken_in.upgrade()
    assert sa.inspect(engine).get_table_names().count("person_consent_kept") == 0
    engine.dispose()
    assert _read(server) == {"ada": ("off", "ada"), "bea": ("on", "bea")}
