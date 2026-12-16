"""Upgrade sessions check for a blocking autovacuum before their 750ms lock waits give up."""

import uuid

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url

import nora.infra.sql.migrations_runner as runner
from nora.infra.sql.migrations_runner import _outwaiting_autovacuum, sync_url_for

pytestmark = pytest.mark.fresh_database


def _deadlock_timeout(url: str, settings) -> str:
    engine = sa.create_engine(sync_url_for(url, session_settings=settings))
    try:
        with engine.connect() as conn:
            return conn.scalar(sa.text("SHOW deadlock_timeout"))
    finally:
        engine.dispose()


def test_a_privileged_upgrade_session_checks_sooner_than_its_lock_waits(clean_pg_url):
    settings = _outwaiting_autovacuum(clean_pg_url, {"maintenance_work_mem": "64MB"})
    assert settings == {"maintenance_work_mem": "64MB", "deadlock_timeout": "100ms"}
    assert _deadlock_timeout(clean_pg_url, settings) == "100ms"


def test_a_role_that_may_not_set_it_keeps_the_server_value(clean_pg_url):
    role, password = f"upgrade_{uuid.uuid4().hex[:8]}", uuid.uuid4().hex
    admin = sa.create_engine(sync_url_for(clean_pg_url), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(sa.text(f"CREATE ROLE {role} LOGIN PASSWORD '{password}'"))
        url = make_url(clean_pg_url).set(username=role, password=password)
        limited = url.render_as_string(hide_password=False)
        assert _outwaiting_autovacuum(limited, None) is None
        assert _deadlock_timeout(limited, None) == "1s"
    finally:
        with admin.connect() as conn:
            conn.execute(sa.text(f"DROP ROLE IF EXISTS {role}"))
        admin.dispose()


def test_the_standalone_claim_revocation_step_checks_sooner_too(clean_pg_url, monkeypatch):
    seen = []

    class Stop(Exception):
        pass

    def advance(url, config, target):
        seen.append(make_url(url).query.get("options", ""))
        raise Stop

    monkeypatch.setattr(runner, "_advance_online", advance)
    with pytest.raises(Stop):
        runner.prepare_claim_revocations(clean_pg_url)
    assert seen == ["-c deadlock_timeout=100ms"]
