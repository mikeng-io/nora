"""The fixed boundary for reads that construct restore revocation keys."""

from __future__ import annotations

import ast
import re
from collections import Counter
from pathlib import Path

from tests.architecture.graph_reader_scan import Site, _fingerprint, _scoped_nodes, _symbols

MODULE = "nora.infra.sql.graph_revocations"
CAPTURE_SITES = frozenset({
    Site(MODULE, "_graph_keys", "cc9c8181af7dbe437c36"),
    Site(MODULE, "_legacy_message_keys", "04d8921d8a3a4d197aa6"),
})
_CAPTURE_PATHS = {
    (MODULE, "read_revocations_in", "_graph_keys"): 1,
    (MODULE, "read_revocations_in", "_legacy_message_keys"): 1,
    (MODULE, "capture_restore_revocations", "read_revocations_in"): 1,
    ("nora.infra.sql.snapshot_at", "seed", "read_revocations_in"): 1,
    ("evals.replay_stimulus", "read_replay", "acquire_replay_revocations"): 1,
    ("nora.subject.sandbox_restore", "acquire_replay_revocations",
     "capture_restore_revocations"): 1,
    ("nora.subject.sandbox_restore", "require_renumberable_cut",
     "capture_restore_revocations"): 1,
    ("nora.subject.sandbox_restore", "_fresh_overlay", "capture_restore_revocations"): 1,
    ("nora.subject.sandbox_restore", "verify_restored_cut", "capture_restore_revocations"): 1,
    ("nora.subject.sandbox_restore", "sandbox_as_of", "capture_restore_revocations"): 1,
    ("nora.subject.sandbox_registration", "RegisteredTemplates._overlay",
     "capture_restore_revocations"): 1,
    ("nora.subject.sandbox_index", "IndexCache.acquire_revocations",
     "capture_restore_revocations"): 1,
    ("nora.subject.sandbox_index", "index_sandbox", "capture_restore_revocations"): 1,
}
_CONSUMERS = {
    (MODULE, "RestoreRevocations.__post_init__", "self.keys"): 1,
    (MODULE, "install_revocations_in", "overlay.keys"): 1,
    ("evals.replay_stimulus", "_require_visible", "overlay.keys"): 1,
    ("evals.replay_stimulus", "read_replay", "overlay.keys"): 1,
    ("nora.subject.sandbox_restore", "require_renumberable_cut", "overlay.keys"): 1,
}
_FAMILY_ARMS = {
    "_INDEXED_KEYS": "d35834dd1ef88ddce8e8",
    "_PRE_PROJECTION_KEYS": "8fac844f3454692d82d3",
}
_FINAL_COLUMNS = {
    "_graph_keys": (
        ("unit", "'graph' AS key_kind", "id AS key_value"),
        ("unit", "'messages'", "id"),
        ("r.unit", "h.table_name", "h.image->>'id'"),
        ("unit", "'media_objects'", "attachment->>'sha256'"),
    ),
    "_legacy_message_keys": (
        ("'messages' AS kind", "id::text AS key"),
        ("'media_objects'", "attachment->>'sha256'"),
    ),
}


def _capture_query(node: ast.Call, owner: str) -> None:
    literal = node.args[0]
    if isinstance(literal, ast.JoinedStr):
        assert [ast.unparse(value.value) for value in literal.values
                if isinstance(value, ast.FormattedValue)] == ["key_query"]
        sql = "".join(value.value for value in literal.values if isinstance(value, ast.Constant))
    else:
        assert isinstance(literal, ast.Constant) and isinstance(literal.value, str)
        sql = literal.value
    # The final SELECTs follow the closed input CTE and contain no subqueries.
    start = (
        "SELECT unit, 'graph' AS key_kind" if owner == "_graph_keys"
        else "SELECT 'messages' AS kind"
    )
    projections = tuple(tuple(term.strip() for term in selected.split(",")) for selected in
                        re.findall(r"\bSELECT ([^;]*?)\s+FROM\b", sql[sql.index(start):], re.S))
    assert projections == _FINAL_COLUMNS[owner], (owner, projections)


def _require_capture_projection(tree: ast.Module) -> None:
    statements: set[Site] = set()
    for node, owner in _symbols(tree):
        if owner not in _FINAL_COLUMNS:
            continue
        text, = [part for part in _scoped_nodes(node)
                 if isinstance(part, ast.Call) and ast.unparse(part.func) == "sa.text"]
        _capture_query(text, owner)
        statements.add(Site(MODULE, owner, _fingerprint(text)))
        if owner == "_graph_keys":
            values = {ast.unparse(part) for part in _scoped_nodes(node)}
            assert "[*ITEM_SOURCES, *AGGREGATE_FAMILIES]" in values
            assert "_INDEXED_KEYS if indexed else _PRE_PROJECTION_KEYS" in values
    assert statements == CAPTURE_SITES
    arms = {node.targets[0].id: _fingerprint(node.value) for node in tree.body
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id in _FAMILY_ARMS}
    assert arms == _FAMILY_ARMS


def _revocation_references(
    module: str, tree: ast.Module,
) -> tuple[Counter[tuple[str, str, str]], Counter[tuple[str, str, str]]]:
    names = {site[2] for site in _CAPTURE_PATHS}
    aliases = {name: name for name in names}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            aliases.update({alias.asname or alias.name: alias.name for alias in node.names
                            if alias.name in names})
    paths: Counter[tuple[str, str, str]] = Counter()
    consumers: Counter[tuple[str, str, str]] = Counter()
    for root, owner in [(tree, "<module>"), *_symbols(tree)]:
        for part in _scoped_nodes(root):
            if isinstance(part, ast.Name) and part.id in aliases:
                paths[module, owner, aliases[part.id]] += 1
            elif isinstance(part, ast.Attribute) and part.attr in names:
                paths[module, owner, part.attr] += 1
            elif isinstance(part, ast.Attribute) and part.attr == "keys":
                reference = ast.unparse(part)
                if reference == "overlay.keys" or (module == MODULE and reference == "self.keys"):
                    consumers[module, owner, reference] += 1
    return paths, consumers


def prove_revocation_capture(root: Path, extra: dict[str, str] | None = None) -> None:
    sources = {str(file.relative_to(root).with_suffix("")).replace("/", "."): file.read_text()
               for package in ("nora", "evals") for file in (root / package).rglob("*.py")}
    sources.update(extra or {})
    _require_capture_projection(ast.parse(sources[MODULE]))
    paths: Counter[tuple[str, str, str]] = Counter()
    consumers: Counter[tuple[str, str, str]] = Counter()
    for module, source in sources.items():
        if not any(word in source for word in ("revocations", "_graph_keys", "overlay.keys")):
            continue
        calls, uses = _revocation_references(module, ast.parse(source))
        paths.update(calls)
        consumers.update(uses)
    assert paths == _CAPTURE_PATHS, paths - Counter(_CAPTURE_PATHS)
    assert consumers == _CONSUMERS, consumers - Counter(_CONSUMERS)
