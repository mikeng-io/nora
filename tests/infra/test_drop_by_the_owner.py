"""The drop of the memory from before the graph on a host of several agents: the login that owns the
tables is no superuser, the backup is made as the server's own, and Nora takes the history."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import ProgrammingError

from nora.infra.sql.dropped_history import DroppedHistory
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.migrations_runner import run_migrations
from tests.infra.old_tables import BEFORE, up_to_the_drop
from tests.infra.test_audit_log_owner import added, prepared
from tests.infra.test_audit_log_owner import server as server
from tests.infra.test_drop_before_the_graph import DROP, SCRIPT

_LEFT = sa.text("SELECT count(*) FROM pg_tables WHERE tablename = ANY(:gone)")
_COPIES = sa.text("SELECT count(*) FROM row_history WHERE table_name = 'reminders'")


def _back_up(container: str, database: str, out: Path) -> None:
    done = subprocess.run(  # noqa: S603 -- the script of this repository
        ["bash", str(SCRIPT), "--out", str(out), "--container", container, "--database", database],
        capture_output=True, text=True, timeout=180, check=False)
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.parametrize("host", ["new agent", "added agent", "prepared host"])
async def test_the_owner_drops_them_and_the_main_process_takes_the_history(server, tmp_path, host):
    if host == "prepared host":
        login, (database, password, logins) = "nora_owner", prepared(server, at=BEFORE)
    else:
        name = "young" if host == "new agent" else "older"
        login, (database, password, logins) = f"nora_{name}_owner", added(
            server, name, migrate=run_migrations if host == "new agent" else up_to_the_drop)
    owned = server.at(database, login, password)
    superuser = create_sql_engine(server.at(database))
    main, door = create_sql_engine(logins["main"]), create_sql_engine(logins["door"])
    held = 0 if host == "new agent" else 3
    try:
        if held:
            async with superuser.begin() as conn:
                await conn.execute(sa.text(
                    "INSERT INTO reminders (id, requester_person_id, platform, conversation_id, "
                    "conversation_type, text, created_at, due_at, due_tick, state) "
                    "SELECT gen_random_uuid(), 'ada', 'signal', 'g1', 'group', 'words of old', "
                    "now(), '1970-01-01 00:01:00+00', 1, 'pending' FROM generate_series(1, 3)"))
            with pytest.raises(RuntimeError, match=r"reminders \(3\)"):
                run_migrations(owned)
            _back_up(server.postgres.container, database, tmp_path / "before.dump")
            run_migrations(owned)
        async with superuser.connect() as conn:
            assert await conn.scalar(_LEFT, {"gone": list(DROP.TABLES)}) == 0
            assert await conn.scalar(_COPIES) == held
            assert await conn.scalar(sa.text(
                "SELECT pg_get_userbyid(proowner) FROM pg_proc "
                "WHERE proname = 'nora_forget_dropped_history'")) == login
            assert not await conn.scalar(sa.text(
                "SELECT rolsuper FROM pg_roles WHERE rolname = :login"), {"login": login})
        with pytest.raises(ProgrammingError, match="permission denied"):
            await DroppedHistory(door).prune_all()
        assert await DroppedHistory(main).prune_all() == held
        async with superuser.connect() as conn:
            assert await conn.scalar(_COPIES) == 0
    finally:
        for engine in (superuser, main, door):
            await engine.dispose()
