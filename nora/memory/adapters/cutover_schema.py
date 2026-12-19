"""Validate cutover table rules and the graph-ID catalogue against SQLAlchemy metadata.

Catches new graph FKs, graph-table columns, unit-scoped arrays/JSONB, and ID-named columns.
Cannot detect plain non-ID-named TEXT on production tables, new keys inside excused JSONB,
or non-text/non-JSON encodings without a schema change.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.memory.domain.cutover_columns import NOT_GRAPH_ID_COLUMNS
from nora.memory.domain.cutover_rules import (
    GRAPH_ID_OWNERS,
    GRAPH_ID_REFERENCES,
    SHARED_NON_ID_PLANES,
    TABLE_RULES,
)
from nora.memory.domain.registration import NON_GRAPH_TABLES

_GRAPH_FK_TARGETS: frozenset[str] = frozenset({
    "registry", "entity", "claim", "intention", "edge", "graph_stimulus",
})
_FK_JOIN_COLUMNS: frozenset[str] = frozenset({"unit", "kind", "occurrence"})
_GRAPH_ID_MARKERS: frozenset[str] = frozenset({
    "graph_id", "replaces", "src_id", "dst_id", "claim_id", "intention_id",
    "witness_id", "watch_edge", "revision_id", "authority_intention",
    "targets", "dependents", "registrations", "subject_rows",
})
_GRAPH_ID_SUFFIXES: tuple[str, ...] = (
    "_graph_id", "_claim_id", "_intention_id", "_entity_id",
    "_edge_id", "_witness_id", "_revision_id",
)
_GRAPH_AREA_TABLES: frozenset[str] = frozenset(
    name for name, rule in TABLE_RULES.items() if rule != "production"
)


def _is_text(column: sa.Column[object]) -> bool:
    return isinstance(column.type, sa.Text) and not isinstance(column.type, pg.ARRAY)


def _is_text_array(column: sa.Column[object]) -> bool:
    return isinstance(column.type, pg.ARRAY) and isinstance(column.type.item_type, sa.Text)


def _is_json(column: sa.Column[object]) -> bool:
    return isinstance(column.type, (sa.JSON, pg.JSONB))


def _known_columns() -> set[tuple[str, str]]:
    owners = set(GRAPH_ID_OWNERS.items())
    refs = {(ref.table, ref.column) for ref in GRAPH_ID_REFERENCES}
    return owners | refs | set(NOT_GRAPH_ID_COLUMNS)


def unclassified_metadata_tables(metadata: sa.MetaData) -> tuple[frozenset[str], frozenset[str]]:
    """Return `(missing_from_rules, stale_in_rules)` compared against `metadata.tables`."""
    schema_tables = frozenset(metadata.tables)
    rule_tables = frozenset(TABLE_RULES)
    return schema_tables - rule_tables, rule_tables - schema_tables


def uncatalogued_graph_id_columns(metadata: sa.MetaData) -> tuple[tuple[str, str, str], ...]:
    """Return `(table, column, reason)` for every detectable column absent from the catalogue."""
    known = _known_columns()
    missing: dict[tuple[str, str], str] = {}

    for name, table in sorted(metadata.tables.items()):
        for fk in table.foreign_key_constraints:
            if fk.referred_table.name not in _GRAPH_FK_TARGETS:
                continue
            for element in fk.elements:
                col_name = element.parent.name
                if col_name in _FK_JOIN_COLUMNS:
                    continue
                if (name, col_name) not in known:
                    missing[(name, col_name)] = f"fk->{fk.referred_table.name}"

        has_unit = "unit" in table.c
        in_graph_area = name in _GRAPH_AREA_TABLES
        is_legacy = NON_GRAPH_TABLES.get(name) == "legacy"

        for column in table.columns:
            key = (name, column.name)
            if key in known or key in missing or column.name in SHARED_NON_ID_PLANES:
                continue
            if in_graph_area and (_is_text(column) or _is_text_array(column) or _is_json(column)):
                missing[key] = "graph_area_column"
            elif not is_legacy and has_unit and _is_text_array(column):
                missing[key] = "unit_text_array"
            elif not is_legacy and (has_unit or name in {"row_history", "source_health"}) and (
                _is_json(column)
            ):
                missing[key] = "unit_json"
            elif (_is_text(column) or _is_text_array(column) or _is_json(column)) and (
                column.name in _GRAPH_ID_MARKERS or column.name.endswith(_GRAPH_ID_SUFFIXES)
            ):
                missing[key] = "graph_id_named"

    return tuple((table, col, reason) for (table, col), reason in sorted(missing.items()))


def stale_catalogue_entries(metadata: sa.MetaData) -> tuple[tuple[str, str], ...]:
    """Return any catalogued or excused `(table, column)` that no longer exists in `metadata`."""
    present = {
        (table.name, column.name)
        for table in metadata.tables.values()
        for column in table.columns
    }
    return tuple(sorted(_known_columns() - present))
