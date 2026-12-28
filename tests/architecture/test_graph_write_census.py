"""Every direct write of a graph table is in the census, and a new one says why it is there.

`running` is Nora at work, `job` a one-time job or repair, `eval` the eval harness. A site may
leave the list; a new or grown one brings a written `reason` in the same change, which a
reviewer sees. The triggers in the file are named for the reader only: nothing here checks them.
"""

from __future__ import annotations

import ast
import json
import os
from collections import Counter
from pathlib import Path

import pytest

from nora.infra.sql.schema import METADATA
from tests.architecture.graph_reader_scan import _TABLES
from tests.architecture.graph_reader_sources import first_landing, git, reader_source_modules
from tests.architecture.graph_writer_scan import GRAPH_TABLES, UNDECIDED, Write, scan_writes
from tests.architecture.test_graph_query_reader_allowlist import _require_equal, _resolve_commit

_ROOT = Path(__file__).resolve().parents[2]
_CENSUS = Path(__file__).with_name("graph_write_census.json")


def _writes(entries: list[dict]) -> Counter[Write]:
    found: Counter[Write] = Counter()
    for entry in entries:
        for table, count in entry["tables"].items():
            write = Write(entry["module"], entry["symbol"], entry["action"], table)
            assert write not in found and type(count) is int and count > 0, entry
            found[write] = count
    return found


def _entries(raw: str) -> list[dict]:
    return json.loads(raw)["writes"]


def _base_entries(ref: str) -> list[dict]:
    revision, path = _resolve_commit(ref), str(_CENSUS.relative_to(_ROOT))
    held = git(_ROOT, "show", f"{revision}:{path}")
    if held.returncode == 0:
        return _entries(held.stdout)
    assert first_landing(revision, (path,), root=_ROOT), f"{ref} has no graph write census"
    return _entries(_CENSUS.read_text())


def _unexplained(entries: list[dict], base: list[dict]) -> list[dict]:
    """The entries that write more than the base's did, without a reason given for it now."""
    prior = _writes(base)
    given = {(old["module"], old["symbol"], old["action"]): old.get("reason") for old in base}
    return [
        entry for entry in entries
        if _writes([entry]) - prior and (
            not (entry.get("reason") or "").strip()
            or entry["reason"] == given.get((entry["module"], entry["symbol"], entry["action"])))
    ]


def test_every_direct_graph_write_is_in_the_census():
    modules = {name: tree for name, (_, tree) in reader_source_modules(_ROOT).items()}
    entries = _entries(_CENSUS.read_text())
    _require_equal(scan_writes(modules), _writes(entries))
    if ref := os.environ.get("NORA_GRAPH_QUERY_BASE_REF"):
        assert not _unexplained(entries, _base_entries(ref))


def test_each_census_entry_says_what_runs_it_and_why_it_is_undecided():
    for entry in _entries(_CENSUS.read_text()):
        assert entry["class"] in {"running", "job", "eval"}, entry
        assert UNDECIDED not in entry["tables"] or entry["note"].strip(), entry


def test_the_writer_scan_knows_every_table_the_reader_scan_knows():
    assert _TABLES & METADATA.tables.keys() <= GRAPH_TABLES <= METADATA.tables.keys()


_HEAD = """
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from nora.infra.sql import cognitive_graph_schema as graph_schema
from nora.infra.sql.cognitive_graph_schema import CLAIM, CLAIM as HELD, EDGE
from nora.infra.sql.schema import METADATA, SETTING_REQUEST
"""


def _planted(body: str, **others: str) -> Counter[Write]:
    sources = {"nora.planted": _HEAD + body,
               **{f"nora.{name}": _HEAD + text for name, text in others.items()}}
    return scan_writes({name: ast.parse(text) for name, text in sources.items()})


@pytest.mark.parametrize(("action", "body"), [
    ("insert", "def write(conn): conn.execute(sa.insert(CLAIM).values(id='x'))"),
    ("insert", "def write(conn, q): conn.execute(pg_insert(HELD).from_select(['id'], q))"),
    ("insert", "def write(conn): conn.execute(CLAIM.insert())"),
    ("update", "def write(conn): conn.execute(sa.update(graph_schema.CLAIM).values(id='x'))"),
    ("delete", "def write(conn): conn.execute(sa.delete(METADATA.tables['claim']))"),
    ("update", "def write(conn):\n    table = CLAIM\n    conn.execute(sa.update(table))"),
    ("delete", "def write(conn):\n    for table, _ in ((CLAIM, 1), (SETTING_REQUEST, 2)):\n"
               "        conn.execute(sa.delete(table))"),
    ("update", "_KINDS = {'claim': (CLAIM, 'content')}\ndef write(conn, kind):\n"
               "    table, column = _KINDS[kind]\n    conn.execute(sa.update(table))"),
    ("insert", "def write(conn): conn.execute(sa.text('INSERT INTO claim (id) VALUES (1)'))"),
    ("update", "def write(conn): conn.exec_driver_sql('update only public.claim c set id = 1')"),
    ("delete", "def write(conn): conn.execute(sa.text('WITH d AS (DELETE FROM \"claim\")'))"),
    ("delete", "def write(conn): conn.execute(sa.text(f'DELETE FROM {CLAIM.name} WHERE true'))"),
    ("insert", "def write(conn): conn.execute(sa.text('INSERT ' + 'INTO claim (id)'))"),
], ids=["insert", "pg-insert-from-select", "table-method", "update-by-module", "delete-by-metadata",
        "table-variable", "table-loop", "table-mapping", "text-insert", "text-update",
        "text-delete-in-cte", "text-with-table-name", "text-in-parts"])
def test_a_new_direct_write_is_outside_the_census(action, body):
    found = _planted(body)
    assert found == Counter({Write("nora.planted", "write", action, "claim"): 1})
    with pytest.raises(AssertionError, match="new"):
        _require_equal(found, Counter())


@pytest.mark.parametrize("call", [
    "_put(conn, CLAIM)", "_put(conn, table=CLAIM)", "elsewhere.Store().put(conn, CLAIM)",
    "_through(conn, CLAIM)",
])
def test_handing_a_table_to_a_helper_that_writes_it_is_a_write(call):
    found = _planted(
        "from nora import elsewhere\n"
        "def _put(conn, table): conn.execute(sa.insert(table))\n"
        "def _through(conn, table): _put(conn, table)\n"
        f"def write(conn): {call}\n"
        "def other(conn): _put(conn, SETTING_REQUEST)",
        elsewhere="class Store:\n    def put(self, conn, table): conn.execute(sa.insert(table))",
    )
    assert found == Counter({Write("nora.planted", "write", "insert", "claim"): 1})


@pytest.mark.parametrize("body", [
    "def write(conn): conn.execute(sa.insert(chosen(conn)))",
    "def write(conn): conn.execute(sa.text(f'INSERT INTO {chosen(conn)} (id)'))",
    "def write(conn): conn.execute(sa.text('INSERT INTO ' + chosen(conn)))",
    "def _put(conn, table): conn.execute(sa.insert(table))\ndef write(conn): _put(conn, chosen())",
])
def test_a_write_whose_table_cannot_be_followed_is_listed_as_undecided(body):
    assert _planted(body) == Counter({Write("nora.planted", "write", "insert", UNDECIDED): 1})


def test_reading_the_graph_for_another_tables_write_is_no_graph_write():
    body = ("def write(conn):\n"
            "    conn.execute(sa.update(SETTING_REQUEST).where(sa.exists(sa.select(CLAIM))))")
    assert not _planted(body)
    assert _planted(body.replace("SETTING_REQUEST", "EDGE"))


def _entry(symbol: str, count: int = 1, reason: str | None = None) -> dict:
    return {"module": "nora.a", "symbol": symbol, "action": "update", "class": "running",
            "tables": {"claim": count}, "reason": reason}


@pytest.mark.parametrize(("entries", "allowed"), [
    ([_entry("one")], True),
    ([_entry("one"), _entry("two", reason="old")], True),
    ([_entry("one"), _entry("three")], False),
    ([_entry("one"), _entry("three", reason=" ")], False),
    ([_entry("one"), _entry("three", reason="A new source.")], True),
    ([_entry("one", 2)], False),
    ([_entry("two", 2, reason="old")], False),
    ([_entry("two", 2, reason="It now ends the link too.")], True),
], ids=["gone", "unchanged", "new", "new-with-blank-reason", "new-with-reason", "grown",
        "grown-on-its-old-reason", "grown-with-reason"])
def test_a_site_may_go_and_a_new_or_grown_one_needs_its_reason(entries, allowed):
    base = [_entry("one"), _entry("two", reason="old")]
    assert bool(_unexplained(entries, base)) is not allowed


def test_a_write_that_is_gone_must_leave_the_census():
    with pytest.raises(AssertionError, match="stale"):
        _require_equal(Counter(), _writes([_entry("one")]))
