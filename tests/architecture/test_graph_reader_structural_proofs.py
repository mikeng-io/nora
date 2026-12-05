"""Mechanically prove structural graph reads at their payload boundaries."""

import ast
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.architecture.graph_reader_composed_guards import node_fingerprint
from tests.architecture.graph_reader_scan import Site, _fingerprint, _scoped_nodes, _symbols


def require_mobility_overlap_proof(load: Callable[[str], str | None]) -> None:
    # The SQL only returns an overlap bit. Both real tool serializers use the
    # requested bounds, and the scoped placement probe remains part of the read.
    for module, symbol, fingerprint in (
        ("nora.infra.sql.aggregate_revocations", "held_mobility_overlap", "78164d12341301dced9e"),
        ("nora.infra.sql.mobility", "SqlMobilityStore._build_scope", "bc22a4514f9fddb5d987"),
        ("nora.location.adapters.tools.been", "_where_been__been_through._been_through",
         "70debe81c58ae04c3d22"),
        ("nora.location.adapters.tools.routine_read", "_routine_read__withhold_unavailable",
         "984444a00a5fb0779f52"),
    ):
        assert node_fingerprint(module, symbol, load) == fingerprint, (module, symbol)


def require_typed_health_projection(site: Site, load: Callable[[str], str | None]) -> None:
    tree = ast.parse(load(site.module) or "")
    owner = next((node for node, symbol in _symbols(tree) if symbol == site.symbol), None)
    assert owner is not None, site
    nodes = _scoped_nodes(owner)
    assignments = {name.id: node.value for node in nodes if isinstance(node, ast.Assign)
                   for name in node.targets if isinstance(name, ast.Name)}
    expected = {
        "marker": 'sa.case((h.c.detail == "session", "session"), '
                  '(h.c.detail == "clean_probe", "clean_probe"))',
        "backoff": r'sa.case((h.c.outcome == "backed_off", sa.cast('
                   r'sa.func.substring(h.c.detail, r"(?:^| )([0-9]+)s\Z"), sa.BigInteger)))',
    }
    for name, source in expected.items():
        assert _fingerprint(assignments[name]) == _fingerprint(ast.parse(source, mode="eval").body)
    extracted = {child for name in expected for child in ast.walk(assignments[name])}
    assert all(node in extracted for node in nodes
               if isinstance(node, ast.Attribute) and node.attr == "detail"), site
    select, = [node for node in nodes if isinstance(node, ast.Call)
               and isinstance(node.func, ast.Attribute) and node.func.attr == "select"]
    fields = 'sa.select(h.c.scope, h.c.outcome, h.c.at_ms, marker.label("marker"), '
    fields += 'backoff.label("backoff_seconds"))'
    assert _fingerprint(select) == _fingerprint(ast.parse(fields, mode="eval").body), site


def test_typed_health_transition_declines_raw_detail():
    root = Path(__file__).resolve().parents[2]
    source = (root / "nora/infra/sql/source_health.py").read_text()
    site = Site(
        "nora.infra.sql.source_health", "SqlSourceHealthLog.transitions", "1889ab9a0b520dc8e7b5",
    )
    require_typed_health_projection(site, lambda _: source)
    raw = source.replace('marker.label("marker")', 'h.c.detail')
    assert raw != source
    with pytest.raises(AssertionError):
        require_typed_health_projection(site, lambda _: raw)
