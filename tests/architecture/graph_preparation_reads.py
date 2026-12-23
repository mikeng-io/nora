"""Prove key and lifecycle projections of replay and restore preparation."""

import ast
import re
from collections.abc import Callable
from pathlib import Path

from tests.architecture.graph_reader_scan import (
    Site,
    _binding_scopes,
    _fingerprint,
    _literal_statement,
    _scoped_nodes,
    _symbols,
)
from tests.architecture.graph_sql_literal_bindings import (
    finite_sql_text,
    function_import_references,
    resolve_literal_use,
)

_REPLAY = "nora.infra.sql.graph_replay_prepare"
_REVOCATIONS = "nora.infra.sql.graph_revocations"
_ROUTING = "nora.infra.sql.registry_routes"
CUTOVER_SQL = (Path(__file__).resolve().parents[2] / "nora/infra/sql/migrations/versions"
               / "0165_cognitive_graph_cutover.sql")
_RESET_SEQUENCES = Site("nora.infra.sql.snapshot_at", "_reset_sequences", "0f996a2d9c1a4a8bd44e")
_SOURCE = Site(_REPLAY, "_source_rows", "9bf81dc9489d7ad058ea")
_CLAIM_PAGE = Site("nora.infra.sql.claim_revocation_prepare", "_page", "77f4cabf2e24ea2863a4")
_ROOM_FILL = Site("nora.infra.sql.migrations_runner", "prepare_graph_query_schema.check_room_fill",
                  "3fc6369eeb1e56a283c1")
_HIDDEN_PRESENCE = Site(_REVOCATIONS, "_hidden_presence_keys", "8dde36f9bd2f151b66c6")
_ROLLUP_INPUTS = Site(_REVOCATIONS, "_rollup_inputs", "b574a582618ee596e01f")
_RECEIPT_SITES = frozenset(
    Site(_REPLAY, "receipt_batch", digest) for digest in
    ("05827cec4ce40ccff5f0", "a3cfc3e2a5b48d69c0ef", "b2df31da98fe4d081c67")
)
_HIDE_TIME = "to_timestamp(hidden_at / 1000.0)"
_MARKS = {
    Site(_REVOCATIONS, "_graph_mark", "551c81abcdaf6a750862"): (
        "count(*), max(revoked_at)", "coalesce(h.recorded_at, f.asserted_at) AS revoked_at",
        "coalesce(h.recorded_at, c.asserted_at)", _HIDE_TIME,
        "coalesce(h.recorded_at, m.asserted_at)",
    ),
    Site(_REVOCATIONS, "read_revocations_in", "62d5b5a2dc42d2e945e3"): (
        f"count(*), max({_HIDE_TIME})",
    ),
}
_STAGED_HISTORY = Site(_ROUTING, "_stage", "14315b536522e185b0c5")
_STAGED_NATIVE = Site(_ROUTING, "_stage", "72e45097a136af4d586f")
_STAGE_PAGE = frozenset(Site(_ROUTING, "_stage_page", digest) for digest in (
    "d67155252dbc3484f931", "c016134cae411f7a4ad4", "e0baeffa7dd680fa4e83",
))
_ROUTE_QUERIES = {
    _STAGED_HISTORY: ("id, unit, kind", "r.id, r.unit, h.table_name", "id, unit"),
    _STAGED_NATIVE: ('DISTINCT unit, "{key}" AS id', "p.id, p.unit, :table_name", "unit, id"),
    Site(_ROUTING, "_stage", "6a151a8f947b856b9ea8"): ("EXISTS (SELECT 1",),
    Site(_ROUTING, "_stage", "fe569bf42726cbfebed1"): (
        "count(*) FILTER (WHERE c.routes IS NULL) AS missing, "
        "count(*) FILTER (WHERE c.routes > 1) AS ambiguous",
        "id, unit, count(*) AS routes",
    ),
    Site(_ROUTING, "backfill_search_planes", "afe953b2777ec08b8263"): (
        "count(nora_graph_search_refresh(unit, graph_id, route))",
        "s.unit, s.graph_id, r.table_name AS route",
    ),
}
_RESTORED_INPUTS = {_HIDDEN_PRESENCE, _ROLLUP_INPUTS}
_CONSTANT_QUERIES = {
    _CLAIM_PAGE: ("seed.unit, seed.id", "unit, id", "unit, unnest(targets) AS id"),
    _ROOM_FILL: ("EXISTS (SELECT 1",),
}
PREPARATION_SITES = {_SOURCE, _RESET_SEQUENCES, *_CONSTANT_QUERIES, *_RESTORED_INPUTS,
                     *_RECEIPT_SITES, *_MARKS, *_ROUTE_QUERIES, *_STAGE_PAGE}


def _body(source: str, symbol: str) -> list[ast.AST]:
    owner, = (node for node, name in _symbols(ast.parse(source)) if name == symbol)
    return _scoped_nodes(owner)


def _statement(body: list[ast.AST], site: Site) -> ast.Call:
    statements = [node for node in body if _fingerprint(node) == site.fingerprint]
    assert len(statements) == 1, site
    candidate = statements[0]
    assert isinstance(candidate, ast.Call), site
    return candidate


def _projection(sql: str) -> tuple[str, ...]:
    return tuple(re.findall(r"\bSELECT (.*?) FROM\b", " ".join(sql.split())))


def _source_columns(body: list[ast.AST], load: Callable[[str], str | None]) -> None:
    # Readiness receives a typed eligibility row. Native payload is never
    # carried into Python, including when eligibility is unavailable.
    columns = {ast.unparse(node) for node in body if isinstance(node, ast.Attribute)
               and isinstance(node.value, ast.Name) and node.value.id in {"c", "parent"}}
    # A touch's sender is compared with Nora's recorded ids in SQL; only `own` returns.
    assert columns == {
        "c.graph_id", "c.occurred_at", "c.asserted_at", "c.origin_room", "c.state", "c.exposure",
        "c.is_nora", "c.message_id", "c.sender_id", "c.unit", "c.verdict", "parent.id",
        "parent.unit", "parent.platform", "parent.is_nora", "c.source_healthy", "c.stimulates",
    }, columns
    assert _selections(body, "select") == {
        "sa.select(c.graph_id, event_time.label('event_time'), "
        "(c.state == 'live').label('live'), (c.exposure != 'operator').label('allowed'), "
        "sa.func.nora_graph_revoked(unit, c.graph_id).label('revoked'))",
    }
    assert _selections(body, "add_columns") == {
        "query.add_columns(c.origin_room, *emission_names(table))",
        "query.add_columns(c.is_nora)",
        "query.add_columns(c.verdict)", "query.add_columns(c.source_healthy)",
        "query.add_columns(c.stimulates)",
        "query.add_columns(sa.case((parent.id.is_not(None), own)).label('own'))",
        "query.add_columns(parent.is_nora)",
    }
    # The emission policy names an arrival by its source's network and event kind, never payload.
    names = _body(load("nora.infra.sql.item_registration") or "", "emission_names")
    assert {ast.unparse(node) for node in names
            if isinstance(node, (ast.Assign, ast.AnnAssign, ast.Return))} == {
        "c = table.c",
        "kind: sa.ColumnElement[Any] = c.get('source_kind', c.get('event', sa.null()))",
        "kind = sa.case((sa.and_(kind == 'offer', c.operation == 'revise'), PICK_EVENT), "
        "else_=kind)",
        "return ((c.source if table.name == 'activity_event' else "
        "c.get('network', c.get('platform', sa.null()))).label('platform'), "
        "kind.label('event_kind'))",
    }


def _selections(body: list[ast.AST], method: str) -> set[str]:
    return {ast.unparse(node) for node in body if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute) and node.func.attr == method}


def _receipt_columns(body: list[ast.AST]) -> None:
    # Old receipts are a key-to-route map. In SQL the batch expands only its
    # keys into the membership table and projects only the cursor to Python.
    assert _selections(body, "select") == {
        "sa.select(receipt.unit, receipt.pass_id, receipt.inputs)",
        "sa.select(batch.c.unit, keys, batch.c.pass_id)",
        "sa.select(batch.c.unit, batch.c.pass_id)",
    }
    assert _selections(body, "column_valued") == {
        "sa.func.jsonb_object_keys(batch.c.inputs)"
        ".column_valued('graph_id', joins_implicitly=True)",
    }
    assert _selections(body, "execute") == {
        "conn.execute(sa.select(batch.c.unit, batch.c.pass_id).add_cte(written)"
        ".order_by(batch.c.unit.desc(), batch.c.pass_id.desc()).limit(1))",
    }


def _route_sql(source: str, body: list[ast.AST], site: Site, call: ast.Call) -> str:
    if site == _STAGED_HISTORY:
        return ast.literal_eval(call.args[1])
    if site != _STAGED_NATIVE:
        return ast.literal_eval(call.args[0])
    query, = (node.value for node in body if isinstance(node, ast.Assign) and
              any(isinstance(t, ast.Name) and t.id == "query" for t in node.targets))
    assert isinstance(query, ast.JoinedStr)
    assert [ast.unparse(token.value) for token in query.values
            if isinstance(token, ast.FormattedValue)] == ["key", "table", "key"]
    assert any(isinstance(node, ast.For) and ast.unparse(node.iter) == "_ROUTES.items()"
               for node in body)
    routes, = (node.value for node in ast.parse(source).body if isinstance(node, ast.Assign) and
               any(isinstance(t, ast.Name) and t.id == "_ROUTES" for t in node.targets))
    assert ast.unparse(routes) == (
        "{**{name: (name, 'id') for name in _KINDS}, "
        "**dict.fromkeys(ITEM_SOURCES, ('item', 'graph_id')), "
        "**dict.fromkeys(AGGREGATE_FAMILIES, ('aggregate', 'graph_id'))}"
    )
    return "".join(token.value if isinstance(token, ast.Constant)
                   else "{" + ast.unparse(token.value) + "}" for token in query.values)


def _search_refresh_write() -> None:
    source = CUTOVER_SQL.read_text()
    match = re.search(r"CREATE FUNCTION nora_graph_search_refresh\((.*?)\)\s+"
                      r"RETURNS void LANGUAGE plpgsql VOLATILE AS \$\$(.*?)\$\$", source, re.S)
    assert match and match[1] == "p_unit text, p_id text, p_source text"
    refresh = match[2]
    assert re.findall(r"\b(?:INSERT INTO|DELETE FROM) (\w+)", refresh) == [
        "graph_search", "graph_search",
    ]
    assert "ON CONFLICT (graph_id, unit) DO UPDATE" in refresh
    assert "WHERE s.unit = $1 AND s.%I = $2'" in refresh
    assert "INTO image USING p_unit, p_id" in refresh
    assert "RETURNING" not in refresh and "RETURN image" not in refresh


def _staged_page_keys(source, body):
    # The finite SQL scanner pins the two caller templates and their page
    # variants. This proof verifies that the wrapper only supplies a key seek.
    assert _selections(body, "text") == {
        "sa.text(query.replace('/* seek */', ''))", "sa.text(query.replace('/* seek */', seek))",
    }
    assert _selections(body, "execute") == {
        "conn.execute(first if cursor is None else next_page, bindings)",
    }
    callers = _body(source, "_stage")
    for site in (_STAGED_NATIVE, _STAGED_HISTORY):
        call = _statement(callers, site)
        assert _projection(_route_sql(source, callers, site, call)) == _ROUTE_QUERIES[site]
        seek, = [item.value for item in call.keywords if item.arg == "seek"]
        if site == _STAGED_HISTORY:
            assert ast.literal_eval(seek) == "AND (id, unit) > (:after_first, :after_second)"
        else:
            assert isinstance(seek, ast.JoinedStr)
            assert [ast.unparse(token.value) if isinstance(token, ast.FormattedValue)
                    else ast.literal_eval(token) for token in seek.values] == [
                'AND (unit, "', "key", '") > (:after_first, :after_second)',
            ]


def _constant_query(site: Site, source: str, body: list[ast.AST],
                    load: Callable[[str], str | None]) -> None:
    call, = (node for node in body if isinstance(node, ast.Call)
             and ast.unparse(node.func) in {"conn.execute", "conn.scalar"})
    imports = function_import_references(site.module, _symbols(ast.parse(source))).get(site.symbol)
    sql = resolve_literal_use(call.args[0], site.module, load, _literal_statement, imports)
    assert _fingerprint(ast.Tuple(elts=[call, ast.Constant(sql)])) == site.fingerprint
    assert _projection(sql) == _CONSTANT_QUERIES[site]


def _restored_inputs(site: Site, source: str, body: list[ast.AST]) -> None:
    binding = _binding_scopes(site.module, ast.parse(source), set())[1][site.symbol]
    call, = (node for node in body if isinstance(node, ast.Call)
             and ast.unparse(node.func) == "sa.text")
    sql = finite_sql_text(call.args[0], binding.values, binding.strings)
    folded = "\n".join(sorted(sql))
    assert _fingerprint(ast.Tuple(elts=[call, ast.Constant(folded)])) == site.fingerprint
    if site == _HIDDEN_PRESENCE:
        assert len(sql) == 1
        assert _projection(folded) == tuple(
            "coalesce(p.unit, ''), p.graph_id, "
            f"'{table}', coalesce(to_jsonb(p)->>'id', ''), coalesce(h.recorded_at, p.asserted_at)"
            for table in ("presence_stays", "presence_trips", "presence_derived_places",
                          "presence_places")
        )
    else:
        legacy = ("NULL::text AS unit, NULL::text AS graph_id, m.id AS native_id, "
                  "to_timestamp(m.hidden_at / 1000.0) AS revoked_at",)
        modern = (
            *legacy,
            "f.unit, target.id, coalesce(m.id, (native.image->>'id')::bigint), "
            "coalesce(recorded.recorded_at, f.asserted_at)",
            "image", "m.unit, m.graph_id, m.id, coalesce(h.recorded_at, m.asserted_at)",
        )
        assert {_projection(option) for option in sql} == {legacy, modern}
        assert set(re.findall(r"image->>\s*'([^']+)'", folded)) == {"id", "unit", "graph_id"}
        assert re.findall(r"native\.(\w+)", folded) == ["image"]


def _sequence_columns(source: str, site: Site) -> None:
    owner, = (node for node, name in _symbols(ast.parse(source)) if name == site.symbol)
    assert isinstance(owner, ast.AsyncFunctionDef), site
    # Only catalog-selected serial keys reach max(). The setval result is discarded.
    structural = ast.parse("""
serials = (await conn.execute(sa.text(
    "SELECT column_name FROM information_schema.columns "
    "WHERE table_schema = 'public' AND table_name = :t "
    "AND (is_identity = 'YES' OR column_default LIKE 'nextval(%')"
), {"t": table})).scalars().all()
relation = sa.table(table, schema="public")
for column in serials:
    maximum: sa.ColumnElement[int] = sa.func.max(sa.column(column))
    if preserve_position:
        sequence = sa.func.pg_get_serial_sequence(sa.bindparam("t"), sa.bindparam("c"))
        maximum = sa.func.greatest(maximum, sa.func.pg_sequence_last_value(
            sa.cast(sequence, REGCLASS),
        ))
    await conn.execute(
        sa.select(sa.func.setval(
            sa.func.pg_get_serial_sequence(sa.bindparam("t"), sa.bindparam("c")),
            maximum,
        )).select_from(relation).having(maximum.is_not(None)),
        {"t": conn.dialect.identifier_preparer.format_table(relation), "c": column},
    )
""")
    assert list(map(ast.dump, owner.body)) == list(map(ast.dump, structural.body)), site


def prove_preparation_columns(site: Site, load: Callable[[str], str | None]) -> None:
    source = load(site.module) or ""
    body = _body(source, site.symbol)
    if site in _STAGE_PAGE:
        _staged_page_keys(source, body)
        return
    if site in _CONSTANT_QUERIES:
        _constant_query(site, source, body, load)
        return
    if site in _RESTORED_INPUTS:
        _restored_inputs(site, source, body)
        return
    call = _statement(body, site)
    if site == _RESET_SEQUENCES:
        _sequence_columns(source, site)
    elif site == _SOURCE:
        _source_columns(body, load)
    elif site in _RECEIPT_SITES:
        _receipt_columns(body)
    elif site in _MARKS:
        assert _projection(ast.literal_eval(call.args[0])) == _MARKS[site], site
    else:
        sql = _route_sql(source, body, site, call)
        assert _projection(sql) == _ROUTE_QUERIES[site], (site, _projection(sql))
        assert set(re.findall(r"->>\s*'([^']+)'", sql)) <= {"unit", "id", "graph_id"}, site
        if site.symbol == "backfill_search_planes":
            _search_refresh_write()
