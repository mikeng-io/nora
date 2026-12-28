"""Cutover catch-up table rules, graph-ID reference catalogue, and pure translation helpers.

One explicit rule classifies every table at schema head, and one catalogue lists every column that
holds or references a Cognitive Graph identifier (plain columns, arrays, structured content,
receipts, forget-request targets, and history).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal

from nora.memory.domain.registration import AGGREGATE_FAMILIES, ITEM_SOURCES

TableRule = Literal[
    "copy",
    "merge_derived",
    "audit_if_named",
    "production",
    "registered_before_import",
    "rebuild",
    "not_copied",
    "import_managed",
]

#: Tables copied from the finished copy as they are, with registry entries and history.
COPY_TABLES: frozenset[str] = frozenset({
    "claim",
    "intention",
    "intention_verdict",
    "lesson_tally",
    "claim_support",
    "nora_pass_output",
    "nora_act",
    "nora_act_outcome",
    "graph_deed",
    "graph_stimulus",
    "graph_stimulus_claim",
    "graph_replay_receipt",
    "dispute",
    "forget_request",
    "watch_result",
    "expired_coverage",
    "presence_event",
})

#: Tables containing both copied graph rows and derived pointers/`about` edges registration writes.
MERGE_DERIVED_TABLES: frozenset[str] = frozenset({"entity", "edge"})

#: Production tables whose wake-owned audit rows are copied only when the imported graph names them.
AUDIT_IF_NAMED_TABLES: frozenset[str] = frozenset({"tool_call_log", "computer_events"})

#: Derived tables registration builds from production's messages before the import (never copied).
REGISTERED_BEFORE_IMPORT_TABLES: frozenset[str] = frozenset({
    "graph_exchange",
    "media_item",
})

#: Derived projections rebuilt after the graph import by their own code.
REBUILD_TABLES: frozenset[str] = frozenset({
    "graph_search",
    "graph_restore_revocation",
    "graph_media_revocation",
    "graph_claim_revocation",
    "graph_aggregate_revocation",
    "graph_replay_receipt_input",
    "graph_replay_ready_input",
    "graph_replay_unknown_input",
    "graph_replay_ready_state",
})

#: Release-recorded operational tables and pending pass stimuli that are never copied.
NOT_COPIED_TABLES: frozenset[str] = frozenset({
    "room_roster",
    "presence_member_state",
    "pending_pass_stimulus",
    "activity_head",
    "activity_admission",
    "activity_event",
    "activity_session",
    "rollup_coplay",
})

#: Graph infrastructure tables managed across every copied, merged, and tombstoned row.
IMPORT_MANAGED_TABLES: frozenset[str] = frozenset({"registry", "row_history"})

#: Tables production writes: never copied; source-only rows are counted. Listed by name, so a
#: table the schema gains has no rule until someone decides one.
PRODUCTION_TABLES: frozenset[str] = frozenset({
    "access_statement", "account_relink", "analytics_watermark", "artifacts", "assess_report",
    "audit_log", "audit_log_count", "audit_log_target", "audit_log_usage",
    "blob_tombstone",
    "bridge_action", "bridge_event", "bridge_event_alias", "bridge_work", "browser_tasks",
    "cognition_carry", "cognition_self_wake", "cognition_session", "cognition_session_close",
    "cognition_wake",
    "cognition_wake_outcome", "comprehend_result", "comprehend_web_page", "compute_job_lease",
    "compute_jobs", "computer_exports", "computer_sessions", "computer_tasks", "config_revision",
    "connection", "consolidation_watermark", "credential", "credential_event",
    "culture", "culture_revision", "decision_log", "deploy_revision",
    "doctrine_revision", "document_operation", "document_revision", "document_state", "documents",
    "drafts",
    "dream_schedule_state", "event_revision", "event_rsvps", "events", "exchange_observation",
    "extraction", "extraction_attempt", "extraction_claim", "extraction_queue", "face_operation",
    "face_reference", "face_refusal", "face_weighed", "fact",
    "fact_asserter", "fact_candidate", "fact_entity", "fact_premise", "fetched_pages",
    "feature_change", "file_uploads", "geocode_cache", "host_connection",
    "instagram_summons", "intention_stop",
    "language_observation", "legacy_entity",
    "legacy_graph_arrival", "legacy_graph_refusal", "legacy_memory_work_item",
    "legacy_relation", "legacy_relation_evidence", "lesson", "lesson_revision",
    "managed_account", "managed_alias", "managed_authority_block", "managed_identifier",
    "managed_identity_hold", "managed_link_decision", "managed_link_delivery",
    "managed_link_request", "managed_membership", "managed_membership_support",
    "managed_observation", "managed_operation", "managed_person", "managed_scoped_name",
    "media_objects", "memo", "memo_revision", "memory_edge", "memory_index_state",
    "memory_node", "memory_operation", "memory_projection_queue", "message_delete", "message_edit",
    "message_reaction", "messages", "model_call", "model_price",
    "music_lists", "music_operations", "music_queue",
    "music_session", "music_songs", "music_sounds", "music_work", "note", "note_candidate",
    "note_entity", "note_merge_decision", "note_revision", "notebook_entry",
    "notebook_entry_revision", "notified_device", "notified_device_operation",
    "otp_attempt", "otp_challenge", "otp_claim",
    "person_consent", "person_look", "place_operation", "platform_address", "platform_object_state",
    "platform_observation",
    "portal_open", "presence_corridor_speed", "presence_corridors",
    "presence_derived_places", "presence_fixes", "presence_occupancy", "presence_place_rhythm",
    "presence_places", "presence_stays", "presence_trips", "profile", "profile_dispute",
    "profile_line", "reasoning_strip_log", "reminders",
    "rendered_claim", "resource", "resource_channel_listing",
    "resource_channel_observation", "revision_blob", "rollup_build", "rollup_colocation",
    "rollup_daybook", "rollup_fold_state", "rollup_outing", "rollup_response", "rollup_tie",
    "room", "room_exchange", "room_hold", "room_lexeme", "room_name", "room_portrait",
    "self_tension", "service_instance", "setting", "setting_request", "small_copy",
    "social_item",
    "social_item_count", "social_item_state", "social_perception", "social_poll",
    "source_health", "source_health_stretch", "space", "standing", "standing_commitment",
    "standing_commitment_revision",
    "standing_decision", "standing_decision_revision", "standing_revision", "standing_thread",
    "standing_thread_revision", "sticker_index", "stimulus", "stimulus_claim",
    "stimulus_pending", "stimulus_retraction", "tag_debounce_state", "tag_trace", "tool_permit",
    "turn_verdict", "unit", "unit_erasure", "unit_place",
    "version_announcements", "video_readings", "work_hold",
})


def _build_table_rules() -> MappingProxyType[str, TableRule]:
    rules: dict[str, TableRule] = {}
    groups: tuple[tuple[TableRule, frozenset[str]], ...] = (
        ("copy", COPY_TABLES),
        ("merge_derived", MERGE_DERIVED_TABLES),
        ("audit_if_named", AUDIT_IF_NAMED_TABLES),
        ("registered_before_import", REGISTERED_BEFORE_IMPORT_TABLES),
        ("rebuild", REBUILD_TABLES),
        ("not_copied", NOT_COPIED_TABLES),
        ("import_managed", IMPORT_MANAGED_TABLES),
        ("production", PRODUCTION_TABLES),
    )
    for rule, names in groups:
        for name in sorted(names):
            if name in rules:
                raise RuntimeError(f"duplicate cutover rule for {name!r}")
            rules[name] = rule
    return MappingProxyType(rules)


#: One explicit cutover rule for every table in the schema at head.
TABLE_RULES: MappingProxyType[str, TableRule] = _build_table_rules()

#: Foreign-key-safe insertion order for tables written during the graph import.
IMPORT_INSERT_ORDER: tuple[str, ...] = (
    "entity",
    "claim",
    "intention",
    "edge",
    "intention_verdict",
    "lesson_tally",
    "claim_support",
    "dispute",
    "forget_request",
    "watch_result",
    "expired_coverage",
    "presence_event",
    "nora_act",
    "nora_act_outcome",
    "nora_pass_output",
    "graph_deed",
    "tool_call_log",
    "computer_events",
    "graph_stimulus",
    "graph_stimulus_claim",
    "graph_replay_receipt",
)

#: Social item tables whose multi-unit copies receive random UUIDs during registration.
SOCIAL_TRANSLATION_TABLES: tuple[str, ...] = (
    "social_item",
    "social_item_count",
    "social_item_state",
    "social_poll",
)

#: Stimulus kinds that never start a wake (`intention_due` is proactive; `aggregate_crossing` only).
NON_WAKE_STIMULUS_KINDS: frozenset[str] = frozenset({"aggregate_crossing", "intention_due"})

#: Shared graph-plane columns that never hold a graph identifier.
SHARED_NON_ID_PLANES: frozenset[str] = frozenset({
    "unit", "kind", "basis", "reasoning", "confidence", "origin_room", "exposure",
    "writer", "occasion", "pass", "trace", "model", "rev_code", "rev_instruction",
    "rev_skill", "rev_config", "rev_identity", "rev_policy", "state", "identities",
    "lineage",
})

RefForm = Literal[
    "scalar",
    "mirrored_scalar",
    "conditional_scalar",
    "array",
    "jsonb_keys",
    "jsonb_values",
    "jsonb_blocked",
    "jsonb_condition",
    "jsonb_trigger",
    "history",
]


@dataclass(frozen=True, slots=True)
class GraphIdReference:
    """One column that stores one or more Cognitive Graph identifiers."""

    table: str
    column: str
    form: RefForm
    condition_column: str | None = None
    condition_value: str | None = None


#: Own graph-ID column for every registered table (`registry`, four graph kinds, items, aggregates).
GRAPH_ID_OWNERS: MappingProxyType[str, str] = MappingProxyType({
    "registry": "id",
    "entity": "id",
    "claim": "id",
    "intention": "id",
    "edge": "id",
    **dict.fromkeys(ITEM_SOURCES, "graph_id"),
    **dict.fromkeys(AGGREGATE_FAMILIES, "graph_id"),
})

_REPLACED_TABLES: tuple[str, ...] = tuple(sorted(
    {"entity", "claim", "intention", "edge"}
    | set(ITEM_SOURCES)
    | set(AGGREGATE_FAMILIES)
))

#: Every column in the schema at head that holds references to Cognitive Graph identifiers.
GRAPH_ID_REFERENCES: tuple[GraphIdReference, ...] = (
    *(GraphIdReference(name, "replaces", "scalar") for name in _REPLACED_TABLES),
    GraphIdReference("edge", "src_id", "scalar"),
    GraphIdReference("edge", "dst_id", "scalar"),
    GraphIdReference("claim_support", "claim_id", "scalar"),
    GraphIdReference("lesson_tally", "claim_id", "scalar"),
    GraphIdReference("dispute", "claim_id", "scalar"),
    GraphIdReference("intention_stop", "intention_id", "scalar"),
    GraphIdReference("intention_verdict", "intention_id", "scalar"),
    GraphIdReference("intention_verdict", "witness_id", "scalar"),
    GraphIdReference("watch_result", "watch_edge", "scalar"),
    GraphIdReference("graph_stimulus", "graph_id", "scalar"),
    GraphIdReference("face_weighed", "graph_id", "scalar"),
    GraphIdReference("graph_stimulus", "revision_id", "scalar"),
    # The condition matcher keys an occurrence by its witness; the clock keys one by its time.
    GraphIdReference("graph_stimulus", "occurrence", "conditional_scalar",
                     condition_column="source", condition_value="condition_matcher"),
    # A claim repeats its stimulus's key, so it is translated with it and checked there.
    GraphIdReference("graph_stimulus_claim", "occurrence", "mirrored_scalar"),
    GraphIdReference("graph_stimulus_claim", "graph_id", "scalar"),
    GraphIdReference("nora_act", "authority_intention", "scalar"),
    GraphIdReference("nora_pass_output", "authority_intention", "scalar"),
    GraphIdReference("pending_pass_stimulus", "lost_intention", "scalar"),
    GraphIdReference("graph_deed", "started_by", "scalar"),
    GraphIdReference("graph_deed", "intention_id", "scalar"),
    GraphIdReference("graph_deed", "handoff_note_id", "scalar"),
    GraphIdReference("graph_deed", "items", "array"),
    GraphIdReference("activity_session", "begin_event", "scalar"),
    GraphIdReference("activity_session", "end_event", "scalar"),
    GraphIdReference("graph_search", "graph_id", "scalar"),
    GraphIdReference("graph_claim_revocation", "graph_id", "scalar"),
    GraphIdReference("graph_replay_receipt_input", "graph_id", "scalar"),
    GraphIdReference("graph_replay_ready_input", "graph_id", "scalar"),
    GraphIdReference("graph_replay_unknown_input", "graph_id", "scalar"),
    GraphIdReference("graph_restore_revocation", "key_value", "conditional_scalar",
                     condition_column="key_kind", condition_value="graph"),
    GraphIdReference("forget_request", "targets", "array"),
    GraphIdReference("graph_stimulus", "dependents", "array"),
    GraphIdReference("graph_exchange", "members", "array"),
    GraphIdReference("graph_replay_receipt", "inputs", "jsonb_keys"),
    GraphIdReference("source_health", "registrations", "jsonb_values"),
    GraphIdReference("forget_request", "blocked", "jsonb_blocked"),
    GraphIdReference("intention", "done_when", "jsonb_condition",
                     condition_column="done_when_form", condition_value="predicate"),
    GraphIdReference("intention", "holds_while", "jsonb_condition",
                     condition_column="holds_while_form", condition_value="predicate"),
    GraphIdReference("intention", "drop_when", "jsonb_condition",
                     condition_column="drop_when_form", condition_value="predicate"),
    GraphIdReference("intention", "trigger", "jsonb_trigger"),
    GraphIdReference("row_history", "row_key", "history"),
    GraphIdReference("row_history", "image", "history"),
)


def _group_refs() -> MappingProxyType[str, tuple[GraphIdReference, ...]]:
    grouped: dict[str, list[GraphIdReference]] = {}
    for ref in GRAPH_ID_REFERENCES:
        grouped.setdefault(ref.table, []).append(ref)
    return MappingProxyType({table: tuple(refs) for table, refs in grouped.items()})


GRAPH_ID_REFERENCES_BY_TABLE: MappingProxyType[str, tuple[GraphIdReference, ...]] = _group_refs()

TombstoneReason = Literal["source_tombstone", "missing_in_target"]

GraphImportRefusalCode = Literal[
    "source_not_at_head",
    "target_not_at_head",
    "unknown_table",
    "wake_in_flight",
    "unruled_partial_wake",
    "unworked_stimuli",
    "ambiguous_social_pair",
    "derived_conflict",
    "target_conflict",
    "unresolved_reference",
    "unruled",
    "invalid_ruling",
    "already_settled",
    "missing_input",
    "not_imported",
]


class GraphImportError(Exception):
    """Fail-closed refusal raised before committing any change to the target database."""

    def __init__(
        self, code: GraphImportRefusalCode, message: str, *, details: tuple[str, ...] = (),
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.details = details


@dataclass(frozen=True, slots=True)
class TombstoneRecord:
    unit: str
    graph_id: str
    table_name: str
    reason: TombstoneReason


@dataclass(frozen=True, slots=True)
class TableImportCount:
    table: str
    rule: TableRule
    copied: int = 0
    kept_target: int = 0
    skipped: int = 0
    source_only: int = 0


@dataclass(frozen=True, slots=True)
class RuleImportCount:
    rule: TableRule
    tables: int
    copied: int
    kept_target: int
    skipped: int
    source_only: int


@dataclass(frozen=True, slots=True)
class UnworkedStimulusCount:
    unit: str
    month: str
    count: int
    revoked_or_tombstoned: int = 0
    suppressed: int = 0

    @property
    def actionable(self) -> int:
        return self.count - self.revoked_or_tombstoned - self.suppressed


@dataclass(frozen=True, slots=True)
class GraphImportReport:
    table_counts: Mapping[str, TableImportCount]
    rule_counts: Mapping[TableRule, RuleImportCount]
    translated_references: int
    social_translations: Mapping[tuple[str, str], str]
    tombstones: tuple[TombstoneRecord, ...]
    history_rows_imported: int
    unworked_stimuli: tuple[UnworkedStimulusCount, ...] = ()


def item_about_edge_id(src_id: str, dst_id: str) -> str:
    """Derive the exact `item-about:` edge id that `item_registration._item_edges` writes."""
    wire = f'["{src_id}", {json.dumps(dst_id)}]'
    return f"item-about:{hashlib.sha256(wire.encode('utf-8')).hexdigest()}"


def is_rebuilt_edge(row: Mapping[str, Any]) -> bool:
    """True for edges written by `graph_exchanges` or `media_items`, built before the import."""
    if row.get("writer") == "SqlExchanges":
        return True
    edge_id = row.get("id")
    return (
        row.get("type") == "carries"
        and row.get("writer") == "SqlRecordStore"
        and isinstance(edge_id, str)
        and edge_id.startswith("item-edge:")
    )


def extract_references(table: str, row: Mapping[str, Any]) -> tuple[str, ...]:
    """Return every typed Cognitive Graph id referenced by `row` per `GRAPH_ID_REFERENCES`."""
    refs: list[str] = []
    for spec in GRAPH_ID_REFERENCES_BY_TABLE.get(table, ()):
        value = row.get(spec.column)
        if value is None:
            continue
        if spec.form == "scalar":
            if isinstance(value, str):
                refs.append(value)
        elif (
            spec.form == "conditional_scalar"
            and spec.condition_column
            and row.get(spec.condition_column) == spec.condition_value
            and isinstance(value, str)
        ):
            refs.append(value)
        elif spec.form == "array":
            refs.extend(item for item in value if isinstance(item, str))
        elif spec.form == "jsonb_keys":
            if isinstance(value, Mapping):
                refs.extend(key for key in value if isinstance(key, str))
        elif spec.form == "jsonb_values":
            if isinstance(value, Mapping):
                refs.extend(item for item in value.values() if isinstance(item, str))
        elif spec.form == "jsonb_blocked":
            if isinstance(value, list):
                for entry in value:
                    if isinstance(entry, Mapping) and isinstance(entry.get("graph_id"), str):
                        refs.append(entry["graph_id"])
        elif spec.form == "jsonb_condition":
            if (
                spec.condition_column
                and row.get(spec.condition_column) == spec.condition_value
                and isinstance(value, Mapping)
                and isinstance(value.get("graph_id"), str)
            ):
                refs.append(value["graph_id"])
        elif (
            spec.form == "jsonb_trigger"
            and isinstance(value, Mapping)
            and value.get("kind") == "condition"
            and value.get("form") == "predicate"
            and isinstance(value.get("value"), Mapping)
            and isinstance(value["value"].get("graph_id"), str)
        ):
            refs.append(value["value"]["graph_id"])
    return tuple(dict.fromkeys(refs))


def translate_row_references(
    table: str, row: Mapping[str, Any], id_map: Mapping[str, str],
) -> tuple[dict[str, Any], int]:
    """Translate typed graph-id reference columns on `row` without touching authored text."""
    if not id_map:
        return dict(row), 0
    translated = dict(row)
    changes = 0
    for spec in GRAPH_ID_REFERENCES_BY_TABLE.get(table, ()):
        value = translated.get(spec.column)
        if value is None:
            continue
        if spec.form in {"scalar", "mirrored_scalar"}:
            if isinstance(value, str) and value in id_map and id_map[value] != value:
                translated[spec.column] = id_map[value]
                changes += 1
        elif spec.form == "conditional_scalar":
            if (
                spec.condition_column
                and translated.get(spec.condition_column) == spec.condition_value
                and isinstance(value, str)
                and value in id_map
                and id_map[value] != value
            ):
                translated[spec.column] = id_map[value]
                changes += 1
        elif spec.form == "array":
            new_arr = [id_map.get(item, item) if isinstance(item, str) else item for item in value]
            delta = sum(a != b for a, b in zip(value, new_arr, strict=True))
            if delta:
                translated[spec.column] = new_arr
                changes += delta
        elif spec.form == "jsonb_keys" and isinstance(value, Mapping):
            new_dict: dict[Any, Any] = {}
            delta = 0
            for key, item in value.items():
                mapped = id_map.get(key) if isinstance(key, str) else None
                if mapped is not None and mapped != key:
                    new_dict[mapped] = item
                    delta += 1
                else:
                    new_dict[key] = item
            if delta:
                translated[spec.column] = new_dict
                changes += delta
        elif spec.form == "jsonb_values" and isinstance(value, Mapping):
            new_dict = {}
            delta = 0
            for key, item in value.items():
                mapped = id_map.get(item) if isinstance(item, str) else None
                if mapped is not None and mapped != item:
                    new_dict[key] = mapped
                    delta += 1
                else:
                    new_dict[key] = item
            if delta:
                translated[spec.column] = new_dict
                changes += delta
        elif spec.form == "jsonb_blocked" and isinstance(value, list):
            new_list: list[Any] = []
            delta = 0
            for entry in value:
                if (
                    isinstance(entry, Mapping)
                    and isinstance(entry.get("graph_id"), str)
                    and entry["graph_id"] in id_map
                    and id_map[entry["graph_id"]] != entry["graph_id"]
                ):
                    new_entry = dict(entry)
                    new_entry["graph_id"] = id_map[entry["graph_id"]]
                    new_list.append(new_entry)
                    delta += 1
                else:
                    new_list.append(entry)
            if delta:
                translated[spec.column] = new_list
                changes += delta
        elif spec.form == "jsonb_condition":
            if (
                spec.condition_column
                and translated.get(spec.condition_column) == spec.condition_value
                and isinstance(value, Mapping)
                and isinstance(value.get("graph_id"), str)
                and value["graph_id"] in id_map
                and id_map[value["graph_id"]] != value["graph_id"]
            ):
                new_cond = dict(value)
                new_cond["graph_id"] = id_map[value["graph_id"]]
                translated[spec.column] = new_cond
                changes += 1
        elif (
            spec.form == "jsonb_trigger"
            and isinstance(value, Mapping)
            and value.get("kind") == "condition"
            and value.get("form") == "predicate"
            and isinstance(value.get("value"), Mapping)
            and isinstance(value["value"].get("graph_id"), str)
            and value["value"]["graph_id"] in id_map
            and id_map[value["value"]["graph_id"]] != value["value"]["graph_id"]
        ):
            new_trig = dict(value)
            new_val = dict(value["value"])
            new_val["graph_id"] = id_map[new_val["graph_id"]]
            new_trig["value"] = new_val
            translated[spec.column] = new_trig
            changes += 1
    return translated, changes


def aggregate_rule_counts(
    table_counts: Mapping[str, TableImportCount],
) -> MappingProxyType[TableRule, RuleImportCount]:
    """Roll per-table counts up into one count entry per cutover rule."""
    totals: dict[TableRule, list[int]] = {
        rule: [0, 0, 0, 0, 0]
        for rule in (
            "copy", "merge_derived", "audit_if_named", "production",
            "registered_before_import", "rebuild", "not_copied", "import_managed",
        )
    }
    for entry in table_counts.values():
        bucket = totals[entry.rule]
        bucket[0] += 1
        bucket[1] += entry.copied
        bucket[2] += entry.kept_target
        bucket[3] += entry.skipped
        bucket[4] += entry.source_only
    return MappingProxyType({
        rule: RuleImportCount(rule, *counts) for rule, counts in totals.items()
    })


def require_known_tables(table_names: Iterable[str]) -> None:
    """Refuse any public table outside `TABLE_RULES` (excluding Alembic's own version table)."""
    unknown = sorted(set(table_names) - set(TABLE_RULES) - {"alembic_version"})
    if unknown:
        raise GraphImportError(
            "unknown_table",
            f"schema contains table(s) with no cutover rule: {', '.join(unknown)}",
            details=tuple(unknown),
        )


def validate_unworked_stimuli(
    counts: Sequence[UnworkedStimulusCount],
    accepted: Mapping[str, int] | None = None,
) -> tuple[UnworkedStimulusCount, ...]:
    """Refuse unworked stimuli unless `accepted` names each unit with its exact count."""
    ordered = tuple(sorted(counts, key=lambda item: (item.unit, item.month)))
    actual_by_unit: dict[str, int] = {}
    for item in ordered:
        actual_by_unit[item.unit] = actual_by_unit.get(item.unit, 0) + item.count

    if not ordered and not accepted:
        return ()

    ruled = dict(accepted) if accepted is not None else {}
    mismatches: list[str] = []
    for unit in sorted(set(actual_by_unit) | set(ruled)):
        actual = actual_by_unit.get(unit, 0)
        if unit not in ruled:
            mismatches.append(f"{unit}:actual={actual},ruled=none")
        elif ruled[unit] < 0 or ruled[unit] != actual:
            mismatches.append(f"{unit}:actual={actual},ruled={ruled[unit]}")

    if mismatches:
        month_details = tuple(
            f"{c.unit}:{c.month}={c.count}"
            f"(actionable={c.actionable},revoked={c.revoked_or_tombstoned},suppressed={c.suppressed})"
            for c in ordered
        )
        total = sum(actual_by_unit.values())
        raise GraphImportError(
            "unworked_stimuli",
            f"source has {total} unworked stimulus row(s) without a matching ruling "
            f"({'; '.join(mismatches)})",
            details=(*month_details, *mismatches),
        )
    return ordered
