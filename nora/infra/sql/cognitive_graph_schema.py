"""Cognitive Graph tables, shared row planes and registration constraints."""

from __future__ import annotations

from collections.abc import Iterator
from typing import get_args

import sqlalchemy as sa
from pgvector.sqlalchemy import HALFVEC
from sqlalchemy.dialects import postgresql as pg

from nora.domain.graph_registration import SourceKind, identities_column
from nora.infra.sql import activity_schema
from nora.infra.sql.graph_deed_schema import attach_deed_keys, graph_deed_table
from nora.infra.sql.graph_exchange_schema import attach_exchange_keys, graph_exchange_table
from nora.infra.sql.graph_replay_schema import GRAPH_REPLAY_RECEIPT as GRAPH_REPLAY_RECEIPT
from nora.infra.sql.graph_revocation_schema import (
    GRAPH_AGGREGATE_REVOCATION as GRAPH_AGGREGATE_REVOCATION,
)
from nora.infra.sql.graph_revocation_schema import (
    GRAPH_CLAIM_REVOCATION as GRAPH_CLAIM_REVOCATION,
)
from nora.infra.sql.graph_revocation_schema import (
    GRAPH_RESTORE_REVOCATION as GRAPH_RESTORE_REVOCATION,
)
from nora.infra.sql.graph_stimulus_schema import (
    graph_stimulus_claim_table,
    graph_stimulus_table,
    pending_pass_stimulus_table,
)
from nora.infra.sql.graph_time_schema import attach_time_keys
from nora.infra.sql.intention_verdict_schema import (
    attach_verdict_constraints,
    intention_verdict_table,
)
from nora.infra.sql.lesson_tally_schema import attach_lesson_tally_constraints, lesson_tally_table
from nora.infra.sql.media_item_schema import media_item_table
from nora.infra.sql.person_act_schema import attach_person_act_keys, person_act_tables
from nora.infra.sql.presence_event_schema import attach_presence_event_key, presence_event_table
from nora.infra.sql.schema import (
    EMBEDDING_DIMENSIONS,
    EMBEDDING_INDEXED_DIMENSIONS,
    METADATA,
    ROW_HISTORY,
)

INTENTION_VERDICT = intention_verdict_table(METADATA)
LESSON_TALLY = lesson_tally_table(METADATA)
GRAPH_STIMULUS = graph_stimulus_table(METADATA)
PENDING_PASS_STIMULUS = pending_pass_stimulus_table(METADATA)
GRAPH_STIMULUS_CLAIM = graph_stimulus_claim_table(METADATA)
MEDIA_ITEM = media_item_table(METADATA)

def _planes(
    basis_check: str, state_check: str, kind: str, *,
    table: str | None = None, row_id: str = "id",
) -> list[sa.schema.SchemaItem]:
    """The columns and rules every row and edge carries under one shape."""
    table = f"{table}_graph" if table else kind
    return [
        sa.Column(row_id, sa.Text, nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("basis", sa.Text, nullable=False),
        sa.Column("reasoning", sa.Text),
        sa.Column("confidence", sa.Text),
        sa.Column("unit", sa.Text, nullable=False),
        sa.Column("origin_room", sa.Text),
        sa.Column("identities", pg.ARRAY(sa.Text), nullable=False, server_default="{}"),
        sa.Column("lineage", pg.JSONB(none_as_null=True), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("exposure", sa.Text, nullable=False),
        sa.Column("writer", sa.Text, nullable=False),
        sa.Column("occasion", sa.Text),
        sa.Column("pass", sa.Text),
        sa.Column("trace", sa.Text),
        sa.Column("model", sa.Text),
        sa.Column("rev_code", sa.Text),
        sa.Column("rev_instruction", sa.Text),
        sa.Column("rev_skill", sa.Text),
        sa.Column("rev_config", sa.Text),
        sa.Column("rev_identity", sa.Text),
        sa.Column("rev_policy", sa.Text),
        sa.Column("occurred_at", sa.DateTime(timezone=True)),
        sa.Column("asserted_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("valid_from", sa.DateTime(timezone=True)),
        sa.Column("valid_to", sa.DateTime(timezone=True)),
        sa.Column("replaces", sa.Text),
        sa.Column("state", sa.Text, nullable=False),
        sa.CheckConstraint(f"kind = '{kind}'", name=f"ck_{table}_kind"),
        sa.CheckConstraint(basis_check, name=f"ck_{table}_basis"),
        sa.CheckConstraint(state_check, name=f"ck_{table}_state"),
        sa.CheckConstraint(
            "exposure IN ('external', 'location', 'internal', 'operator')",
            name=f"ck_{table}_exposure",
        ),
        sa.CheckConstraint(
            "reasoning IS NULL OR reasoning IN ('told', 'deduced', 'induced', 'abduced')",
            name=f"ck_{table}_reasoning",
        ),
        sa.CheckConstraint(
            "confidence IS NULL OR confidence IN ('low', 'medium', 'high')",
            name=f"ck_{table}_confidence",
        ),
        sa.CheckConstraint(
            "(basis = 'inferred') = (reasoning IS NOT NULL AND confidence IS NOT NULL)",
            name=f"ck_{table}_inferred_detail",
        ),
        sa.ForeignKeyConstraint(
            [row_id, "unit", "kind"],
            ["registry.id", "registry.unit", "registry.kind"],
            name=f"fk_{table}_registry",
        ),
        sa.ForeignKeyConstraint(
            ["replaces", "unit", "kind"],
            ["registry.id", "registry.unit", "registry.kind"],
            name=f"fk_{table}_replaces",
        ),
        sa.UniqueConstraint("replaces", name=f"uq_{table}_replaces"),
    ]


REGISTRY = sa.Table(
    "registry",
    METADATA,
    sa.Column("id", sa.Text, nullable=False),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("state", sa.Text, nullable=False, server_default="live"),
    sa.Column(
        "registered_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.func.now(),
    ),
    sa.Column("content_hash", sa.Text),
    sa.Column("tombstoned_at", sa.DateTime(timezone=True)),
    sa.Column("occurred_at", sa.DateTime(timezone=True)),
    sa.Column("table_name", sa.Text),
    sa.PrimaryKeyConstraint("id", "unit", name="pk_registry"),
    sa.UniqueConstraint("id", "unit", "kind", name="uq_registry_id_unit_kind"),
    sa.CheckConstraint(
        "kind IN ('entity', 'item', 'aggregate', 'claim', 'intention', 'edge')",
        name="ck_registry_kind",
    ),
    sa.CheckConstraint("state IN ('live', 'tombstoned')", name="ck_registry_state"),
    sa.CheckConstraint(
        "state <> 'tombstoned' OR content_hash IS NOT NULL",
        name="ck_registry_tombstone_hash",
    ),
    sa.CheckConstraint(
        "(state = 'tombstoned') = (tombstoned_at IS NOT NULL)",
        name="ck_registry_tombstone_at",
    ),
)

# Replay preparation also runs before `0169_source_coverage`, where readings are registered.
REPLAY_REGISTRY_RANGE = sa.text(
    "kind = 'item' AND state = 'live' AND table_name IS DISTINCT FROM 'source_health'"
)
sa.Index("idx_q_registry_ready", REGISTRY.c.unit, REGISTRY.c.id,
         postgresql_where=REPLAY_REGISTRY_RANGE)

EXPIRED_COVERAGE = sa.Table(
    "expired_coverage", METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("source", sa.Text, nullable=False),
    sa.Column("identity", sa.Text),
    sa.Column("from", sa.DateTime(timezone=True), nullable=False),
    sa.Column("to", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint('"from" <= "to"', name="ck_expired_coverage_order"),
)
sa.Index("idx_expired_coverage_unit_to", EXPIRED_COVERAGE.c.unit, EXPIRED_COVERAGE.c["to"])

ENTITY = sa.Table(
    "entity",
    METADATA,
    *_planes(
        "basis IN ('computed', 'inferred')",
        "state IN ('admitted', 'merged', 'retired', 'tombstoned')",
        "entity",
    ),
    sa.Column("name", sa.Text),
    sa.Column("aliases", pg.ARRAY(sa.Text)),
    sa.Column("pointer_kind", sa.Text),
    sa.Column("pointer_ref", sa.Text),
    sa.Column("source_ref_kind", sa.Text),
    sa.Column("source_ref_value", sa.Text),
    sa.PrimaryKeyConstraint("id", "unit", name="pk_entity"),
    sa.CheckConstraint(
        "state = 'tombstoned' OR name IS NOT NULL", name="ck_entity_name"
    ),
    sa.CheckConstraint(
        "pointer_kind IS NULL OR pointer_kind IN ('identity', 'room', 'unit', 'nora', 'source')",
        name="ck_entity_pointer_kind",
    ),
    sa.CheckConstraint(
        "(pointer_kind IS NULL) = (pointer_ref IS NULL)", name="ck_entity_pointer_pair"
    ),
    sa.CheckConstraint(
        "pointer_kind IS NULL OR basis = 'computed'", name="ck_entity_pointer_basis"
    ),
    sa.CheckConstraint(
        f"source_ref_kind IS NULL OR source_ref_kind IN {get_args(SourceKind)!r}",
        name="ck_entity_source_ref_kind",
    ),
    sa.CheckConstraint(
        "(source_ref_kind IS NULL) = (source_ref_value IS NULL)", name="ck_entity_source_ref_pair",
    ),
)

CLAIM = sa.Table(
    "claim",
    METADATA,
    *_planes(
        "basis IN ('inferred')",
        "state IN ('live', 'superseded', 'hidden', 'awaiting_weighing', 'retired',"
        " 'tombstoned')",
        "claim",
    ),
    sa.Column("part", sa.Text, nullable=False),
    sa.Column("content", pg.JSONB(none_as_null=True)),
    sa.Column("prediction", sa.Text),
    sa.Column("window_end", sa.DateTime(timezone=True)),
    sa.Column("grade", sa.Text),
    *(sa.Column(name, sa.Text) for name in ("title", "summary", "attribute", "value")),
    # What a situation asks of people, and the part of the day it begins on without an hour.
    sa.Column("sort", sa.Text), sa.Column("part_of_day", sa.Text),
    sa.Column("places", pg.JSONB(none_as_null=True)),  # where a plan takes place
    # The day a situation has to be done by, and who owes it to whom: a person's id or `nora`.
    sa.Column("due", sa.Date), sa.Column("owed_by", sa.Text), sa.Column("owed_to", sa.Text),
    # When the reviser last looked at it for a missing part, whether or not it found one.
    sa.Column("parts_checked_at", sa.DateTime(timezone=True)),
    sa.PrimaryKeyConstraint("id", "unit", name="pk_claim"),
    sa.CheckConstraint(
        "part IN ('fact', 'trait', 'guess', 'lesson', 'situation', 'grade', 'skill', 'sighting')",
        name="ck_claim_part",
    ),
    sa.CheckConstraint("state = 'tombstoned' OR content IS NOT NULL", name="ck_claim_content"),
    sa.CheckConstraint(
        "state = 'tombstoned' OR part <> 'guess' "
        "OR (prediction IS NOT NULL AND window_end IS NOT NULL)", name="ck_claim_guess"),
    sa.CheckConstraint("part = 'guess' OR (prediction IS NULL AND window_end IS NULL)",
                       name="ck_claim_non_guess"),
    sa.CheckConstraint(
        "CASE WHEN part = 'grade' AND state <> 'tombstoned' THEN grade IS NOT NULL AND grade IN "
        "('confirmed', 'refuted', 'expired', 'holds', 'weakened') ELSE grade IS NULL END",
        name="ck_claim_grade"),
    # Which words an attribute is said in is the code's to know, never the database's.
    sa.CheckConstraint(
        "(attribute IS NULL) = (value IS NULL) AND (attribute IS NULL OR part = 'fact')",
        name="ck_claim_attribute"),
    sa.CheckConstraint("sort IS NULL OR (part = 'situation' AND sort IN ('plan', 'question', "
                       "'ongoing', 'noticed'))", name="ck_claim_sort"),
    sa.CheckConstraint(
        "part_of_day IS NULL OR (part = 'situation' AND valid_from IS NOT NULL AND part_of_day "
        "IN ('morning', 'afternoon', 'evening', 'night'))", name="ck_claim_part_of_day"),
    sa.CheckConstraint("places IS NULL OR part = 'situation'", name="ck_claim_places"),
    sa.CheckConstraint(
        "part = 'situation' OR (due IS NULL AND owed_by IS NULL AND owed_to IS NULL)",
        name="ck_claim_owed"),
)

INTENTION = sa.Table(
    "intention",
    METADATA,
    *_planes(
        "basis IN ('committed')",
        "state IN ('open', 'ended', 'superseded', 'tombstoned')",
        "intention",
    ),
    sa.Column("owner", sa.Text, nullable=False),
    sa.Column("owed_to", sa.Text, nullable=False),
    sa.Column("form", sa.Text, nullable=False),
    sa.Column("content", sa.Text),
    sa.Column("done_when_form", sa.Text),
    sa.Column("done_when", pg.JSONB(none_as_null=True)),
    sa.Column("holds_while_form", sa.Text),
    sa.Column("holds_while", pg.JSONB(none_as_null=True)),
    sa.Column("drop_when_form", sa.Text),
    sa.Column("drop_when", pg.JSONB(none_as_null=True)),
    sa.Column("deadline", sa.DateTime(timezone=True)),
    sa.Column("review_time", sa.DateTime(timezone=True)),
    sa.Column("delivery_mode", sa.Text, nullable=False),
    sa.Column("trigger", pg.JSONB(none_as_null=True)),
    sa.Column("ending", sa.Text),
    sa.Column("ended_at", sa.DateTime(timezone=True)),
    sa.Column("date_moves", sa.Integer, nullable=False, server_default="0"),
    sa.Column("event", pg.JSONB(none_as_null=True)),
    sa.PrimaryKeyConstraint("id", "unit", name="pk_intention"),
    sa.CheckConstraint("date_moves >= 0", name="ck_intention_date_moves"),
    sa.CheckConstraint("event IS NULL OR jsonb_typeof(event) = 'object'", "ck_intention_event"),
    sa.CheckConstraint("form IN ('achieve', 'maintain')", name="ck_intention_form"),
    sa.CheckConstraint(
        "done_when_form IS NULL OR done_when_form IN "
        "('act_event', 'identity_event', 'predicate', 'untyped')",
        name="ck_intention_done_when_form",
    ),
    sa.CheckConstraint(
        "holds_while_form IS NULL OR holds_while_form IN "
        "('act_event', 'identity_event', 'predicate', 'deadline', 'untyped')",
        name="ck_intention_holds_while_form",
    ),
    sa.CheckConstraint(
        "drop_when_form IS NULL OR drop_when_form IN "
        "('act_event', 'identity_event', 'predicate', 'deadline', 'untyped')",
        name="ck_intention_drop_when_form",
    ),
    sa.CheckConstraint(
        "state = 'tombstoned' OR (form = 'achieve') = (done_when_form IS NOT NULL)",
        name="ck_intention_form_pair",
    ),
    sa.CheckConstraint(
        "state = 'tombstoned' "
        "OR (done_when_form IS NULL) <> (holds_while_form IS NULL)",
        name="ck_intention_condition_pair",
    ),
    sa.CheckConstraint("(done_when_form IS NULL) = (done_when IS NULL)", "ck_intention_done_pair"),
    sa.CheckConstraint(
        "(holds_while_form IS NULL) = (holds_while IS NULL)",
        name="ck_intention_holds_pair",
    ),
    sa.CheckConstraint(
        "(drop_when_form IS NULL) = (drop_when IS NULL)", name="ck_intention_drop_pair"
    ),
    sa.CheckConstraint(
        "state = 'tombstoned' OR done_when_form <> 'untyped' OR deadline IS NOT NULL",
        name="ck_intention_untyped_deadline",
    ),
    sa.CheckConstraint(
        "state = 'tombstoned' OR holds_while_form <> 'untyped' "
        "OR (drop_when_form IS NOT NULL AND drop_when_form = 'deadline')",
        name="ck_intention_untyped_drop",
    ),
    sa.CheckConstraint(
        "delivery_mode IN ('choose_moment', 'when_it_comes_up')",
        name="ck_intention_delivery_mode",
    ),
    sa.CheckConstraint(
        "state = 'tombstoned' "
        "OR (delivery_mode = 'choose_moment') = (trigger IS NOT NULL)",
        name="ck_intention_trigger",
    ),
    sa.CheckConstraint(
        "form <> 'achieve' OR ending IS NULL "
        "OR ending IN ('achieved', 'dropped', 'leaked', 'unknown')",
        name="ck_intention_achieve_ending",
    ),
    sa.CheckConstraint(
        "form <> 'maintain' OR ending IS NULL OR ending IN ('ceased', 'dropped')",
        name="ck_intention_maintain_ending",
    ),
    sa.CheckConstraint(
        "(ending IS NULL) = (ended_at IS NULL)", name="ck_intention_ended_pair"
    ),
    sa.CheckConstraint(
        "state = 'tombstoned' "
        "OR (state = 'ended') = (ending IS NOT NULL AND ended_at IS NOT NULL)",
        name="ck_intention_ended",
    ),
)

EDGE = sa.Table(
    "edge",
    METADATA,
    *_planes(
        "basis IN ('observed', 'computed', 'inferred', 'committed')",
        "state IN ('live', 'superseded', 'retired', 'tombstoned')",
        "edge",
    ),
    sa.Column("type", sa.Text, nullable=False),
    sa.Column("src_id", sa.Text, nullable=False),
    sa.Column("dst_id", sa.Text, nullable=False),
    sa.PrimaryKeyConstraint("id", "unit", name="pk_edge"),
    sa.CheckConstraint(
        "type IN ('cites', 'about', 'draws_on', 'rests_on', 'serves', 'watches',"
        " 'closed_by', 'merged_into', 'grades', 'carries')",
        name="ck_edge_type",
    ),
    sa.ForeignKeyConstraint(
        ["src_id", "unit"], ["registry.id", "registry.unit"], name="fk_edge_src"
    ),
    sa.ForeignKeyConstraint(
        ["dst_id", "unit"], ["registry.id", "registry.unit"], name="fk_edge_dst"
    ),
)
sa.Index("idx_edge_src", EDGE.c.src_id, EDGE.c.type)
sa.Index("idx_edge_dst", EDGE.c.dst_id, EDGE.c.type)


GRAPH_SEARCH_PLANES = (
    "table_name", "state", "exposure", "origin_room", "identities",
    "lineage", "occurred_at", "asserted_at", "valid_from", "valid_to",
)

GRAPH_SEARCH = sa.Table(
    "graph_search",
    METADATA,
    sa.Column("graph_id", sa.Text, nullable=False),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column("text", sa.Text, nullable=False),
    sa.Column("embedding", HALFVEC(EMBEDDING_DIMENSIONS)),
    sa.Column("embedding_model", sa.Text),
    sa.Column("embedded_at", sa.BigInteger),
    sa.Column("embed_attempts", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column("embed_error", sa.Text),
    sa.Column("embed_input", sa.Text),
    sa.Column("table_name", sa.Text),
    sa.Column("state", sa.Text),
    sa.Column("exposure", sa.Text),
    sa.Column("origin_room", sa.Text),
    sa.Column("identities", pg.ARRAY(sa.Text)),
    sa.Column("lineage", pg.JSONB),
    sa.Column("occurred_at", sa.DateTime(timezone=True)),
    sa.Column("asserted_at", sa.DateTime(timezone=True)),
    sa.Column("valid_from", sa.DateTime(timezone=True)),
    sa.Column("valid_to", sa.DateTime(timezone=True)),
    sa.Column("embedding_prefix", HALFVEC(EMBEDDING_INDEXED_DIMENSIONS)),
    sa.Column("lineage_room", sa.Text),
    sa.PrimaryKeyConstraint("graph_id", "unit", name="pk_graph_search"),
    sa.ForeignKeyConstraint(
        ["graph_id", "unit"], ["registry.id", "registry.unit"], name="fk_graph_search_registry",
    ),
    sa.CheckConstraint(
        "lineage_room IS NOT NULL AND lineage_room = nora_graph_lineage_room(lineage)",
        name="ck_graph_search_lineage_room",
    ),
    sa.CheckConstraint(
        "embed_input IS NULL OR embed_input IN ('text', 'bytes')",
        name="ck_graph_search_embed_input",
    ),
)
sa.Index("idx_graph_search_scope", GRAPH_SEARCH.c.unit, GRAPH_SEARCH.c.exposure,
         GRAPH_SEARCH.c.origin_room, GRAPH_SEARCH.c.occurred_at, GRAPH_SEARCH.c.graph_id)
sa.Index(
    "idx_graph_search_vector_room_time", GRAPH_SEARCH.c.unit, GRAPH_SEARCH.c.embedding_model,
    GRAPH_SEARCH.c.lineage_room,
    sa.func.coalesce(GRAPH_SEARCH.c.occurred_at, GRAPH_SEARCH.c.asserted_at).desc(),
    GRAPH_SEARCH.c.graph_id, postgresql_include=["occurred_at", "asserted_at"],
    postgresql_where=GRAPH_SEARCH.c.embedding.is_not(None),
)
sa.Index(
    "idx_graph_search_lexical_room_time", GRAPH_SEARCH.c.unit, GRAPH_SEARCH.c.lineage_room,
    sa.func.coalesce(GRAPH_SEARCH.c.occurred_at, GRAPH_SEARCH.c.asserted_at).desc(),
    GRAPH_SEARCH.c.graph_id, postgresql_include=["occurred_at", "asserted_at"],
    postgresql_where=GRAPH_SEARCH.c.table_name.is_not(None),
)

sa.Index(
    "idx_graph_search_text_trgm", GRAPH_SEARCH.c.text,
    postgresql_using="gin", postgresql_ops={"text": "gin_trgm_ops"},
)
sa.Index(
    "idx_graph_search_embedding_256",
    sa.cast(
        sa.func.subvector(GRAPH_SEARCH.c.embedding, 1, EMBEDDING_INDEXED_DIMENSIONS),
        HALFVEC(EMBEDDING_INDEXED_DIMENSIONS),
    ).label("embedding_256"),
    postgresql_using="hnsw",
    postgresql_ops={"embedding_256": "halfvec_cosine_ops"},
)


WATCH_RESULT = sa.Table(
    "watch_result", METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
    sa.Column("watch_edge", sa.Text, nullable=False),
    sa.Column("content_hash", sa.Text, nullable=False),
)

PRESENCE_EVENT = presence_event_table(METADATA)

FORGET_REQUEST, DISPUTE, INTENTION_STOP = person_act_tables(METADATA)

CLAIM_SUPPORT = sa.Table(
    "claim_support", METADATA,
    sa.Column("claim_id", sa.Text, nullable=False),
    sa.Column("support_count", sa.Integer, nullable=False),
    sa.Column("last_evidenced_at", sa.DateTime(timezone=True)),
    sa.CheckConstraint(
        "support_count >= 0 AND ((support_count = 0) = (last_evidenced_at IS NULL))",
        name="ck_claim_support_tally",
    ),
)


NORA_ACT = sa.Table(
    "nora_act", METADATA,
    sa.Column("id", sa.Text, primary_key=True),
    sa.Column("executor", sa.Text, nullable=False),
    sa.Column("trigger_id", sa.Text, nullable=False),
    sa.Column("ordinal", sa.Integer, nullable=False),
    sa.Column("act_kind", sa.Text, nullable=False),
    sa.Column("destination", sa.Text, nullable=False),
    sa.Column("authority_identity", sa.Text),
    sa.Column("authority_intention", sa.Text),
    sa.Column("fulfils", sa.Boolean),
    sa.Column("guarantee", sa.Text, nullable=False),
    sa.Column("idempotency_key", sa.Text),
    sa.CheckConstraint("ordinal >= 0", name="ck_nora_act_ordinal"),
    sa.CheckConstraint(
        "act_kind IN ('delivery', 'effect', 'delegation')", name="ck_nora_act_act_kind",
    ),
    sa.CheckConstraint(
        "guarantee IN ('idempotent_effect', 'read_back', 'unknown')",
        name="ck_nora_act_guarantee",
    ),
    sa.CheckConstraint(
        "(guarantee = 'idempotent_effect') = (idempotency_key IS NOT NULL)",
        name="ck_nora_act_key",
    ),
)

NORA_ACT_OUTCOME = sa.Table(
    "nora_act_outcome", METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
    sa.Column("act_id", sa.Text, sa.ForeignKey("nora_act.id", name="fk_nora_act_outcome_id"),
              nullable=False),
    sa.Column("verdict", sa.Text, nullable=False),
    sa.Column("result", pg.JSONB(none_as_null=True)),
    sa.CheckConstraint(
        "verdict IN ('done', 'failed', 'uncertain')", name="ck_nora_act_outcome_verdict",
    ),
)

NORA_PASS_OUTPUT = sa.Table(
    "nora_pass_output", METADATA,
    sa.Column("id", sa.Text, primary_key=True),
    sa.Column("output_kind", sa.Text, nullable=False),
    sa.Column("silence_reason", sa.Text),
    sa.Column("recheck_reason", sa.Text),
    sa.Column("authority_intention", sa.Text),
    sa.Column("content", pg.JSONB(none_as_null=True)),
    sa.CheckConstraint(
        "output_kind IN ('expression', 'silence', 'tool_call', 'failure',"
        " 'handoff_note', 'deed_answer', 'lost_tool', 'started')",
        name="ck_nora_pass_output_kind",
    ),
    sa.CheckConstraint(
        "(output_kind <> 'silence') = (content IS NOT NULL)", name="ck_nora_pass_output_content",
    ),
)

_ITEM_WRITERS = {
    "activity_event": ("SqlActivityStore", "external"),
    "messages": ("SqlRecordStore", "external"),
    "media_item": ("SqlRecordStore", "external"),
    "message_edit": ("SqlRecordStore", "external"),
    "message_reaction": ("SqlRecordStore", "external"),
    "message_delete": ("SqlRecordStore", "external"),
    "fetched_pages": ("SqlFetchedPageStore", "external"),
    "social_item": ("SqlSocialStreamStore", "external"),
    "social_item_count": ("SqlSocialStreamStore", "external"),
    "social_item_state": ("SqlSocialStreamStore", "external"),
    "social_poll": ("SqlSocialStreamStore", "external"),
    "platform_observation": ("SqlObservationStore", "external"),
    "presence_event": ("SqlMobilityStore", "location"),
    "watch_result": ("SqlWatchResults", "internal"),
    "nora_act": ("SqlActStore", "internal"),
    "nora_act_outcome": ("SqlActStore", "internal"),
    "nora_pass_output": ("SqlActStore", "internal"),
    "computer_events": ("SqlComputerEventStore", "internal"),
    "tool_call_log": ("SqlToolCallLogStore", "internal"),
    "forget_request": ("SqlMemoryIntake", "internal"),
    "dispute": ("SqlMemoryIntake", "internal"),
    "intention_stop": ("SqlThreadStops", "internal"),
}

GRAPH_DEED = graph_deed_table(METADATA)
GRAPH_EXCHANGE = graph_exchange_table(METADATA)

_AGGREGATE_WRITERS = {
    "activity_session": ("SqlActivityStore", "external"),
    "rollup_coplay": ("SqlActivityStore", "external"),
    "graph_deed": ("SqlActStore", "internal"),
    "graph_exchange": ("SqlExchanges", "external"),
    "presence_stays": ("SqlMobilityStore", "location"),
    "presence_trips": ("SqlMobilityStore", "location"),
    "presence_derived_places": ("SqlMobilityStore", "location"),
    "presence_occupancy": ("SqlMobilityStore", "location"),
    "presence_place_rhythm": ("SqlMobilityStore", "location"),
    "presence_corridors": ("SqlMobilityStore", "location"),
    "rollup_colocation": ("SqlRollupStore", "location"),
    "rollup_outing": ("SqlRollupStore", "location"),
    "rollup_response": ("SqlRollupStore", "external"),
    "rollup_tie": ("SqlRollupStore", "internal"),
    "rollup_daybook": ("SqlRollupStore", "internal"),
    "presence_places": ("PresenceStore", "location"),
    "platform_object_state": ("SqlObservationStore", "external"),
    "claim_support": ("SqlClaimSupport", "internal"),
    "intention_verdict": ("SqlIntentionVerification", "internal"),
    "lesson_tally": ("SqlLessonTally", "internal"),
}

_SCOPED_ONLY = frozenset({
    "activity_event", "activity_session", "rollup_coplay",
    "forget_request", "dispute", "intention_stop", "claim_support", "intention_verdict",
    "lesson_tally", "graph_deed", "graph_exchange",
})


def _observed_tables() -> Iterator[tuple[str, str, str, str, str]]:
    for kind, basis, writers in (
        ("item", "observed", _ITEM_WRITERS),
        ("aggregate", "computed", _AGGREGATE_WRITERS),
    ):
        for name, (writer, exposure) in writers.items():
            yield name, kind, basis, writer, exposure


def _registration_planes(
    table: str, kind: str, basis: str, writer: str, exposure: str,
) -> Iterator[sa.schema.SchemaItem]:
    for field in _planes(
        f"basis = '{basis}'", "state IN ('live', 'tombstoned')", kind,
        table=table, row_id="graph_id",
    ):
        if isinstance(field, sa.Column):
            if field.name == "unit" and table.startswith("rollup_"):
                continue
            if field.name == "identities" and identities_column(table) != field.name:
                continue
            if field.name in {"unit", "graph_id"} and table not in _SCOPED_ONLY:
                field.nullable = True
            defaults = {
                "kind": kind, "basis": basis, "writer": writer,
                "exposure": exposure, "state": "live",
            }
            if field.name in defaults:
                field.server_default = sa.DefaultClause(defaults[field.name])
        yield field
    yield sa.CheckConstraint(
        "(unit IS NULL) = (graph_id IS NULL)",
        name=f"ck_{table}_graph_pair",
        postgresql_not_valid=table not in _SCOPED_ONLY | {
            "nora_act", "nora_act_outcome", "nora_pass_output", "watch_result",
        },
    )


def _attach_registration_planes() -> None:
    for name, kind, basis, writer, exposure in _observed_tables():
        table = METADATA.tables[name]
        for field in _registration_planes(name, kind, basis, writer, exposure):
            if isinstance(field, sa.Column):
                table.append_column(field)
            elif isinstance(field, sa.Constraint):
                table.append_constraint(field)


sa.Index("idx_forget_request_targets", FORGET_REQUEST.c.targets, postgresql_using="gin")


for _log in ("computer_events", "tool_call_log"):
    METADATA.tables[_log].append_column(sa.Column("act_id", sa.Text))

_attach_registration_planes()

activity_schema.attach_keys()
attach_deed_keys(GRAPH_DEED)
attach_exchange_keys(GRAPH_EXCHANGE)
attach_presence_event_key(PRESENCE_EVENT)

for _source_name, *_definition in _observed_tables():
    _source = METADATA.tables[_source_name]
    sa.Index(f"idx_q_{_source_name}_graph", _source.c.unit, _source.c.graph_id)

for _endpoint in ("src_id", "dst_id"):
    sa.Index(f"idx_q_edge_{_endpoint}_time", EDGE.c.unit, EDGE.c[_endpoint],
             EDGE.c.type, EDGE.c.occurred_at, EDGE.c.id)

for _source_name in ("messages", "nora_pass_output", "intention", "claim", "watch_result"):
    _source = METADATA.tables[_source_name]
    _id = _source.c.graph_id if "graph_id" in _source.c else _source.c.id
    sa.Index(f"idx_q_{_source_name}_room_time", _source.c.unit, _source.c.origin_room,
             _source.c.occurred_at, _id)

sa.Index(
    "idx_q_messages_subjects", METADATA.tables["messages"].c.identities, postgresql_using="gin",
)
sa.Index("idx_q_claim_review", CLAIM.c.unit, CLAIM.c.state, CLAIM.c.valid_to, CLAIM.c.id)
sa.Index(
    "idx_q_due_guess_window", CLAIM.c.unit, CLAIM.c.window_end, CLAIM.c.id,
    postgresql_where=sa.text("part = 'guess' AND state IN ('live', 'awaiting_weighing')"),
)
sa.Index("idx_q_live_skill", CLAIM.c.unit, CLAIM.c.asserted_at.desc(), CLAIM.c.id,
         postgresql_where=sa.text("part = 'skill' AND state = 'live'"))
sa.Index("idx_q_live_situation", CLAIM.c.unit, CLAIM.c.id, CLAIM.c.valid_to,
         postgresql_where=sa.text("part = 'situation' AND state = 'live'"))
sa.Index("idx_q_intention_review", INTENTION.c.unit, INTENTION.c.state,
         INTENTION.c.review_time, INTENTION.c.id)
sa.Index("idx_q_entity_pointer", ENTITY.c.unit, ENTITY.c.pointer_kind, ENTITY.c.pointer_ref)
sa.Index(
    "idx_q_history_graph_at", ROW_HISTORY.c.table_name,
    sa.text("(image ->> 'unit')"), sa.text("(coalesce(image ->> 'graph_id', image ->> 'id'))"),
    ROW_HISTORY.c.recorded_at,
)

attach_verdict_constraints(INTENTION_VERDICT)
attach_lesson_tally_constraints(LESSON_TALLY)

for _key in ("unit", "graph_id"):
    WATCH_RESULT.c[_key].nullable = False
attach_person_act_keys(DISPUTE, INTENTION_STOP)
CLAIM_SUPPORT.append_constraint(sa.PrimaryKeyConstraint("claim_id", "unit"))
CLAIM_SUPPORT.append_constraint(sa.ForeignKeyConstraint(
    ["claim_id", "unit"], ["claim.id", "claim.unit"], name="fk_claim_support_claim",
))
WATCH_RESULT.append_constraint(sa.ForeignKeyConstraint(
    ["watch_edge", "unit"], ["edge.id", "edge.unit"], name="fk_watch_result_edge",
))
sa.Index(
    "idx_watch_result_latest", WATCH_RESULT.c.unit, WATCH_RESULT.c.watch_edge, WATCH_RESULT.c.id,
)

NORA_ACT.append_constraint(sa.UniqueConstraint("id", "unit", name="uq_nora_act_id_unit"))
sa.Index("idx_document_act_destination", NORA_ACT.c.destination,
         postgresql_where=NORA_ACT.c.executor == "document.write")
sa.Index("idx_nora_act_pass", NORA_ACT.c.unit, NORA_ACT.c["pass"])
sa.Index("uq_nora_act_executor_key", NORA_ACT.c.executor, NORA_ACT.c.idempotency_key, unique=True)
sa.Index("idx_nora_act_outcome_act", NORA_ACT_OUTCOME.c.act_id, NORA_ACT_OUTCOME.c.id)
sa.Index("idx_nora_pass_output_pass", NORA_PASS_OUTPUT.c.unit, NORA_PASS_OUTPUT.c["pass"])
for _name in ("nora_act_outcome", "computer_events", "tool_call_log"):
    _table = METADATA.tables[_name]
    _table.append_constraint(sa.ForeignKeyConstraint(
        ["act_id", "unit"], ["nora_act.id", "nora_act.unit"], name=f"fk_{_name}_act",
    ))

sa.Index(
    "uq_social_item_key", METADATA.tables["social_item"].c.network,
    METADATA.tables["social_item"].c.item_id, METADATA.tables["social_item"].c.unit,
    unique=True, postgresql_nulls_not_distinct=True,
)


METADATA.tables["presence_places"].append_constraint(
    sa.UniqueConstraint(
        "circle_id",
        "place_id",
        "unit",
        name="uq_presence_places_unit",
        postgresql_nulls_not_distinct=True,
    )
)


METADATA.tables["platform_object_state"].append_constraint(
    sa.UniqueConstraint(
        "platform", "account_key", "conversation_id", "thread", "source_kind", "object_ref",
        "unit", name="uq_platform_object_state_object", postgresql_nulls_not_distinct=True,
    )
)


_TOMBSTONE_NULLABLE = {
    "presence_places": ("name", "lat", "lng"),
    "fetched_pages": ("blob_key", "provenance"),
    "platform_object_state": ("source_state", "coverage"),
    "platform_observation": ("payload", "coverage"),
    "presence_corridors": ("sequence", "sample_count"),
    "presence_derived_places": ("lat", "lng", "radius_m", "place_confidence"),
    "presence_occupancy": ("dwell_ms",),
    "presence_place_rhythm": ("sample_count",),
    "presence_stays": ("lat", "lng", "radius_m", "fix_count"),
    "presence_trips": ("distance_m", "avg_speed_kmh", "fix_count"),
    "rollup_colocation": ("lat", "lng", "radius_m", "at_home_of", "homes_unknown", "stay_count"),
    "rollup_daybook": (
        "stays",
        "stay_ms",
        "home_ms",
        "colocation_ms",
        "with_persons",
        "outings",
        "rooms",
        "messages",
        "reactions",
    ),
    "rollup_outing": ("lat", "lng"),
    "rollup_response": (
        "replies", "reactions", "edits", "follows", "responders", "named_persons", "outcome",
    ),
    "rollup_tie": (
        "replies_ab", "replies_ba", "mentions_ab", "mentions_ba",
        "reactions_ab", "reactions_ba", "colocation_ms",
    ),
}


def _live_content_check(columns: tuple[str, ...]) -> str:
    expr = " AND ".join(f"{column} IS NOT NULL" for column in columns)
    return f"state = 'tombstoned' OR ({expr})"


for _table_name, _columns in _TOMBSTONE_NULLABLE.items():
    _target = METADATA.tables[_table_name]
    for _column in _columns:
        _target.c[_column].nullable = True
    _target.append_constraint(
        sa.CheckConstraint(
            _live_content_check(_columns),
            name=f"ck_{_table_name}_tombstone_content",
        )
    )


attach_time_keys(CLAIM, INTENTION, METADATA)
