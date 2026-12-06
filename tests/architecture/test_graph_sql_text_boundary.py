"""Check that the graph reader gate sees SQL assembled outside a reader."""

import ast
from collections import Counter

import pytest

from tests.architecture.graph_preparation_reads import (
    _STAGE_PAGE,
    PREPARATION_SITES,
    prove_preparation_columns,
)
from tests.architecture.graph_reader_scan import Site, _fingerprint, _scan_modules
from tests.architecture.test_graph_query_reader_allowlist import _current_module, _require_equal


@pytest.mark.parametrize("consumer", (
    "from nora.statement import RAW\nsa.text(RAW)",
    "from nora.statement import RAW as QUERY\nconn.execute(QUERY)",
    "import nora.statement as source\nconn.execute(statement=source.RAW)",
))
def test_graph_reader_gate_rejects_imported_graph_sql(consumer):
    module = "nora.execute_control"
    sources = {"nora.statement": ast.parse("RAW = 'SELECT id FROM messages'"),
               module: ast.parse("import sqlalchemy as sa\n" + consumer)}
    sites = _scan_modules(sources)
    assert len(sites) == 1 and next(iter(sites)).module == module
    with pytest.raises(AssertionError, match="new"):
        _require_equal(sites, Counter())
    sources["nora.statement"] = ast.parse('RAW = \'TABLE "public"."claim"\'')
    with pytest.raises(AssertionError, match="new"):
        _require_equal(_scan_modules(sources), sites)


@pytest.mark.parametrize("read", (
    "relation = sa.table(NAME, sa.column('id'))\n"
    "    return conn.execute(sa.select(relation.c.id))",
    "relation = sa.Table(NAME, sa.MetaData())\n"
    "    return conn.execute(sa.select(sa.literal_column('id')).select_from(relation))",
    "return conn.execute(sa.select(sa.literal_column('id')).select_from(sa.text(NAME)))",
), ids=("lightweight-table", "metadata-table", "text-from"))
def test_graph_reader_gate_rejects_unregistered_named_relations(read):
    module = "nora.named_relation_control"
    source = f"import sqlalchemy as sa\ndef read(conn):\n    {read}"
    excluded = _scan_modules({module: ast.parse(source.replace("NAME", "'non_graph_cache'"))})
    assert not excluded
    discovered = _scan_modules({module: ast.parse(source.replace("NAME", "'claim'"))})
    with pytest.raises(AssertionError, match="new"):
        _require_equal(discovered, excluded)


def test_unresolved_raw_execute_is_pinned_and_non_graph_literals_are_ignored():
    module = "evals.dynamic_control"
    source = """
import sqlalchemy as sa
from nora.unavailable import read_query
def run(conn):
    conn.execute(read_query())
    conn.execute(read_query.select())
    sa.text(read_query())
    conn.execute("SELECT n FROM non_graph_cache")
    conn.execute(sa.select(1))
"""
    unknown: Counter[Site] = Counter()
    actual = _scan_modules({module: ast.parse(source)}, unresolved_sql=unknown)
    assert actual == unknown and sum(actual.values()) == 3


@pytest.mark.parametrize("body", (
    "def read(conn, query):\n    conn.execute(query)",
    "def read(conn, supplied):\n    query = supplied\n    conn.execute(query)",
))
def test_local_binding_cannot_borrow_imported_non_graph_proof(body):
    module = "evals.shadowed_query"
    sources = {
        "nora.statement": ast.parse("QUERY = 'SELECT id FROM legacy_notes'"),
        module: ast.parse("from nora.statement import QUERY as query\n" + body),
    }
    unknown: Counter[Site] = Counter()
    actual = _scan_modules(sources, unresolved_sql=unknown)
    assert actual == unknown and sum(unknown.values()) == 1


def test_finite_raw_statement_requires_visibility_in_each_graph_alternative():
    module = "nora.alternative_select_control"
    guarded_query = "SELECT id FROM claim WHERE NOT nora_graph_revoked(unit, id)"
    unguarded_query = "SELECT id FROM messages"
    source = """
from nora.statement import GUARD, OPEN
def read(conn, choice):
    conn.execute(GUARD if choice else OPEN)
"""
    imports = ast.parse(f"GUARD = {guarded_query!r}\nOPEN = {unguarded_query!r}")
    guards: Counter[Site] = Counter()
    sites = _scan_modules(
        {"nora.statement": imports, module: ast.parse(source)}, guarded=guards,
    )
    assert len(sites) == 1
    assert not guards


def test_local_query_wrapper_counts_only_closed_literal_arguments():
    module = "evals.query_control"
    source = """
from sqlalchemy import text
def _read(conn, query):
    return conn.execute(text(query))
def caller(conn):
    query = "SELECT id FROM legacy_notes"
    return _read(conn, query)
"""
    assert not _scan_modules({module: ast.parse(source)})
    widened = source.replace("legacy_notes", "messages")
    graph = _scan_modules({module: ast.parse(widened)})
    with pytest.raises(AssertionError, match="new"):
        _require_equal(graph, Counter())
    assert any(site.symbol == "_read" for site in graph)

    unknown: Counter[Site] = Counter()
    new_caller = f"def call(conn, text):\n    from {module} import _read\n    _read(conn, text)\n"
    _scan_modules(
        {module: ast.parse(source), "evals.unknown_receiver": ast.parse(new_caller)},
        unresolved_sql=unknown,
    )
    assert len(unknown) == 1 and next(iter(unknown)).symbol == "_read"


def test_finite_table_parameter_rejects_graph_tables_and_unbounded_input():
    module = "nora.finite_table_control"
    source = '''
import sqlalchemy as sa
def scoped_read(conn, table):
    if table not in ("legacy_note", "legacy_index"):
        raise ValueError("unsupported table")
    return conn.execute(sa.text(f"SELECT id FROM {table}"))
'''

    def scan(code, unresolved=None):
        return _scan_modules({module: ast.parse(code)}, unresolved_sql=unresolved)

    assert not scan(source)
    graph = scan(source.replace('"legacy_index"', '"messages"'))
    with pytest.raises(AssertionError, match="new"):
        _require_equal(graph, Counter())
    unknown: Counter[Site] = Counter()
    unbounded = scan(source.replace(
        '    if table not in ("legacy_note", "legacy_index"):\n'
        '        raise ValueError("unsupported table")\n', "",
    ), unknown)
    assert unbounded == unknown and sum(unknown.values()) == 1


def test_typed_query_forwarding_keeps_the_authored_read_and_refuses_unknown_inputs():
    module = "nora.typed_query_forwarding"
    source = """
import sqlalchemy as sa
from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.infra.sql.graph_revocations import graph_visible
def _counts(conn, stmt):
    return conn.execute(stmt)
def caller(conn):
    stmt = sa.select(CLAIM.c.id).where(graph_visible(CLAIM))
    return _counts(conn, stmt)
"""
    guarded: Counter[Site] = Counter()
    sites = _scan_modules({module: ast.parse(source)}, guarded=guarded)
    assert sites == guarded and len(sites) == 1
    assert next(iter(sites)).symbol == "caller"
    unknown: Counter[Site] = Counter()
    _scan_modules({module: ast.parse(source + "\ndef other(conn, sql):\n    _counts(conn, sql)\n")},
                  unresolved_sql=unknown)
    assert len(unknown) == 1 and next(iter(unknown)).symbol == "_counts"


def test_catalog_driven_sql_resolves_only_the_enumerated_tables():
    module = "nora.catalog_query"
    source = '''
from sqlalchemy import text
from nora.names import SOURCES
_TABLES = {**dict.fromkeys(SOURCES, ("legacy", "id"))}
def _page(conn, query, *, seek):
    first = text(query.replace("/* seek */", ""))
    later = text(query.replace("/* seek */", seek))
    return conn.execute(first if conn.first else later)
def read(conn):
    for table, (kind, key) in _TABLES.items():
        query = f'SELECT "{key}" FROM "{table}" /* seek */'
        _page(conn, query, seek=f'WHERE "{key}" > :last')
'''

    def scan(tables, code=source, unknown=None):
        catalog = 'from types import MappingProxyType\n' + f'SOURCES = MappingProxyType({tables!r})'
        return _scan_modules({module: ast.parse(code), "nora.names.__init__": ast.parse(catalog)},
                             unresolved_sql=unknown)

    assert not scan({"legacy_notes": None})
    widened = scan({"legacy_notes": None, "messages": None})
    assert {site.symbol for site in widened} == {"read", "_page"}
    with pytest.raises(AssertionError, match="new"):
        _require_equal(widened, Counter())
    unknown: Counter[Site] = Counter()
    scan({"legacy_notes": None}, source.replace("def read(conn):", "def read(conn, _TABLES):"),
         unknown)
    assert unknown


def test_staged_registry_projection_cannot_export_source_payload():
    site = next(iter(_STAGE_PAGE))
    source = _current_module(site.module)
    assert source is not None
    prove_preparation_columns(site, lambda _: source)
    widened = source.replace("SELECT unit, id FROM page", "SELECT unit, id, body FROM page")
    assert widened != source
    with pytest.raises(AssertionError):
        prove_preparation_columns(site, lambda _: widened)


def test_finite_statement_iteration_keeps_each_graph_guard():
    module = "nora.iterated_select_control"
    source = '''
import sqlalchemy as sa
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE
from nora.infra.sql.graph_revocations import graph_visible
def read(conn, include_edges):
    statements = []
    statements.append(sa.select(CLAIM).where(graph_visible(CLAIM)))
    if include_edges:
        statements.append(sa.select(EDGE).where(graph_visible(EDGE)))
    for statement in statements:
        conn.execute(statement)
'''
    call = ast.parse("conn.execute(statement)", mode="eval").body
    site = Site(module, "read", _fingerprint(call))
    for query, expected in ((source, 1), (source.replace(".where(graph_visible(EDGE))", ""), 0)):
        guards: Counter[Site] = Counter()
        unknown: Counter[Site] = Counter()
        scanned = _scan_modules({module: ast.parse(query)}, guarded=guards, unresolved_sql=unknown)
        assert scanned[site] == 1 and unknown[site] == 0
        assert guards[site] == expected


@pytest.mark.parametrize(("symbol", "before", "after"), (
    ("_source_rows", "query.add_columns(c.is_nora)", "query.add_columns(c.is_nora, c.body)"),
    ("receipt_batch", "sa.select(batch.c.unit, batch.c.pass_id)",
     "sa.select(batch.c.unit, batch.c.pass_id, batch.c.inputs)"),
    ("_graph_mark", "max(revoked_at)", "max(revoked_at), max(body)"),
    ("backfill_search_planes", "s.graph_id, r.table_name AS route",
     "s.graph_id, r.table_name AS route, s.text"),
))
def test_preparation_columns_reject_payload_projection(symbol, before, after):
    for site in (site for site in PREPARATION_SITES if site.symbol == symbol):
        prove_preparation_columns(site, _current_module)
        source = _current_module(site.module)
        assert source is not None and before in source
        widened = {site.module: source.replace(before, after)}
        with pytest.raises(AssertionError):
            prove_preparation_columns(
                site, lambda mod, widened=widened: widened.get(mod) or _current_module(mod),
            )
