"""The drop of the memory from before the graph: only over rows that a proven backup holds."""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from sqlalchemy.engine import make_url

from nora.infra.sql.dropped_history import DroppedHistory
from nora.infra.sql.engine import create_sql_engine, create_sync_engine
from nora.infra.sql.migrations_runner import alembic_config, run_migrations
from tests.infra.old_tables import BEFORE
from tests.process_logins import own_logins

DROP = importlib.import_module("nora.infra.sql.migrations.versions.0243_before_the_graph")
SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "back_up_old_tables.sh"
_REMINDER = sa.text("""
    INSERT INTO reminders (id, requester_person_id, platform, conversation_id, conversation_type,
                           text, created_at, due_at, due_tick, state)
    VALUES (gen_random_uuid(), 'ada', 'signal', 'g1', 'group', 'words of old', now(),
            '1970-01-01 00:01:00+00', 1, 'pending')
""")
_COPIES = sa.text("SELECT count(*) FROM row_history WHERE table_name = 'reminders'")
_MESSAGE = sa.text("""
    INSERT INTO messages (platform, conversation_id, conversation_type, sender_id, sender_name, ts,
                          body, is_nora, created_at)
    VALUES ('signal', 'g1', 'group', 'ada', 'Ada', 1, 'hello', 0, '') RETURNING id""")


@pytest.fixture
def old(before_the_drop_url: str) -> Iterator[sa.Engine]:
    engine = create_sync_engine(before_the_drop_url)
    yield engine
    engine.dispose()


def _hold(engine: sa.Engine, reminders: int) -> None:
    with engine.begin() as conn:
        for _ in range(reminders):
            conn.execute(_REMINDER)


def _extracted(engine: sa.Engine) -> int:
    """A message with an extraction, which the old trigger retires once the message changes."""
    with engine.begin() as conn:
        message = conn.scalar(_MESSAGE)
        conn.execute(sa.text(
            "INSERT INTO extraction (id, unit, platform, origin_room, source_ids, context_ids,"
            " snapshot, version, model, state)"
            " VALUES (1, 'u', 'signal', 'g1', ARRAY[:id], '{}', '{}', 1, 'm', 'done')"),
            {"id": message})
    return message


def _counted(engine: sa.Engine, rows: dict[str, int], *, history: int | None = None) -> None:
    """A proof of these rows, and of `history` copies or of all there are."""
    with engine.begin() as conn:
        copies, upto = conn.execute(sa.text(
            "SELECT count(*) FILTER (WHERE table_name = ANY(:gone)), coalesce(max(id), 0) "
            "FROM row_history"), {"gone": list(DROP.TABLES)}).one()
        proof = json.dumps({
            "taken": "2026-12-28T12:00:00Z", "sha256": "ab" * 32, "history_upto": upto,
            "rows": {"row_history": copies if history is None else history, **rows}})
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


def test_history_alone_needs_a_backup_too(old, before_the_drop_url):
    """The tables are empty, and what their rows once said is in the history only."""
    _hold(old, 1)
    with old.begin() as conn:
        conn.execute(sa.text("DELETE FROM reminders"))
    with pytest.raises(RuntimeError, match=r"rows of row_history \(2\)"):
        run_migrations(before_the_drop_url)
    _counted(old, {}, history=1)
    with pytest.raises(RuntimeError, match=r"rows of row_history \(2\)"):
        run_migrations(before_the_drop_url)
    assert _left(old) == set(DROP.TABLES)


def test_after_the_backup_a_retired_or_deleted_row_is_no_loss(old):
    _hold(old, 2)
    message = _extracted(old)
    _counted(old, {"reminders": 2, "extraction": 1})
    with old.begin() as conn:
        conn.execute(sa.text("UPDATE messages SET body = 'hi' WHERE id = :id"), {"id": message})
        conn.execute(sa.text("DELETE FROM reminders"))
        assert conn.scalar(sa.text("SELECT state FROM extraction")) == "retired"
    with old.connect() as conn:
        DROP._refuse_what_no_backup_holds(conn)


@pytest.mark.parametrize("since", [
    "UPDATE reminders SET text = 'new words'",
    "UPDATE reminders SET text = 'new words'; DELETE FROM reminders",
    "INSERT INTO reminders SELECT (r).* FROM (SELECT jsonb_populate_record(t, jsonb_build_object("
    "'id', gen_random_uuid())) r FROM reminders t) one; DELETE FROM reminders",
], ids=["changed", "changed-and-deleted", "added-and-deleted"])
def test_words_written_after_the_backup_stop_it(old, before_the_drop_url, since):
    """The tables hold no more rows than the backup counted; only the history tells."""
    _hold(old, 1)
    _counted(old, {"reminders": 1})
    with old.begin() as conn:
        conn.exec_driver_sql(since)
    with pytest.raises(RuntimeError, match=r"rows of row_history \(2\)"):
        run_migrations(before_the_drop_url)
    assert _left(old) == set(DROP.TABLES)


def test_it_takes_the_tables_and_the_trigger(old, before_the_drop_url):
    """Fewer rows than the backup counted are rows deleted since, which is no loss."""
    _hold(old, 2)
    _counted(old, {"reminders": 3})
    run_migrations(before_the_drop_url)
    assert not _left(old)
    with old.begin() as conn:
        assert not conn.scalars(sa.text(
            "SELECT proname FROM pg_proc WHERE proname LIKE 'extraction%'")).all()
        assert '"reminders": 3' in conn.scalar(
            sa.text("SELECT obj_description('alembic_version'::regclass)"))
        # The three tables that carried the trigger can still be written.
        message = conn.scalar(_MESSAGE)
        conn.execute(sa.text("UPDATE messages SET body = 'hi', hidden_at = 2 WHERE id = :id"),
                     {"id": message})
        conn.execute(sa.text("INSERT INTO message_edit (message_id, ts, body) "
                             "VALUES (:id, 3, 'hey')"), {"id": message})
        conn.execute(sa.text("INSERT INTO message_delete (message_id, sender_id, ts) "
                             "VALUES (:id, 'ada', 4)"),
                     {"id": message})


@contextmanager
def _messages_held(engine: sa.Engine, seconds: float) -> Iterator[None]:
    """Another program reads the messages in one long transaction, as a backup does."""
    held = threading.Event()

    def read() -> None:
        with engine.begin() as conn:
            conn.execute(sa.text("SELECT count(*) FROM messages"))
            held.set()
            time.sleep(seconds)

    reader = threading.Thread(target=read)
    reader.start()
    assert held.wait(10)
    try:
        yield
    finally:
        reader.join()


def test_it_waits_for_the_messages_in_short_tries(old, before_the_drop_url):
    with _messages_held(old, 2.0):
        run_migrations(before_the_drop_url)
    assert not _left(old)


def test_messages_that_stay_held_stop_it_and_nothing_changed(old, monkeypatch):
    monkeypatch.setattr(DROP, "_TRIES", 2)
    monkeypatch.setattr(DROP, "_LOCK_TIMEOUT", "100ms")
    with _messages_held(old, 2.0), pytest.raises(RuntimeError, match="holds the messages"), \
            old.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        DROP._between_the_messages(conn)
    assert _left(old) == set(DROP.TABLES)


def test_a_message_edited_meanwhile_is_no_deadlock(old, before_the_drop_url):
    """The edit has retired its old extraction and is not yet through when the drop begins."""
    message = _extracted(old)
    _counted(old, {"extraction": 1})
    edited = threading.Event()

    def edit() -> None:
        with old.begin() as conn:
            conn.execute(sa.text("UPDATE messages SET body = 'hi' WHERE id = :id"), {"id": message})
            edited.set()
            time.sleep(1.0)
            conn.execute(sa.text("INSERT INTO message_edit (message_id, ts, body) "
                                 "VALUES (:id, 3, 'hi')"), {"id": message})

    editor = threading.Thread(target=edit)
    editor.start()
    assert edited.wait(10)
    run_migrations(before_the_drop_url)
    editor.join()
    assert not _left(old)
    with old.connect() as conn:
        assert conn.scalar(sa.text("SELECT count(*) FROM message_edit")) == 1


async def test_nora_takes_the_history_in_batches_and_goes_on_after_a_stop(
    old, before_the_drop_url,
):
    _hold(old, 5)
    with old.begin() as conn:
        conn.execute(_MESSAGE)
        others = conn.scalar(sa.text("SELECT count(*) FROM row_history")) - 5
    _counted(old, {"reminders": 5})
    run_migrations(before_the_drop_url)
    with own_logins(before_the_drop_url) as logins:
        engine = create_sql_engine(logins["main"])
        try:
            async with engine.begin() as conn:
                assert await conn.scalar(sa.text("SELECT nora_forget_dropped_history(2)")) == 2
            # Here she was stopped. The next start takes the rest, and after that nothing.
            job = DroppedHistory(engine, batch_rows=2, pause_seconds=0)
            assert [await job.prune_all(), await job.prune_all()] == [3, 0]
        finally:
            await engine.dispose()
    with old.connect() as conn:
        assert conn.scalar(_COPIES) == 0
        assert conn.scalar(sa.text("SELECT count(*) FROM row_history")) == others > 0


def test_only_the_main_process_takes_the_history_and_never_all_at_once(old, before_the_drop_url):
    _hold(old, 3)
    _counted(old, {"reminders": 3})
    run_migrations(before_the_drop_url)
    forget = "SELECT nora_forget_dropped_history({})".format
    with own_logins(before_the_drop_url) as logins:
        with old.connect() as conn:
            allowed = {process for process, url in logins.items() if conn.scalar(sa.text(
                "SELECT has_function_privilege(:login, 'nora_forget_dropped_history(integer)', "
                "'EXECUTE')"), {"login": make_url(url).username})}
            assert allowed == {"main"}
            assert not conn.scalar(sa.text(
                "SELECT has_function_privilege('public', "
                "'nora_forget_dropped_history(integer)', 'EXECUTE')"))
        with old.begin() as conn:
            assert [conn.scalar(sa.text(forget(most))) for most in ("NULL", -1, 0)] == [0, 0, 0]
            conn.execute(sa.text(
                "INSERT INTO row_history (table_name, row_key, op, image, recorded_at) "
                "SELECT 'reminders', jsonb_build_object('id', n), 'insert', '{}', now() "
                "FROM generate_series(1, 10000) n"))
            assert [conn.scalar(sa.text(forget(1_000_000))) for _ in range(2)] == [10_000, 3]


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


def _back_up(
    old: sa.Engine, container: str, out: Path, *, path: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 -- the script of this repository
        ["bash", str(SCRIPT), "--out", str(out), "--container", container,
         "--database", old.url.database],
        capture_output=True, text=True, timeout=180, check=False,
        env=os.environ if path is None else {**os.environ, "PATH": path},
    )


def test_a_stop_right_after_the_proof_keeps_the_file_it_names(old, pg_admin, tmp_path):
    """The database has the proof already, and the script has not yet heard so."""
    _hold(old, 1)
    real = shutil.which("docker")
    (tmp_path / "bin").mkdir()
    stopper = tmp_path / "bin" / "docker"
    stopper.write_text(f"""#!/usr/bin/env bash
case "$*" in *psql*) ;; *) exec {real} "$@" ;; esac
asked=$(cat)
{real} "$@" <<< "$asked"
done=$?
case "$asked" in *"COMMENT ON TABLE"*) kill -TERM $PPID ;; esac
exit $done
""")
    stopper.chmod(0o755)
    backup = tmp_path / "before.dump"
    stopped = _back_up(old, pg_admin.container_id, backup,
                       path=f"{stopper.parent}:{os.environ['PATH']}")
    assert stopped.returncode != 0 and "PROVED" not in stopped.stdout
    with old.connect() as conn:
        proof = json.loads(conn.scalar(
            sa.text("SELECT obj_description('alembic_version'::regclass)")))
    assert hashlib.sha256(backup.read_bytes()).hexdigest() == proof["sha256"]


def test_no_restored_copy_stays_when_nobody_reads_the_answer(old, pg_admin, tmp_path):
    """As with `| head -1` or a lost connection: the copy holds everybody's words."""
    backup = tmp_path / "before.dump"
    with subprocess.Popen(  # noqa: S603 -- the script of this repository
        ["bash", str(SCRIPT), "--out", str(backup), "--container", pg_admin.container_id,
         "--database", old.url.database], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    ) as asked:
        asked.stdout.close()
        asked.wait(180)
    found = subprocess.run(  # noqa: S603
        [shutil.which("docker"), "ps", "-aq", "--filter", f"name=nora-old-tables-{asked.pid}$"],
        capture_output=True, text=True, check=True).stdout.split()
    if found:
        subprocess.run([shutil.which("docker"), "rm", "-fv", *found], check=True)  # noqa: S603
    assert not found and backup.exists()


def test_the_command_proves_a_backup_that_the_migration_takes(
    old, before_the_drop_url, pg_admin, tmp_path,
):
    _hold(old, 2)
    backup = tmp_path / "before.dump"
    done = _back_up(old, pg_admin.container_id, backup)
    assert done.returncode == 0, done.stdout + done.stderr
    assert f"PROVED {backup}" in done.stdout and backup.stat().st_size
    run_migrations(before_the_drop_url)
    assert not _left(old)
