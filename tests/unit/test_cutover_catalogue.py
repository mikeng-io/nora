"""Cutover table rules and graph-ID catalogue completeness + planted-fault detection."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.infra.sql import (
    cognitive_graph_schema,  # noqa: F401 — populates METADATA
    schema_managed,  # noqa: F401 — populates METADATA
)
from nora.infra.sql.schema import METADATA
from nora.memory.adapters.cutover_schema import (
    stale_catalogue_entries,
    uncatalogued_graph_id_columns,
    unclassified_metadata_tables,
)
from nora.memory.domain.cutover_columns import NOT_GRAPH_ID_COLUMNS
from nora.memory.domain.cutover_rules import (
    AUDIT_IF_NAMED_TABLES,
    COPY_TABLES,
    GRAPH_ID_OWNERS,
    GRAPH_ID_REFERENCES,
    IMPORT_INSERT_ORDER,
    MERGE_DERIVED_TABLES,
    TABLE_RULES,
    GraphImportError,
    extract_references,
    item_about_edge_id,
    require_known_tables,
    translate_row_references,
)

_ROOT = Path(__file__).resolve().parents[2]


def test_every_table_at_head_has_exactly_one_cutover_rule() -> None:
    missing, stale = unclassified_metadata_tables(METADATA)
    assert not missing, f"tables missing from TABLE_RULES: {sorted(missing)}"
    assert not stale, f"stale tables in TABLE_RULES: {sorted(stale)}"
    assert set(IMPORT_INSERT_ORDER) == (COPY_TABLES | MERGE_DERIVED_TABLES | AUDIT_IF_NAMED_TABLES)


def test_require_known_tables_refuses_unknown_table_and_allows_alembic_version() -> None:
    require_known_tables((*TABLE_RULES, "alembic_version"))
    with pytest.raises(GraphImportError) as exc_info:
        require_known_tables((*TABLE_RULES, "alembic_version", "generated_rogue_table"))
    assert exc_info.value.code == "unknown_table"
    assert exc_info.value.details == ("generated_rogue_table",)


def test_graph_id_catalogue_covers_schema_and_has_no_stale_entries() -> None:
    uncatalogued = uncatalogued_graph_id_columns(METADATA)
    assert not uncatalogued, f"uncatalogued graph-id columns: {uncatalogued}"
    stale = stale_catalogue_entries(METADATA)
    assert not stale, f"stale catalogue entries: {stale}"
    assert all(reason.strip() for reason in NOT_GRAPH_ID_COLUMNS.values())
    owners = set(GRAPH_ID_OWNERS.items())
    refs = {(ref.table, ref.column) for ref in GRAPH_ID_REFERENCES}
    excused = set(NOT_GRAPH_ID_COLUMNS)
    assert not (owners & excused)
    assert not (refs & excused)


def test_graph_id_catalogue_includes_every_0169_structured_and_receipt_column() -> None:
    sql = (_ROOT / "nora/infra/sql/migrations/versions/0169_source_coverage.sql").read_text(
        encoding="utf-8",
    )
    pairs = set(re.findall(r"\('([a-z_]+)',\s*'([a-z_]+)'\)", sql))
    # Every column checked by 0169 is classified either as a typed reference or authored text.
    expected = {
        pair for pair in pairs
        if pair[0] in METADATA.tables and pair[1] in METADATA.tables[pair[0]].c
    }
    classified = {(ref.table, ref.column) for ref in GRAPH_ID_REFERENCES} | set(
        NOT_GRAPH_ID_COLUMNS,
    )
    assert expected <= classified, sorted(expected - classified)
    typed_refs = {(ref.table, ref.column) for ref in GRAPH_ID_REFERENCES}
    assert {
        ("intention", "done_when"),
        ("intention", "holds_while"),
        ("intention", "drop_when"),
        ("intention", "trigger"),
        ("forget_request", "blocked"),
        ("graph_replay_receipt", "inputs"),
    } <= typed_refs


@pytest.mark.parametrize(
    ("case", "table_name", "column_factory", "add_fk", "expected_reason"),
    [
        ("fk_to_registry", "messages", lambda: sa.Column("extra_ref", sa.Text), True,
         "fk->registry"),
        ("graph_table_text", "claim", lambda: sa.Column("extra_note_id", sa.Text), False,
         "graph_area_column"),
        ("unit_text_array", "messages", lambda: sa.Column("extra_links", pg.ARRAY(sa.Text)), False,
         "unit_text_array"),
        ("unit_jsonb", "messages", lambda: sa.Column("extra_payload", pg.JSONB), False,
         "unit_json"),
        ("id_shaped_on_prod", "documents", lambda: sa.Column("source_graph_id", sa.Text), False,
         "graph_id_named"),
    ],
)
def test_catalogue_detector_fails_when_schema_gains_an_uncatalogued_id_column(
    case: str, table_name: str, column_factory, add_fk: bool, expected_reason: str,
) -> None:
    clone = sa.MetaData()
    for name in ("registry", table_name):
        METADATA.tables[name].to_metadata(clone)
    target = clone.tables[table_name]
    col = column_factory()
    target.append_column(col)
    if add_fk:
        target.append_constraint(
            sa.ForeignKeyConstraint([col.name, "unit"], ["registry.id", "registry.unit"]),
        )
    found = uncatalogued_graph_id_columns(clone)
    assert (table_name, col.name, expected_reason) in found, (case, found)


def test_extract_and_translate_cover_plain_array_receipt_blocked_and_structured_columns() -> None:
    old_id = "item:" + "1" * 64
    new_id = "item:" + "2" * 64
    id_map = {old_id: new_id}

    # Plain scalar
    edge_row = {"src_id": "claim:" + "a" * 32, "dst_id": old_id, "replaces": None}
    assert set(extract_references("edge", edge_row)) == {"claim:" + "a" * 32, old_id}
    translated, count = translate_row_references("edge", edge_row, id_map)
    assert translated["dst_id"] == new_id and count == 1

    # Array + blocked JSONB
    forget_row = {
        "targets": [old_id, "claim:" + "a" * 32],
        "blocked": [{"graph_id": old_id, "table": "social_item", "reason": "foreign_key"}],
    }
    assert set(extract_references("forget_request", forget_row)) == {old_id, "claim:" + "a" * 32}
    translated, count = translate_row_references("forget_request", forget_row, id_map)
    assert translated["targets"][0] == new_id
    assert translated["blocked"][0]["graph_id"] == new_id
    assert count == 2

    # Receipt JSONB keys
    receipt_row = {"inputs": {old_id: "digest-1"}}
    assert extract_references("graph_replay_receipt", receipt_row) == (old_id,)
    translated, count = translate_row_references("graph_replay_receipt", receipt_row, id_map)
    assert translated["inputs"] == {new_id: "digest-1"} and count == 1

    # Structured intention condition + trigger + claim content
    intention_row = {
        "done_when_form": "predicate",
        "done_when": {"graph_id": old_id, "path": ["state"], "equals": "ok"},
        "trigger": {
            "kind": "condition", "form": "predicate",
            "value": {"graph_id": old_id, "path": ["state"], "equals": "ok"},
        },
    }
    assert extract_references("intention", intention_row) == (old_id,)
    translated, count = translate_row_references("intention", intention_row, id_map)
    assert translated["done_when"]["graph_id"] == new_id
    assert translated["trigger"]["value"]["graph_id"] == new_id
    assert count == 2

    # Authored prose and identity_event text are NEVER treated as references or rewritten.
    claim_row = {"content": f"Discussed {old_id} and claim:not-a-real-ref in prose"}
    assert extract_references("claim", claim_row) == ()
    translated, count = translate_row_references("claim", claim_row, id_map)
    assert translated["content"] == claim_row["content"] and count == 0

    pass_row = {"content": [f"Mentioned {old_id} and edge:prose-token"]}
    assert extract_references("nora_pass_output", pass_row) == ()
    translated, count = translate_row_references("nora_pass_output", pass_row, id_map)
    assert translated["content"] == pass_row["content"] and count == 0

    identity_event_intention = {
        "done_when_form": "identity_event",
        "done_when": {"identity_id": "p1", "platform": "signal", "room": "r1", "text": old_id},
        "trigger": {
            "kind": "condition", "form": "identity_event",
            "value": {"identity_id": "p1", "platform": "signal", "room": "r1", "text": old_id},
        },
    }
    assert extract_references("intention", identity_event_intention) == ()
    translated, count = translate_row_references("intention", identity_event_intention, id_map)
    assert translated == identity_event_intention and count == 0

    # item_about_edge_id matches Postgres formula
    assert item_about_edge_id(old_id, "u:identity:alice").startswith("item-about:")
    assert item_about_edge_id(old_id, "u:identity:alice") != item_about_edge_id(
        new_id, "u:identity:alice",
    )
