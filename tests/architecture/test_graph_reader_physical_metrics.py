"""Physical instrumentation projects only table/kind and aggregate sizes."""

import ast
import re
from collections import Counter
from collections.abc import Callable

import pytest

from tests.architecture.graph_reader_composed_guards import node_fingerprint
from tests.architecture.graph_reader_scan import Site, _fingerprint, _scoped_nodes, _symbols
from tests.architecture.test_graph_restore_copy_boundary import production_modules

_IDENTIFIER = r"[a-z_][a-z0-9_]*"
_QUALIFIER = rf"(?:{_IDENTIFIER}\.)?"
_GROUP = rf"{_QUALIFIER}(?:table_name|table_kind|kind)"
_GROUPS = rf"{_GROUP}(?:,\s*{_GROUP})*"
_SIZE = rf"(?:sum|avg)\(pg_column_size\({_QUALIFIER}(?:{_IDENTIFIER}|\*)\)\)"
_AGGREGATE = rf"(?:count\(\*\)|{_SIZE}|coalesce\({_SIZE},\s*0\))"
_PHYSICAL_METRICS = re.compile(
    rf"select (?P<keys>{_GROUPS})(?:,\s*{_AGGREGATE})+ "  # noqa: S608 — AST proof pattern
    rf"from {_QUALIFIER}{_IDENTIFIER}(?: (?:as )?{_IDENTIFIER})? "
    r"(?:tablesample system \(:percent\) )?"
    rf"group by (?P<group>{_GROUPS})",
)

HISTORY_SIZES = Site(
    "nora.infra.sql.revisions", "SqlRevisionStore.history_sizes", "60ef0716c3b7416b7be6",
)


def _only_physical_aggregates(sql: str) -> bool:
    match = _PHYSICAL_METRICS.fullmatch(" ".join(sql.lower().split()))
    if match is None:
        return False
    keys = [key.strip() for key in match["keys"].split(",")]
    grouping = [key.strip() for key in match["group"].split(",")]
    return keys == grouping


def _require_physical_statement(site: Site, load: Callable[[str], str | None]) -> None:
    tree = ast.parse(load(site.module) or "")
    owner, = (node for node, symbol in _symbols(tree) if symbol == site.symbol)
    call, = (node for node in _scoped_nodes(owner) if isinstance(node, ast.Call)
             and _fingerprint(node) == site.fingerprint)
    assert isinstance(call.func, ast.Attribute) and call.func.attr == "text", site
    assert _only_physical_aggregates(ast.literal_eval(call.args[0])), site


def history_sizes_stay_totals(
    old: Site, new: Site, load: Callable[[str], str | None],
) -> bool:
    """The history report may change how it counts while it still returns only totals."""
    if old != HISTORY_SIZES:
        return False
    _require_physical_statement(new, load)
    return True


def require_physical_aggregate(
    site: Site, load: Callable[[str], str | None], consumer: dict,
) -> None:
    _require_physical_statement(site, load)
    module, symbol, digest = (consumer[name] for name in ("module", "symbol", "fingerprint"))
    assert node_fingerprint(module, symbol, load) == digest, site
    name = site.symbol.rsplit(".", 1)[-1]
    references: Counter[tuple[str, str]] = Counter()
    for caller, _, source in production_modules((name, "getattr")):
        for method, qualified in [(source, "<module>"), *_symbols(source)]:
            for node in _scoped_nodes(method):
                if isinstance(node, ast.Attribute) and node.attr == name:
                    references[caller, qualified] += 1
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                        and node.func.id == "getattr" and len(node.args) > 1
                        and isinstance(node.args[1], ast.Constant) and node.args[1].value == name):
                    raise AssertionError((site, caller, qualified))
    assert references == {(module, symbol): 1}, site
    consumer_node, = (node for node, qualified in _symbols(ast.parse(load(module) or ""))
                      if qualified == symbol)
    gauges = [ast.literal_eval(node.args[0]) for node in _scoped_nodes(consumer_node)
              if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
              and node.func.attr == "gauge"]
    assert Counter(gauges) == Counter(consumer["gauges"]) and len(gauges) == 2, site


@pytest.mark.parametrize("projection", ["h.image", "pg_column_size(h.*)"])
def test_physical_metrics_require_aggregated_bytes(projection):
    sql = (
        "SELECT table_name, count(*), sum(pg_column_size(h.*)) "
        "FROM row_history h GROUP BY table_name"
    )
    assert _only_physical_aggregates(sql)
    assert not _only_physical_aggregates(sql.replace("count(*)", projection))
    sampled = sql.replace(" GROUP BY", " TABLESAMPLE SYSTEM (:percent) GROUP BY")
    assert _only_physical_aggregates(sampled)
    assert not _only_physical_aggregates(sampled.replace("count(*)", projection))
    filtered = sql.replace(" GROUP BY", " WHERE h.op = 'update' GROUP BY")
    assert not _only_physical_aggregates(filtered)


def test_history_sizes_replacement_must_still_return_only_totals():
    totals = (
        "class SqlRevisionStore:\n"
        "    def history_sizes(self):\n"
        "        return sa.text('SELECT h.table_name, count(*) FROM row_history h '\n"
        "                       'TABLESAMPLE SYSTEM (:percent) GROUP BY h.table_name')\n"
    )

    def check(source, old=HISTORY_SIZES):
        call, = (node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Call))
        return history_sizes_stay_totals(
            old, HISTORY_SIZES._replace(fingerprint=_fingerprint(call)), lambda _: source)

    assert check(totals)
    assert not check(totals, HISTORY_SIZES._replace(fingerprint="another"))
    with pytest.raises(AssertionError):
        check(totals.replace("count(*)", "h.image"))
