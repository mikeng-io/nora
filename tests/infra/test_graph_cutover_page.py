"""The SQL and the comparisons that the graph cutover page gives the operator say what it claims."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command

from nora.infra.sql.cognitive_graph_store import pointer_id
from nora.infra.sql.migrations_runner import alembic_config, sync_url_for
from tests.conftest import _pg_database
from tests.infra.test_full_rooms import _SEED_0168

_PAGE = (Path(__file__).parents[2] / "docs/operations/graph-cutover.md").read_text(encoding="utf-8")

#: A row in every table that gains a column, a pass's own output and a source reading. The
#: message `item:m1` and the intention are `_SEED_0168`'s.
_CHANGED_0168 = """
INSERT INTO registry (id, unit, kind, table_name) VALUES
    ('item:out', 'u', 'item', 'nora_pass_output'), ('aggregate:v', 'u', 'aggregate',
     'intention_verdict'), ('item:h', 'u', 'item', 'source_health');
INSERT INTO nora_pass_output (id, output_kind, content, graph_id, unit)
    VALUES ('out', 'expression', '["Generated words"]', 'item:out', 'u');
INSERT INTO intention_verdict (intention_id, ending, ended_at, form, owed_to, graph_id, unit)
    VALUES ('intention:i1', 'achieved', now(), 'achieve', 'nora', 'aggregate:v', 'u');
INSERT INTO source_health (source, scope, event, outcome, detail, at_ms, graph_id, unit)
    VALUES ('presence', 'c', 'poll', 'ok', '', 1000, 'item:h', 'u');
INSERT INTO presence_event (subject_id, person_id, circle_id, event, episode_ts, at_ts,
                            source_healthy, proof_from_ts, proof_to_ts)
    VALUES ('p', 'p', 'c', 'stay_began', 1, 1, true, 0, 2);
INSERT INTO graph_stimulus (unit, kind, graph_id, eligible_at, source)
    VALUES ('u', 'new_item', 'item:m1', now(), 'messages');
INSERT INTO graph_stimulus_claim (unit, kind, graph_id, occurrence, claimant, pass_id, state,
                                  claimed, settled)
    VALUES ('u', 'new_item', 'item:m1', '', 'wake', 'pass', 'closed', now(), now());
INSERT INTO pending_pass_stimulus (unit, pass_id, proactive, eligible_at)
    VALUES ('u', 'pending', false, now());
INSERT INTO social_perception (network, item_id, person, origin, outcome, at)
    VALUES ('instagram', 'post', 'p', 'poll', 'ok', now());
INSERT INTO managed_operation (operation_id, kind, state) VALUES ('op', 'revoke', 'pending');
INSERT INTO managed_person (person_id) VALUES ('p');
"""


def _sql(name: str) -> str:
    found = re.search(rf"Save this as `{name}`.*?```sql\n(.*?)```", _PAGE, re.DOTALL)
    assert found, name
    return found[1]


def _line(start: str) -> str:
    [line] = [line for line in _PAGE.splitlines() if line.strip().startswith(start)]
    return line.split("#")[0].strip()


def _psql(pg_admin, url: str, sql: str, *options: str) -> str:
    """As `work psql` runs the page's SQL, in the server's own container."""
    run = subprocess.run(  # noqa: S603 — fixed argv, trusted test container
        [shutil.which("docker") or "docker", "exec", "-i", "-e", f"PGPASSWORD={pg_admin.password}",
         pg_admin.container_id, "psql", "-X", "-U", pg_admin.user,
         "-d", url.rsplit("/", 1)[1], *options],
        input=sql, capture_output=True, text=True, check=False,
    )
    assert run.returncode == 0, run.stderr
    return run.stdout


def _shell(line: str, cwd: Path) -> str:
    return subprocess.run(  # noqa: S603 — a line of the page over generated files
        [shutil.which("bash") or "bash", "-euo", "pipefail", "-c", line], cwd=cwd,
        capture_output=True, text=True, check=True, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
    ).stdout


def _execute(url: str, sql: str) -> list:
    engine = sa.create_engine(sync_url_for(url))
    try:
        with engine.begin() as conn:
            result = conn.exec_driver_sql(sql)
            return list(result) if result.returns_rows else []
    finally:
        engine.dispose()


def _columns(url: str) -> set[tuple[str, str]]:
    return {tuple(row) for row in _execute(
        url, "SELECT table_name, column_name FROM information_schema.columns"
             " WHERE table_schema = 'public'")}


@pytest.fixture
def database(pg_admin):
    """An empty database, and a way to take it to a revision."""
    with _pg_database(pg_admin, None) as url:
        yield url, lambda revision: command.upgrade(alembic_config(url), revision)


def test_the_conversion_digest_sees_one_changed_value_and_no_migration(database, pg_admin) -> None:
    url, upgrade = database
    upgrade("0168_document_search")
    _execute(url, _SEED_0168.format(hub=pointer_id("u", "room", "r1")))
    _execute(url, _CHANGED_0168)

    def digest() -> list[str]:
        return _psql(pg_admin, url, _sql("digest.sql"), "-v", "across=head").splitlines()

    old, before = _columns(url), digest()
    upgrade("head")
    after = digest()
    assert after == before

    # Every table that gains a column holds a row, or a new column would go unseen here. The page
    # names the two tables whose columns the migrations replace.
    gained = {table for table, _ in _columns(url) - old} & {table for table, _ in old}
    reshaped = {"source_health", "managed_authority_block"}
    assert gained - reshaped <= {line.split("|")[0] for line in before}
    for change, table in (
        ("UPDATE message_edit SET origin_room = 'signal:elsewhere'", "message_edit"),
        ("UPDATE intention SET owed_to = 'p'", "intention"),
    ):
        _execute(url, f"SET LOCAL nora.row_history = 'off'; {change}")
        now = digest()
        assert [new.split("|")[0] for new, was in zip(now, after, strict=True) if new != was] \
            == [table]
        after = now


#: Production's shape: the renamed graph with its history, both tables the migrations shrink, a
#: source reading, and files named by a message, a document, a held object and deleted stories.
_PRODUCTION_0164 = """
INSERT INTO entity (id, kind, unit, name) VALUES ('e1', 'person', 'u', 'one'),
    ('e2', 'person', 'u', 'two');
INSERT INTO graph_arrival (unit, message_id, revision, room) VALUES ('u', 1, 'r', 'signal:r1');
INSERT INTO participation_window_state (platform, conversation_id, last_window_end_at)
    VALUES ('signal', 'r1', 1);
INSERT INTO managed_authority_block (person_id, scope_kind, scope_id, reason, operation_id)
    VALUES ('p', 'unit', 'u', 'pending', 'op'), ('p', 'unit', 'v', 'pending', 'op');
INSERT INTO source_health (source, event, outcome, at_ms)
    VALUES ('signal', 'transition', 'up', 1000), ('signal', 'transition', 'up', 1000);
INSERT INTO messages (id, platform, conversation_id, conversation_type, sender_id, ts, media_json)
    VALUES (1, 'signal', 'r1', 'group', 'a', 1000,
            '[{"kind": "image", "sha256": "' || repeat('a', 64) || '"}, {"kind": "voice"}]');
INSERT INTO documents (id, platform, conversation_id, created_by)
    VALUES ('00000000-0000-0000-0000-000000000001', 'signal', 'r1', 'p');
INSERT INTO document_revision (document_id, revision, title, spec, text, sha256, media, written_by)
    VALUES ('00000000-0000-0000-0000-000000000001', 1, 't', '{}', 't', repeat('0', 64),
            ARRAY[repeat('b', 64), repeat('c', 64)], 'p');
INSERT INTO media_objects (sha256, source, created_at_ms)
    VALUES (repeat('d', 64), 'generated', 1), (repeat('e', 64), 'social', 1),
           (repeat('f', 64), 'sent', 1);
INSERT INTO blob_tombstone (sha256, kind, reason, deleted_at)
    VALUES (repeat('f', 64), 'story_frame', 'embedded', now());
"""


def test_the_page_finds_a_lost_row_and_a_missing_file(database, pg_admin, tmp_path) -> None:
    url, upgrade = database

    def save(name: str) -> None:
        for script in ("rows", "files"):
            lines = _psql(pg_admin, url, _sql(f"{script}.sql"), "-q").splitlines(keepends=True)
            (tmp_path / f"{script}-{name}.txt").write_text("".join(sorted(lines)))

    upgrade("0164_resource_registry")
    _execute(url, _PRODUCTION_0164)
    save("production")
    upgrade("head")
    save("result")
    rows = _line("join -t '|'")
    counted = dict(
        line.split("|") for line in (tmp_path / "rows-result.txt").read_text().splitlines())
    assert counted["legacy_entity"] == counted["history of legacy_entity"] == "2"
    assert _shell(rows, tmp_path) == ""
    _execute(url, "DELETE FROM legacy_entity WHERE id = 'e2'; DELETE FROM source_health;"
                  " DELETE FROM row_history WHERE table_name = 'legacy_graph_arrival'")

    # Production lacked `d`'s file; `9` came with the graph, and its file did not.
    (tmp_path / "held.txt").write_text("".join(f"{key * 64}\n" for key in "abc"))
    _execute(url, "INSERT INTO media_objects (sha256, source, created_at_ms)"
                  " VALUES (repeat('9', 64), 'generated', 1)")
    save("result")
    assert _shell(rows, tmp_path) == (
        "history of legacy_graph_arrival|1|0\nlegacy_entity|2|1\nsource_health|2|0\n")
    _shell(_line("comm -23 files-result.txt"), tmp_path)
    missing = (tmp_path / "missing.txt").read_text().split()
    assert missing == ["9" * 64, "d" * 64]
    assert _shell(_line("comm -23 missing.txt"), tmp_path).split() == ["9" * 64]
