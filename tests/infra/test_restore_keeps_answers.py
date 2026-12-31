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


def _read(
    server: PostgresContainer, consent: str = "recognition",
) -> dict[str, tuple[str, str]]:
    engine = sa.create_engine(server.get_connection_url())
    with engine.connect() as conn:
        rows = conn.execute(
            sa.select(PERSON_CONSENT).where(PERSON_CONSENT.c.consent == consent)).all()
    engine.dispose()
    return {row.person_id: (row.state, row.set_by) for row in rows}


@pytest.fixture
def dump(server: PostgresContainer, tmp_path: Path) -> Path:
    """The database as it was: ada and cy said yes, dee said no, and bea had not answered."""
    for name in _databases(server) - {"nora", "postgres", "template0", "template1"}:
        _docker(server, "dropdb", "-U", "nora", "--force", name)
    if "nora" not in _databases(server):
        _docker(server, "createdb", "-U", "nora", "nora")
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


def _docker(server: PostgresContainer, *command: str) -> str:
    done = subprocess.run(  # noqa: S603 — fixed arguments
        ["docker", "exec", server.get_wrapped_container().id, *command],
        check=True, capture_output=True, text=True)
    return done.stdout


def _databases(server: PostgresContainer) -> set[str]:
    return set(_docker(server, "psql", "-U", "nora", "-d", "postgres", "-XAtc",
                       "SELECT datname FROM pg_database").split())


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
    server: PostgresContainer, dump: Path, tmp_path: Path, *more: str, refused: bool | None = False,
    renames: str = "",
) -> str:
    """Run the script; `renames` is shell that runs in place of what `docker` says to them."""
    container, docker = server.get_wrapped_container().id, shutil.which("docker")
    shim = tmp_path / "bin" / "docker"
    shim.parent.mkdir(exist_ok=True)
    away = shim.with_name("away")
    shim.write_text(f"""#!/bin/sh
[ "$1" = ps ] && exec echo {container}
[ -e {away} ] && exit 1
case "$*" in *"RENAME TO nora;"*) {docker} "$@"; {renames.format(away=away) or "exit $?"} ;; esac
exec {docker} "$@"
""")
    shim.chmod(0o755)
    done = subprocess.run(  # noqa: S603 — fixed arguments
        [str(SCRIPT), "production", "--confirm-production", container, "--dump", str(dump),
         *more],
        env={**os.environ, "PATH": f"{shim.parent}:{os.environ['PATH']}"},
        capture_output=True, text=True, check=False)
    assert refused is None or (done.returncode != 0) == refused, done.stderr
    return done.stdout if done.returncode == 0 else done.stderr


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
    _docker(server, "dropdb", "-U", "nora", "--force", "nora")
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
        "nora.infra.sql.migrations.versions.0214_answers_kept_by_a_restore")
    for _ in range(2):  # Where nothing was kept it does nothing.
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            taken_in.upgrade()
    assert sa.inspect(engine).get_table_names().count("person_consent_kept") == 0
    engine.dispose()
    assert _read(server) == {"ada": ("off", "ada"), "bea": ("on", "bea")}


def _social(server: PostgresContainer, **states: str) -> None:
    engine = sa.create_engine(server.get_connection_url())
    with engine.begin() as conn:
        for person, state in states.items():
            conn.execute(sa.insert(PERSON_CONSENT).values(
                person_id=person, consent="social", state=state, set_by=person))
    engine.dispose()


_ONLY_RECOGNITION = (
    "ALTER TABLE person_consent DROP CONSTRAINT ck_person_consent_consent",
    "ALTER TABLE person_consent ADD CONSTRAINT ck_person_consent_consent "
    "CHECK (consent = 'recognition')")


def test_a_social_choice_is_kept_by_a_restore_of_a_dump_that_knows_none(
    server: PostgresContainer, dump: Path, tmp_path: Path,
) -> None:
    _sql(server, *_ONLY_RECOGNITION)
    older = _dumped(server, tmp_path / "older.dump")
    engine = sa.create_engine(server.get_connection_url())
    social = importlib.import_module("nora.infra.sql.migrations.versions.0249_social_choice")

    def migrated() -> None:
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            social.upgrade()

    migrated()
    _social(server, ada="on", bea="off")
    engine.dispose()
    _restore(server, older, tmp_path)
    migrated()  # as the next start does
    engine.dispose()
    assert _read(server, "social") == {"ada": ("on", "ada"), "bea": ("off", "bea")}
    assert _read(server)["dee"] == ("off", "dee")


def test_a_social_choice_waits_with_the_rest_where_the_dump_is_older_than_every_answer(
    server: PostgresContainer, dump: Path, tmp_path: Path,
) -> None:
    _sql(server, "DROP TABLE person_consent")
    older = _dumped(server, tmp_path / "older.dump")
    engine = sa.create_engine(server.get_connection_url())
    PERSON_CONSENT.create(engine)
    _social(server, ada="off")
    engine.dispose()
    _restore(server, older, tmp_path)
    PERSON_CONSENT.create(engine)
    _sql(server, *_ONLY_RECOGNITION)  # what the migrations have made by then
    for name in ("0214_answers_kept_by_a_restore", "0249_social_choice"):
        step = importlib.import_module(f"nora.infra.sql.migrations.versions.{name}")
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            step.upgrade()
    engine.dispose()
    assert _read(server, "social") == {"ada": ("off", "ada")}


@pytest.mark.parametrize("knows", [True, False])
def test_lost_answers_leave_nobodys_social_accounts_read(
    server: PostgresContainer, dump: Path, tmp_path: Path, knows: bool,
) -> None:
    """A no given after the dump is as lost as one to being recognised."""
    if knows:
        _social(server, ada="on", bea="off")
    else:
        _sql(server, *_ONLY_RECOGNITION)
    known = _dumped(server, tmp_path / "known.dump")
    _docker(server, "dropdb", "-U", "nora", "--force", "nora")
    _restore(server, known, tmp_path)
    said = _read(server, "social")
    assert said["ada"] == ("off", "operator") and {state for state, _ in said.values()} == {"off"}
    assert said["bea"] == ("off", "bea" if knows else "operator")
    assert _read(server)["ada"] == ("off", "operator")


def test_a_social_no_of_somebody_the_dump_does_not_know_stops_no_restore(
    server: PostgresContainer, dump: Path, tmp_path: Path,
) -> None:
    """She has a new id when she is registered again, and `members` says nothing of this choice."""
    _sql(server, "INSERT INTO managed_person (person_id) VALUES ('eve')")
    _social(server, eve="off")
    _restore(server, dump, tmp_path)
    assert _read(server, "social") == {"eve": ("off", "eve")}


def test_a_restore_that_fails_changes_nothing_and_the_next_one_keeps_the_no(
    server: PostgresContainer, dump: Path, tmp_path: Path,
) -> None:
    """A cut dump fails only when its rows are read, after its list of contents was."""
    _said(server, ("ada", "off", "2026-12-02T00:00Z"))
    before = _databases(server)
    cut = tmp_path / "cut.dump"
    whole = dump.read_bytes()
    for size in range(len(whole) - 1, 0, -40):  # The least cut that a restore notices.
        cut.write_bytes(whole[:size])
        if "REFUSED" not in (said := _restore(server, cut, tmp_path, refused=None)):
            break
    assert _databases(server) == before and _read(server)["ada"] == ("off", "ada")
    assert "NOT RESTORED: the databases are as they were" in said

    _restore(server, dump, tmp_path)
    assert _read(server)["ada"] == ("off", "ada")
    assert len(_databases(server) - before) == 1, "the replaced one alone is kept beside it"


def test_a_run_that_was_killed_leaves_the_live_database_and_the_next_one_clears_up(
    server: PostgresContainer, dump: Path, tmp_path: Path,
) -> None:
    _said(server, ("ada", "off", "2026-12-02T00:00Z"))
    _docker(server, "createdb", "-U", "nora", "nora_restoring")  # As far as a killed one came.
    _restore(server, dump, tmp_path)
    assert _read(server)["ada"] == ("off", "ada")
    assert "nora_restoring" not in _databases(server)


def test_where_the_live_database_was_left_under_another_name_it_is_not_taken_for_gone(
    server: PostgresContainer, dump: Path, tmp_path: Path,
) -> None:
    _said(server, ("ada", "off", "2026-12-02T00:00Z"))
    aside = "nora_before_restore_20261202000000"
    _docker(server, "psql", "-U", "nora", "-d", "postgres", "-c",
            f"ALTER DATABASE nora RENAME TO {aside}")
    before = _databases(server)
    assert aside in _restore(server, dump, tmp_path, refused=True)
    assert _databases(server) == before


def test_two_older_dumps_in_a_row_keep_the_answers_that_wait(
    server: PostgresContainer, dump: Path, tmp_path: Path,
) -> None:
    _sql(server, "DROP TABLE person_consent")
    older = _dumped(server, tmp_path / "older.dump")
    engine = sa.create_engine(server.get_connection_url())
    PERSON_CONSENT.create(engine)
    engine.dispose()
    _said(server, ("ada", "off", "2026-12-02T00:00Z"))
    _restore(server, older, tmp_path)
    _restore(server, older, tmp_path)
    assert _docker(server, "psql", "-U", "nora", "-d", "nora", "-XAtc",
                   "SELECT person_id, state FROM person_consent_kept").split() == ["ada|off"]
    _restore(server, dump, tmp_path)
    assert _read(server)["ada"] == ("off", "ada"), "and go into the table once a dump has it"


@pytest.mark.parametrize("gone", [False, True])
def test_renames_that_were_made_and_reported_as_failed_are_not_said_to_be_undone(
    server: PostgresContainer, dump: Path, tmp_path: Path, gone: bool,
) -> None:
    """The client reports an error after the server did it, and may not reach it again either."""
    _said(server, ("ada", "off", "2026-12-02T00:00Z"))
    said = _restore(server, dump, tmp_path, refused=gone,
                    renames="touch {away}; exit 1" if gone else "exit 1")
    [aside] = [name for name in _databases(server) if name.startswith("nora_before_restore_")]
    assert "as they were" not in said and aside in said
    assert said.startswith("RESTORED") != gone
    assert _read(server)["ada"] == ("off", "ada")
