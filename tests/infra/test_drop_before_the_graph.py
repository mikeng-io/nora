"""The drop of the memory from before the graph: only over rows that a proven backup holds."""

from __future__ import annotations

import importlib
import json
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command

from nora.infra.sql.engine import create_sync_engine
from nora.infra.sql.migrations_runner import alembic_config, run_migrations
from tests.infra.old_tables import BEFORE

DROP = importlib.import_module("nora.infra.sql.migrations.versions.0240_before_the_graph")
SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "back_up_old_tables.sh"
_REMINDER = sa.text("""
    INSERT INTO reminders (id, requester_person_id, platform, conversation_id, conversation_type,
                           text, created_at, due_at, due_tick, state)
    VALUES (gen_random_uuid(), 'ada', 'signal', 'g1', 'group', 'words of old', now(),
            '1970-01-01 00:01:00+00', 1, 'pending')
""")
_COPIES = sa.text("SELECT count(*) FROM row_history WHERE table_name = 'reminders'")


@pytest.fixture
def old(before_the_drop_url: str) -> Iterator[sa.Engine]:
    engine = create_sync_engine(before_the_drop_url)
    yield engine
    engine.dispose()


def _hold(engine: sa.Engine, reminders: int) -> None:
    with engine.begin() as conn:
        for _ in range(reminders):
            conn.execute(_REMINDER)


def _counted(engine: sa.Engine, rows: dict[str, int]) -> None:
    proof = json.dumps({"taken": "2026-12-28T12:00:00Z", "sha256": "ab" * 32, "rows": rows})
    with engine.begin() as conn:
        conn.exec_driver_sql(f"COMMENT ON TABLE alembic_version IS '{proof}'")


def _left(engine: sa.Engine) -> set[str]:
    return set(sa.inspect(engine).get_table_names()) & set(DROP.TABLES)


@pytest.mark.parametrize("counted", [None, {}, {"reminders": 1}],
                         ids=["no-backup", "not-in-it", "rows-since"])
def test_rows_no_backup_holds_stop_it_and_nothing_changed(old, before_the_drop_url, counted):
    _hold(old, 2)
    if counted is not None:
        _counted(old, counted)
    with pytest.raises(RuntimeError, match=r"reminders \(2\).*back_up_old_tables\.sh --out FILE"):
        run_migrations(before_the_drop_url)
    assert _left(old) == set(DROP.TABLES)
    with old.connect() as conn:
        assert conn.scalar(_COPIES) == 2


def test_it_takes_the_tables_their_history_and_the_trigger(old, before_the_drop_url):
    """Fewer rows than the backup counted are rows deleted since, which is no loss."""
    _hold(old, 2)
    _counted(old, {"reminders": 3})
    run_migrations(before_the_drop_url)
    assert not _left(old)
    with old.begin() as conn:
        assert conn.scalar(_COPIES) == 0
        assert not conn.scalars(sa.text(
            "SELECT proname FROM pg_proc WHERE proname LIKE 'extraction%'")).all()
        assert '"reminders": 3' in conn.scalar(
            sa.text("SELECT obj_description('alembic_version'::regclass)"))
        # The three tables that carried the trigger can still be written.
        message = conn.scalar(sa.text("""
            INSERT INTO messages (platform, conversation_id, conversation_type, sender_id,
                                  sender_name, ts, body, is_nora, created_at)
            VALUES ('signal', 'g1', 'group', 'ada', 'Ada', 1, 'hello', 0, '') RETURNING id"""))
        conn.execute(sa.text("UPDATE messages SET body = 'hi', hidden_at = 2 WHERE id = :id"),
                     {"id": message})
        conn.execute(sa.text("INSERT INTO message_edit (message_id, ts, body) "
                             "VALUES (:id, 3, 'hey')"), {"id": message})
        conn.execute(sa.text("INSERT INTO message_delete (message_id, sender_id, ts) "
                             "VALUES (:id, 'ada', 4)"),
                     {"id": message})


def test_a_database_that_never_held_a_row_needs_no_backup(old, before_the_drop_url):
    run_migrations(before_the_drop_url)
    assert not _left(old)


def test_only_the_backup_brings_them_back(clean_pg_url):
    with pytest.raises(RuntimeError, match="only from a backup"):
        command.downgrade(alembic_config(clean_pg_url), BEFORE)


def test_the_command_backs_up_the_tables_that_are_dropped():
    named = re.search(r'^TABLES="([^"]+)"', SCRIPT.read_text(encoding="utf-8"), re.M)
    assert named is not None
    assert named[1].split() == list(DROP.TABLES)


def test_the_command_proves_a_backup_that_the_migration_takes(
    old, before_the_drop_url, pg_admin, tmp_path,
):
    _hold(old, 2)
    backup = tmp_path / "before.dump"
    done = subprocess.run(  # noqa: S603 -- the script of this repository
        ["bash", str(SCRIPT), "--out", str(backup), "--container", pg_admin.container_id,
         "--database", old.url.database],
        capture_output=True, text=True, timeout=180, check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert f"PROVED {backup}" in done.stdout and backup.stat().st_size
    run_migrations(before_the_drop_url)
    assert not _left(old)
