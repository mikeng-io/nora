"""The SQL and the comparisons that the graph cutover page gives the operator say what it claims."""

from __future__ import annotations

import json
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
INSERT INTO presence_fixes (circle_id, person_id, ts, lat, lng, wire_state, recorded_at)
    VALUES ('c', 'p', 1, 0, 0, 'fresh', 1);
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
INSERT INTO resource_channel_observation (guild_id, channel_id, name, retired, registered)
    VALUES ('guild', 'channel', 'generated', false, true);
"""


def _sql(name: str) -> str:
    found = re.search(rf"Save this as `{name}`.*?```sql\n(.*?)```", _PAGE, re.DOTALL)
    assert found, name
    return found[1]


def _block(holds: str) -> str:
    """The one shell block of the page that holds these words, with its brackets and exit code."""
    [block] = [b for b in re.findall(r"```bash\n(.*?)```", _PAGE, re.DOTALL) if holds in b]
    return block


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


def _run_block(block: str, cwd: Path, before: str = "") -> str:
    """What the operator's own shell prints for a block. The shell must outlive it."""
    run = subprocess.run(  # noqa: S603 — a block of the page over generated data
        [shutil.which("bash") or "bash", "-c", f"{before}\n{block}\necho still here"], cwd=cwd,
        capture_output=True, text=True, check=True, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
    )
    said, _, end = run.stdout.rpartition("still here")
    assert end == "\n", run.stderr
    return said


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


def _lookups(node: dict, hashed: set[str], repeated: bool = False) -> list[dict]:
    """The reads a plan makes once for each row of another table, not counting a hashed list."""
    if node.get("Parent Relationship") == "SubPlan":
        repeated = node["Subplan Name"] not in hashed
    found = [node] if repeated and "Relation Name" in node else []
    for child in node.get("Plans", ()):
        inner = node["Node Type"] == "Nested Loop" and child["Parent Relationship"] == "Inner"
        found += _lookups(child, hashed, repeated or inner)
    return found


def _plans(pg_admin, url: str, script: str) -> dict[str, dict]:
    """The plan of each statement a script of the page runs, with every index it could use."""
    sql = _sql(script)
    setup = re.split(r"\n(?=SELECT|WITH)", sql)[0]
    # `\\gexec` runs each statement that a query prints. Print them instead.
    printed = _psql(pg_admin, url, sql.replace("\\gexec", ";"), "-q", "-0", "-v", "across=head")
    statements = [line for line in printed.split("\0") if line.startswith("SELECT")]
    if not sql.rstrip().endswith("\\gexec"):
        statements.append("SELECT" + sql.rsplit("\nSELECT", 1)[1].rstrip().rstrip(";"))
    # Little memory, so that a list too long to hash on the real copy isn't hashed here either.
    planned = _psql(pg_admin, url, "\n".join((
        setup, "SET enable_seqscan = off; SET work_mem = '64kB';",
        *(f"EXPLAIN (FORMAT JSON) {statement};" for statement in statements),
    )), "-q", "-0")
    return {
        statement: json.loads(plan)[0]["Plan"]
        for statement, plan in zip(statements, planned.rstrip("\0").split("\0"), strict=True)
    }


#: Enough rows in one unit and one room that only a key finds one of them cheaply, and too many
#: registrations for the hash table that `_plans` allows: the plans are then a big copy's.
_MANY_0168 = """
SET LOCAL session_replication_role = replica;
INSERT INTO registry (id, unit, kind, table_name)
    SELECT 'item:h' || n, 'u', 'item', 'source_health' FROM generate_series(1, 5000) n;
INSERT INTO messages (platform, conversation_id, conversation_type, sender_id, ts, graph_id, unit)
    SELECT 'signal', 'r1', 'group', 'a', n, 'item:m' || n, 'u' FROM generate_series(1, 5000) n;
INSERT INTO media_item (message_id, sha256, media_type, graph_id, unit)
    SELECT id, 'x', 'image/png', 'item:i' || id, 'u' FROM messages;
INSERT INTO graph_exchange (unit, graph_id, platform, conversation_id, text, first_ts, first_id,
                            last_ts, last_id, members)
    SELECT 'u', 'aggregate:x' || id, 'signal', 'r1', 't', ts, id, ts, id, '{}' FROM messages;
INSERT INTO registry (id, unit, kind, table_name)
    SELECT graph_id, unit, 'item', 'messages' FROM messages
    UNION ALL SELECT graph_id, unit, 'item', 'media_item' FROM media_item
    UNION ALL SELECT graph_id, unit, 'aggregate', 'graph_exchange' FROM graph_exchange;
"""


def test_no_script_reads_more_than_one_key_for_each_row(database, pg_admin) -> None:
    """The real copy has ten million history rows and three million registrations."""
    url, upgrade = database
    upgrade("0168_document_search")
    _execute(url, _MANY_0168)
    for revision in ("0168_document_search", "head"):
        upgrade(revision)
        _psql(pg_admin, url, "ANALYZE")
        looked_up = set()
        for script in ("digest.sql", "rows.sql", "files.sql"):
            for statement, plan in _plans(pg_admin, url, script).items():
                hashed = set(re.findall(r"hashed (SubPlan \d+)", json.dumps(plan)))
                for node in _lookups(plan, hashed):
                    by = node.get("Index Cond", "")
                    assert re.search(r"\b(graph_)?id = ", by), (
                        revision, script, statement[:60], node["Relation Name"], by)
                    looked_up.add(node["Relation Name"])
        assert looked_up == {"registry", "messages", "media_item", "graph_exchange"}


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
INSERT INTO reminders (id, requester_person_id, platform, conversation_id, conversation_type, text,
                       created_at, due_at, due_tick, state, payload)
    SELECT gen_random_uuid(), 'p', 'signal', 'r1', 'group', 't', to_timestamp(0), to_timestamp(60),
           1, state, jsonb_build_object('media', repeat(key, 64))
      FROM (VALUES ('pending', '1'), ('done', '2')) r(state, key);
INSERT INTO compute_jobs (id, backend_job_id, task, platform, conversation_id, conversation_type,
                          requester_person_id, kind, state, payload)
    SELECT gen_random_uuid(), 'j', 't', 'signal', 'r1', 'group', 'p', 'generate', state,
           jsonb_build_object('image', repeat(key, 64))
      FROM (VALUES ('firing', '3'), ('failed', '4')) j(state, key);
INSERT INTO media_objects (sha256, source, created_at_ms)
    VALUES (repeat('d', 64), 'generated', 1), (repeat('e', 64), 'social', 1),
           (repeat('f', 64), 'sent', 1);
INSERT INTO blob_tombstone (sha256, kind, reason, deleted_at)
    VALUES (repeat('f', 64), 'story_frame', 'embedded', now());
"""


def test_the_page_finds_a_lost_row_and_a_missing_file(database, pg_admin, tmp_path) -> None:
    production, _ = database
    for script in ("rows", "files", "digest"):
        (tmp_path / f"{script}.sql").write_text(_sql(f"{script}.sql"))
    block = _block("files-production.txt")

    with _pg_database(pg_admin, None) as result:
        for url in (production, result):
            command.upgrade(alembic_config(url), "0164_resource_registry")
            _execute(url, _PRODUCTION_0164)
        command.upgrade(alembic_config(result), "head")
        # `work` reaches the test's server, and storage is the list in `stored.txt`.
        stand_ins = f"""
            work() {{ local name; case $3 in production) name={production.rsplit("/", 1)[1]};;
                result) name={result.rsplit("/", 1)[1]};; esac
              '{shutil.which("docker")}' exec -i -e PGUSER='{pg_admin.user}' \
                -e PGPASSWORD='{pg_admin.password}' '{pg_admin.container_id}' \
                psql -d "$name" "${{@:4}}"; }}
            docker() {{ cat stored.txt; }}
            BUCKET=generated"""

        # Production already lacked `d`'s file.
        (tmp_path / "stored.txt").write_text("".join(f"{key * 64}\n" for key in "cba31"))
        said = _run_block(block, tmp_path, stand_ins)
        assert said.endswith("exit 0\n"), said
        assert (tmp_path / "missing.txt").read_text().split() == ["d" * 64]
        named = (tmp_path / "files-production.txt").read_text().split()
        assert named == [key * 64 for key in "13abcd"]
        counted = dict(
            line.split("|") for line in (tmp_path / "rows-result.txt").read_text().splitlines())
        assert counted["legacy_entity"] == counted["history of legacy_entity"] == "2"

        # `9` came with the graph, and its file did not.
        _execute(result, "DELETE FROM legacy_entity WHERE id = 'e2'; DELETE FROM source_health;"
                         " DELETE FROM row_history WHERE table_name = 'legacy_graph_arrival'")
        _execute(result, "INSERT INTO media_objects (sha256, source, created_at_ms)"
                         " VALUES (repeat('9', 64), 'generated', 1)")
        said = _run_block(block, tmp_path, stand_ins)
        assert said.endswith(
            "history of legacy_graph_arrival|1|0\nlegacy_entity|2|1\nsource_health|2|0\n"
            f"{'9' * 64}\nexit 1\n"), said


def test_a_failed_block_says_so_and_leaves_the_operators_shell(tmp_path) -> None:
    """Every block of the two stages that load or change a database is guarded in the same way."""
    stages = _PAGE.split("## Convert the finished copy")[1].split("7. **Install.**")[0]
    blocks = [b for b in re.findall(r"```bash\n(.*?)```", stages, re.DOTALL)
              if re.search(r"\b(work|to_head|catch_up|statistics|docker run) ", b)]
    definitions = [b for b in blocks if "\nwork() {" in b]
    assert len(definitions) == 1 and "set -e" not in definitions[0]
    assert "docker run -d" not in definitions[0], "sourcing it again must not make the server again"
    # Only the first command fails, so a block that went on past it would end well.
    fails = ("rm -f failed; once() { [ -e failed ] || { touch failed; false; }; }; "
             + "".join(f"{name}() {{ once; }}; " for name in (
                 "docker", *re.findall(r"^(\w+)\(\) \{", definitions[0], re.MULTILINE))))
    for block in blocks:
        if block in definitions or "finished -XAt -c 'SELECT count(*), count(DISTINCT" in block:
            continue
        said = _run_block(block, tmp_path, fails)
        assert re.search(r"^exit [1-9]\d*$", said, re.MULTILINE), (block, said)
