"""Check the graph reader scan against synthetic SQL boundaries."""

import ast
import json
from collections import Counter
from pathlib import Path

import pytest

from tests.architecture.graph_reader_composed_guards import (
    JOURNEY_ROWS,
    pass_through_is_closed,
    production_modules,
)
from tests.architecture.graph_reader_scan import (
    Site,
    _guarded_builders,
    _scan,
    _scan_modules,
    _statement_dependencies,
    _summaries,
)
from tests.architecture.graph_reader_sources import _reader_modules
from tests.architecture.graph_revocation_capture import prove_revocation_capture
from tests.architecture.test_graph_query_reader_allowlist import (
    _current_module,
    _metadata_structural,
    _require_equal,
    _require_shrink,
)

_ROOT = Path(__file__).resolve().parents[2]


def test_reader_scope_includes_imported_script_packages_and_their_dependencies():
    sources = {
        "evals.entry": "from scripts.cognition_loop import state",
        "scripts.cognition_loop.state": "from .. import tool",
        "scripts.cognition_loop.extra": "",
        "scripts.tool": "",
        "scripts.unused": "",
    }
    assert set(_reader_modules(sources)) == sources.keys() - {"scripts.unused"}


def test_literal_python_module_launch_makes_its_reads_part_of_the_census():
    sources = {
        "evals.entry": "",
        "scripts.diagnostic": """
from sqlalchemy import select
from nora.infra.sql.schema import MESSAGES
from scripts import helpers

def diagnose():
    return select(MESSAGES.c.body)
""",
        "scripts.helpers": "",
    }
    previous = _scan_modules(_reader_modules(sources))
    assert not previous
    sources["evals.entry"] = """
import subprocess
import sys
argv = [sys.executable, "-s", "-m", "scripts.diagnostic"]
subprocess.run(argv, check=True)
"""
    modules = _reader_modules(sources)
    observed = _scan_modules(modules)
    with pytest.raises(AssertionError):
        _require_equal(observed, previous)
    assert set(modules) == set(sources)
    assert {(site.module, site.symbol) for site in observed} == {("scripts.diagnostic", "diagnose")}


def test_graph_reader_controls():
    source = """
from nora.infra.sql.schema import MESSAGES as ITEM
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE
import sqlalchemy as sa

def direct():
    return sa.select(CLAIM.c.id)

def joined():
    c = CLAIM.alias("candidate")
    return sa.select(c.c.id).join(EDGE, c.c.id == EDGE.c.src_id)

def strings():
    query = "SELECT id " + "FROM messages"
    return sa.text(query)

def dynamic(table):
    return sa.text(f"SELECT id FROM {table}")

def quoted_dynamic(table):
    return sa.text(f'SELECT id FROM "{table}"')

def unpacked():
    head, edge = CLAIM, EDGE
    return sa.select(head.c.id).join(edge, head.c.id == edge.c.src_id)

def helper():
    candidate = direct().subquery()
    return sa.select(candidate.c.id)

def routed(name):
    table = METADATA.tables[name]
    return sa.select(table.c.unit, table.c.graph_id)

def mixed_legacy():
    return sa.select(METADATA.tables.get("claim").c.id)

def allowed_non_graph():
    return sa.select(sa.func.pg_backend_pid())

def lock_intention(conn, unit, key):
    return conn.execute(sa.update(INTENTION).where(INTENTION.c.unit == unit,
       INTENTION.c.id == key).values(state="ended"))
"""
    tree = ast.parse(source)
    detected = _scan("test.control", tree, _summaries("test.control", tree, set()))
    assert {site.symbol for site in detected} == {
        "direct",
        "joined",
        "strings",
        "dynamic",
        "quoted_dynamic",
        "unpacked",
        "helper",
        "routed",
        "mixed_legacy",
    }

    repeated = source.replace(
        "return sa.select(CLAIM.c.id)",
        "sa.select(CLAIM.c.content)\n    return sa.select(CLAIM.c.id)",
    )
    tree = ast.parse(repeated)
    added = _scan("test.control", tree, _summaries("test.control", tree, set()))
    assert sum((added - detected).values()) == 1
    with pytest.raises(AssertionError):
        _require_equal(added, detected)
    with pytest.raises(AssertionError):
        _require_equal(detected, added)
    with pytest.raises(AssertionError):
        _require_shrink(added, detected)


@pytest.mark.parametrize("table", [
    'getattr(gs, "CLAIM")',
    'vars(gs)["CLAIM"]',
    'gs.__dict__["CLAIM"]',
    'alias.__dict__["CLAIM"]',
    'load("nora.infra.sql.cognitive_graph_schema").CLAIM',
    '__import__("nora.infra.sql", fromlist=["cognitive_graph_schema"])'
    '.cognitive_graph_schema.CLAIM',
])
def test_graph_reader_refuses_reflective_schema_access(table):
    source = """
import sqlalchemy as sa
from importlib import import_module as load
from nora.infra.sql import cognitive_graph_schema as gs

def read():
    alias = gs
    table = {table}
    return sa.select(table.c.content)
"""
    direct = ast.parse(source.format(table="alias.CLAIM"))
    assert {site.symbol for site in _scan("nora.control", direct, set())} == {"read"}
    with pytest.raises(AssertionError, match="reflective graph schema access"):
        _scan("nora.control", ast.parse(source.format(table=table)), set())


def test_graph_reader_controls_follow_an_exported_builder():
    provider = ast.parse("""
from nora.infra.sql.schema import MESSAGES
from sqlalchemy import select

def guarded_messages():
    return select(MESSAGES).where(graph_visible(MESSAGES))

def guarded_pair():
    first = select(MESSAGES).where(graph_visible(MESSAGES))
    return first, first.where(MESSAGES.c.is_nora == 0)
""")
    consumer = ast.parse("""
from test.provider import guarded_messages as transcript, guarded_pair
from nora.infra.sql.schema import MESSAGES as RAW_MESSAGES

async def wrapped(conn):
    return await conn.execute(transcript())

async def bound(conn):
    statement = transcript()
    return await conn.execute(statement)

async def unpacked(conn):
    select, second = guarded_pair()
    return await conn.execute(select.limit(1)), await conn.execute(second)

async def rebound(conn, alternative):
    statement = transcript()
    if alternative:
        statement = alternative
    return await conn.execute(statement)

async def literal_read(conn):
    return await conn.execute("sElEcT id FrOm mEsSaGeS")

def routed(table: sa.Table):
    clauses = [graph_visible(table)]
    return sa.select(table).where(*clauses)

def derived():
    visible = transcript().cte()
    return sa.select(visible.c.id)

def mixed():
    visible = transcript().cte()
    return sa.select(visible.c.id, RAW_MESSAGES.c.id)

""")
    resolved = _summaries("test.provider", provider, set())
    guarded: Counter[Site] = Counter()
    resolved |= _summaries("test.provider", provider, resolved)
    builders = _guarded_builders("test.provider", provider, resolved)
    sites = _scan("test.consumer", consumer, resolved, guarded=guarded, guarded_builders=builders)
    assert {site.symbol for site in sites} == {
        "bound", "derived", "literal_read", "mixed", "rebound", "routed", "unpacked", "wrapped",
    }
    assert {site.symbol for site in guarded} == {
        "bound", "derived", "routed", "unpacked", "wrapped",
    }


def test_pass_through_reader_closes_only_with_every_call_closed():
    def load(name: str) -> str:
        return (_ROOT / (name.replace(".", "/") + ".py")).read_text()

    pins = {Site(row["module"], row["symbol"], row["fingerprint"]): row for row in json.loads(
        (_ROOT / "tests/architecture/graph_query_reader_allowlist.json").read_text())}
    callers = {site for site in pins if site.module == JOURNEY_ROWS.module
               and site.symbol != JOURNEY_ROWS.symbol}
    direct = Counter(dict.fromkeys(callers | {JOURNEY_ROWS}, 1))
    guarded = Counter({site: 1 for site in callers if pins[site]["guard"] == "guarded"})
    structural = {site for site in callers if pins[site].get("excuse") == "operational-metadata"}
    modules = production_modules(("_rows",))
    assert len(callers) == 15 and len(structural) == 9
    assert pass_through_is_closed(direct, guarded, load, modules, structural)
    unproved = structural - {min(structural)}
    assert not pass_through_is_closed(direct, guarded, load, modules, unproved)
    leak = ("evals.leak", "evals", ast.parse("from evals.journey_graph import _rows"))
    assert not pass_through_is_closed(direct, guarded, load, [*modules, leak], structural)
    for before, after in (
        ("\nclass JourneyGraph:", "\nREADER = _rows\n\n\nclass JourneyGraph:"),
        ("text(query), params", "text('SELECT body FROM messages'), params"),
    ):
        source = load(JOURNEY_ROWS.module)
        assert before in source

        def changed(name: str, before=before, after=after) -> str:
            text = load(name)
            return text.replace(before, after) if name == JOURNEY_ROWS.module else text

        assert not pass_through_is_closed(direct, guarded, changed, modules, structural)


@pytest.mark.parametrize(("query", "expected"), [
    ("sa.select(CLAIM.c.id).where(CLAIM.c.unit == 'u')", True),
    ("sa.select(CLAIM.c.content).where(CLAIM.c.unit == 'u')", False),
    ("sa.select(CLAIM.c.id).where(CLAIM.c.content.is_not(None))", False),
])
def test_graph_operational_metadata_excuses_require_structural_sql(query, expected):
    module = "nora.metadata_control"
    source = (
        "import sqlalchemy as sa\n"
        "from nora.infra.sql.cognitive_graph_schema import CLAIM\n"
        f"def read(): return {query}\n"
    )
    site, = _scan(module, ast.parse(source), set())
    _, columns = _statement_dependencies(site, lambda name: source if name == module else None)
    assert _metadata_structural(columns) is expected


def test_revocation_capture_rejects_payload_and_audience_callers():
    source = _current_module("nora.infra.sql.graph_revocations")
    assert source is not None
    payload = source.replace("id AS key_value FROM revoked", "id AS key_value, body FROM revoked")
    assert payload != source
    with pytest.raises(AssertionError):
        prove_revocation_capture(_ROOT, {"nora.infra.sql.graph_revocations": payload})
    with pytest.raises(AssertionError):
        prove_revocation_capture(_ROOT, {"nora.memory.adapters.leak": """
from nora.infra.sql.graph_revocations import _graph_keys as inspect
async def audience(conn):
    return await inspect(conn, indexed=True)
"""})
