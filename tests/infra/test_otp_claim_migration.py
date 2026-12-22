"""0184_otp_claim up and down on rows: a request without its code survives both ways."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.engine import make_url

from nora.infra.sql.migrations_runner import alembic_config, run_migrations

pytestmark = pytest.mark.fresh_database

_BEFORE = "0183_portal_operation"
T0 = datetime(2026, 10, 5, 9, 0, tzinfo=UTC)
CODED, CLAIMED, WAITING, CLOSED = (
    f"0000000{n}-0000-4000-8000-000000000000" for n in (1, 2, 3, 5))


def _challenge(conn: sa.Connection, challenge_id: str, code_hash: str | None) -> None:
    conn.execute(sa.text(
        "INSERT INTO otp_challenge (challenge_id, person_id, purpose, platform, code_hash, "
        "issued_at, expires_at) VALUES (:id, 'generated-person', 'sign_in', 'signal', :hash, "
        ":at, :until)"), {"id": challenge_id, "hash": code_hash, "at": T0,
                          "until": T0 + timedelta(minutes=5)})


def _hashes(conn: sa.Connection) -> dict[str, str | None]:
    return {str(row[0]): row[1] for row in conn.execute(sa.text(
        "SELECT challenge_id, code_hash FROM otp_challenge"))}


def _nullable(conn: sa.Connection) -> bool:
    return conn.execute(sa.text(
        "SELECT is_nullable FROM information_schema.columns "
        "WHERE table_name = 'otp_challenge' AND column_name = 'code_hash'")).scalar_one() == "YES"


def test_a_request_without_its_code_survives_the_migration_down_and_up(clean_pg_url):
    run_migrations(clean_pg_url)
    engine = sa.create_engine(make_url(clean_pg_url).set(drivername="postgresql+psycopg"))
    try:
        with engine.begin() as conn:
            _challenge(conn, CODED, "b" * 64)
            _challenge(conn, CLAIMED, None)
            _challenge(conn, WAITING, None)
            _challenge(conn, CLOSED, None)
            for claimed, code_hash in ((CLAIMED, "c" * 64), (CLOSED, None)):
                conn.execute(sa.text("INSERT INTO otp_claim (challenge_id, code_hash) "
                                     "VALUES (:id, :hash)"), {"id": claimed, "hash": code_hash})
        command.downgrade(alembic_config(clean_pg_url), _BEFORE)
        with engine.connect() as conn:
            assert _hashes(conn) == {CODED: "b" * 64, CLAIMED: "c" * 64, WAITING: "0" * 64,
                                     CLOSED: "0" * 64}
            assert not _nullable(conn)
            assert conn.execute(sa.text("SELECT to_regclass('otp_claim')")).scalar_one() is None
        command.upgrade(alembic_config(clean_pg_url), "head")
        with engine.begin() as conn:
            assert _nullable(conn)
            assert len(_hashes(conn)) == 4
            _challenge(conn, "00000004-0000-4000-8000-000000000000", None)
    finally:
        engine.dispose()
