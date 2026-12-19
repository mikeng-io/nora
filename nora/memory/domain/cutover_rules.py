"""Cutover catch-up table rules, graph-ID reference catalogue, and pure translation helpers.

One explicit rule classifies every table at schema head (`docs/operations/graph-cutover-catch-up.md`
section "What is imported"), and one catalogue lists every column that holds or references a
Cognitive Graph identifier (plain columns, arrays, structured content, receipts, forget-request
targets, and history).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal

from nora.memory.domain.registration import (
    AGGREGATE_FAMILIES,
    ITEM_SOURCES,
    NON_GRAPH_TABLES,
)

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
})

#: Graph infrastructure tables managed across every copied, merged, and tombstoned row.
IMPORT_MANAGED_TABLES: frozenset[str] = frozenset({"registry", "row_history"})

#: Tables written by pre-graph production: never copied; source-only rows are counted.
_NON_PRODUCTION_TABLES: frozenset[str] = (
    COPY_TABLES
    | MERGE_DERIVED_TABLES
    | AUDIT_IF_NAMED_TABLES
    | REGISTERED_BEFORE_IMPORT_TABLES
    | REBUILD_TABLES
    | NOT_COPIED_TABLES
    | IMPORT_MANAGED_TABLES
)
_ALL_KNOWN_TABLES: frozenset[str] = (
    frozenset(ITEM_SOURCES) | frozenset(AGGREGATE_FAMILIES) | frozenset(NON_GRAPH_TABLES)
)
PRODUCTION_TABLES: frozenset[str] = _ALL_KNOWN_TABLES - _NON_PRODUCTION_TABLES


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
    GraphIdReference("intention_verdict", "intention_id", "scalar"),
    GraphIdReference("intention_verdict", "witness_id", "scalar"),
    GraphIdReference("watch_result", "watch_edge", "scalar"),
    GraphIdReference("graph_stimulus", "graph_id", "scalar"),
    GraphIdReference("graph_stimulus", "revision_id", "scalar"),
    GraphIdReference("graph_stimulus_claim", "graph_id", "scalar"),
    GraphIdReference("nora_act", "authority_intention", "scalar"),
    GraphIdReference("nora_pass_output", "authority_intention", "scalar"),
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

_COVERAGE = "source coverage proof (sources, timestamps, state); holds no graph id"
_BUILD_LINEAGE = "rollup build lineage metadata; holds no graph id"
_PERSON_ARRAY = "person identifiers, not graph ids"
_NATIVE_LOG = "operational audit or trace field; not a Cognitive Graph reference"
_ENUM_OR_LABEL = "closed vocabulary label, room/platform key, or plain prose; not a graph id"
_LEGACY_ID = "pre-graph legacy identifier, never a Cognitive Graph id"

#: Non-graph-ID columns in graph-area tables and candidate unit-scoped arrays/JSONB columns,
#: each with why it holds no Cognitive Graph identifier.
NOT_GRAPH_ID_COLUMNS: MappingProxyType[tuple[str, str], str] = MappingProxyType({
    ("claim", "part"): _ENUM_OR_LABEL,
    ("claim", "content"): "model-authored claim wording; graph links live in edge rows",
    ("claim", "prediction"): _ENUM_OR_LABEL,
    ("claim", "grade"): _ENUM_OR_LABEL,
    ("cognition_self_wake", "subject_rows"): "pre-graph self-wake row refs; production table",
    ("cognition_session", "situation"): _NATIVE_LOG,
    ("cognition_session", "agenda"): _NATIVE_LOG,
    ("cognition_session", "skill_versions"): _NATIVE_LOG,
    ("cognition_wake", "detail"): _NATIVE_LOG,
    ("computer_events", "phase"): _NATIVE_LOG,
    ("computer_events", "actor"): _NATIVE_LOG,
    ("computer_events", "requester_person_id"): _NATIVE_LOG,
    ("computer_events", "platform"): _NATIVE_LOG,
    ("computer_events", "conversation_id"): _NATIVE_LOG,
    ("computer_events", "conversation_type"): _NATIVE_LOG,
    ("computer_events", "tag_id"): _NATIVE_LOG,
    ("computer_events", "scope"): _NATIVE_LOG,
    ("computer_events", "tool"): _NATIVE_LOG,
    ("computer_events", "path"): _NATIVE_LOG,
    ("computer_events", "trace_id"): _NATIVE_LOG,
    ("computer_events", "span_id"): _NATIVE_LOG,
    ("computer_events", "status"): _NATIVE_LOG,
    ("computer_events", "request"): _NATIVE_LOG,
    ("computer_events", "result"): _NATIVE_LOG,
    ("computer_events", "output_ref"): _NATIVE_LOG,
    ("computer_events", "act_id"): "FK to nora_act.id (act primary key), not registry.id",
    ("dispute", "author"): _ENUM_OR_LABEL,
    ("edge", "type"): _ENUM_OR_LABEL,
    ("entity", "name"): _ENUM_OR_LABEL,
    ("entity", "aliases"): _ENUM_OR_LABEL,
    ("entity", "pointer_kind"): _ENUM_OR_LABEL,
    ("entity", "pointer_ref"): "external identity, room, unit, nora, or source key",
    ("entity", "source_ref_kind"): _ENUM_OR_LABEL,
    ("entity", "source_ref_value"): "native source reference value, not a graph id",
    ("expired_coverage", "source"): _ENUM_OR_LABEL,
    ("expired_coverage", "identity"): _ENUM_OR_LABEL,
    ("fetched_pages", "provenance"): "HTTP fetch headers and metadata; holds no graph id",
    ("forget_request", "author"): _ENUM_OR_LABEL,
    ("graph_aggregate_revocation", "family"): _ENUM_OR_LABEL,
    ("graph_aggregate_revocation", "native_key"): "native aggregate key, not a graph id",
    ("graph_exchange", "platform"): _ENUM_OR_LABEL,
    ("graph_exchange", "conversation_id"): _ENUM_OR_LABEL,
    ("graph_exchange", "text"): _ENUM_OR_LABEL,
    ("graph_media_revocation", "sha256"): "media content digest, not a graph id",
    ("graph_media_revocation", "owner_kind"): _ENUM_OR_LABEL,
    ("graph_media_revocation", "owner_id"): "native message or forget_request integer id",
    ("graph_replay_ready_input", "source"): _ENUM_OR_LABEL,
    ("graph_replay_ready_state", "unavailable_inputs"): "counts per source name; no graph ids",
    ("graph_replay_receipt", "pass_id"): "reflection pass identifier, not a registry id",
    ("graph_replay_receipt_input", "pass_id"): "reflection pass identifier, not a registry id",
    ("graph_replay_unknown_input", "source"): _ENUM_OR_LABEL,
    ("graph_replay_unknown_input", "origin_room"): _ENUM_OR_LABEL,
    ("graph_restore_revocation", "key_kind"): _ENUM_OR_LABEL,
    ("graph_search", "text"): _ENUM_OR_LABEL,
    ("graph_search", "embedding_model"): _ENUM_OR_LABEL,
    ("graph_search", "embed_error"): _ENUM_OR_LABEL,
    ("graph_search", "embed_input"): _ENUM_OR_LABEL,
    ("graph_search", "table_name"): _ENUM_OR_LABEL,
    ("graph_search", "lineage_room"): _ENUM_OR_LABEL,
    ("graph_stimulus", "occurrence"): "stimulus occurrence key (timestamp or pass id)",
    ("graph_stimulus", "source"): _ENUM_OR_LABEL,
    ("graph_stimulus", "room"): _ENUM_OR_LABEL,
    ("graph_stimulus", "identity"): _ENUM_OR_LABEL,
    ("graph_stimulus", "cues"): "cue label strings, not graph ids",
    ("graph_stimulus", "platform"): "source platform name for wake trigger rules, not a graph id",
    ("graph_stimulus", "event_kind"): "source event kind label for wake trigger rules",
    ("graph_stimulus", "coverage"): _COVERAGE,
    ("graph_stimulus_claim", "occurrence"): "stimulus occurrence key (timestamp or pass id)",
    ("graph_stimulus_claim", "claimant"): _ENUM_OR_LABEL,
    ("graph_stimulus_claim", "pass_id"): "reflection pass identifier, not a registry id",
    ("graph_stimulus_claim", "trigger_rule"): "resolved wake policy rule key, not a graph id",
    ("graph_stimulus_claim", "trigger_room"): "canonical wake group room key, not a graph id",
    ("intention", "owner"): _ENUM_OR_LABEL,
    ("intention", "owed_to"): _ENUM_OR_LABEL,
    ("intention", "form"): _ENUM_OR_LABEL,
    ("intention", "content"): _ENUM_OR_LABEL,
    ("intention", "done_when_form"): _ENUM_OR_LABEL,
    ("intention", "holds_while_form"): _ENUM_OR_LABEL,
    ("intention", "drop_when_form"): _ENUM_OR_LABEL,
    ("intention", "delivery_mode"): _ENUM_OR_LABEL,
    ("intention", "ending"): _ENUM_OR_LABEL,
    ("intention_verdict", "ending"): _ENUM_OR_LABEL,
    ("intention_verdict", "form"): _ENUM_OR_LABEL,
    ("intention_verdict", "owed_to"): _ENUM_OR_LABEL,
    ("intention_verdict", "condition_form"): _ENUM_OR_LABEL,
    ("intention_verdict", "coverage"): _COVERAGE,
    ("legacy_relation", "src_id"): _LEGACY_ID,
    ("legacy_relation", "dst_id"): _LEGACY_ID,
    ("media_item", "sha256"): "media content digest, not a graph id",
    ("media_item", "media_type"): _ENUM_OR_LABEL,
    ("media_item", "filename"): _ENUM_OR_LABEL,
    ("media_item", "role"): _ENUM_OR_LABEL,
    ("memory_edge", "src_id"): _LEGACY_ID,
    ("memory_edge", "dst_id"): _LEGACY_ID,
    ("messages", "platform_message_ids_json"): "platform native message ids, not graph ids",
    ("nora_act", "id"): "act primary key (`act:...`), referenced by act_id, not registry.id",
    ("nora_act", "executor"): _ENUM_OR_LABEL,
    ("nora_act", "trigger_id"): "pass or tag identifier that triggered the act",
    ("nora_act", "act_kind"): _ENUM_OR_LABEL,
    ("nora_act", "destination"): _ENUM_OR_LABEL,
    ("nora_act", "authority_identity"): _ENUM_OR_LABEL,
    ("nora_act", "guarantee"): _ENUM_OR_LABEL,
    ("nora_act", "idempotency_key"): _ENUM_OR_LABEL,
    ("nora_act_outcome", "act_id"): "FK to nora_act.id (act primary key), not registry.id",
    ("nora_act_outcome", "verdict"): _ENUM_OR_LABEL,
    ("nora_act_outcome", "result"): "executor outcome payload JSON, not typed graph references",
    ("nora_pass_output", "id"): "pass output native primary key, not a foreign reference",
    ("nora_pass_output", "output_kind"): _ENUM_OR_LABEL,
    ("nora_pass_output", "content"): "model-authored expression or tool receipt text",
    ("nora_pass_output", "silence_reason"): _ENUM_OR_LABEL,
    ("nora_pass_output", "recheck_reason"): _ENUM_OR_LABEL,
    ("notebook_entry_revision", "base_revision_id"): _LEGACY_ID,
    ("pending_pass_stimulus", "pass_id"): "reflection pass identifier, not a registry id",
    ("platform_object_state", "source_state"): "platform native object state JSON",
    ("platform_object_state", "coverage"): _COVERAGE,
    ("platform_observation", "payload"): "platform native observation payload JSON",
    ("platform_observation", "coverage"): _COVERAGE,
    ("presence_corridors", "sequence"): "ordered place-id waypoints, not graph ids",
    ("presence_corridors", "build_lineage"): _BUILD_LINEAGE,
    ("presence_derived_places", "build_lineage"): _BUILD_LINEAGE,
    ("presence_event", "subject_id"): _ENUM_OR_LABEL,
    ("presence_event", "person_id"): _ENUM_OR_LABEL,
    ("presence_event", "circle_id"): _ENUM_OR_LABEL,
    ("presence_event", "event"): _ENUM_OR_LABEL,
    ("presence_event", "coverage"): _COVERAGE,
    ("presence_member_state", "circle_id"): _ENUM_OR_LABEL,
    ("presence_member_state", "person_id"): _ENUM_OR_LABEL,
    ("presence_occupancy", "build_lineage"): _BUILD_LINEAGE,
    ("presence_place_rhythm", "build_lineage"): _BUILD_LINEAGE,
    ("presence_stays", "build_lineage"): _BUILD_LINEAGE,
    ("presence_trips", "sequence"): "ordered GPS/waypoint coordinates, not graph ids",
    ("presence_trips", "build_lineage"): _BUILD_LINEAGE,
    ("registry", "content_hash"): "SHA-256 content digest of a tombstoned row",
    ("registry", "table_name"): _ENUM_OR_LABEL,
    ("rollup_colocation", "build_lineage"): _BUILD_LINEAGE,
    ("rollup_colocation", "persons"): _PERSON_ARRAY,
    ("rollup_colocation", "at_home_of"): _PERSON_ARRAY,
    ("rollup_colocation", "homes_unknown"): _PERSON_ARRAY,
    ("rollup_daybook", "build_lineage"): _BUILD_LINEAGE,
    ("rollup_daybook", "stays"): "summarized stay entries, not graph ids",
    ("rollup_daybook", "with_persons"): _PERSON_ARRAY,
    ("rollup_daybook", "rooms"): "summarized room activity counts, not graph ids",
    ("rollup_outing", "build_lineage"): _BUILD_LINEAGE,
    ("rollup_outing", "persons"): _PERSON_ARRAY,
    ("rollup_response", "build_lineage"): _BUILD_LINEAGE,
    ("rollup_response", "responders"): _PERSON_ARRAY,
    ("rollup_response", "named_persons"): _PERSON_ARRAY,
    ("rollup_tie", "build_lineage"): _BUILD_LINEAGE,
    ("room_roster", "platform"): _ENUM_OR_LABEL,
    ("room_roster", "conversation_id"): _ENUM_OR_LABEL,
    ("room_roster", "status"): _ENUM_OR_LABEL,
    ("room_roster", "members"): "platform room member identifiers, not graph ids",
    ("room_roster", "member_names"): "platform room member display names, not graph ids",
    ("row_history", "table_name"): _ENUM_OR_LABEL,
    ("row_history", "op"): _ENUM_OR_LABEL,
    ("self_tension", "citations"): "pre-graph citation strings, not Cognitive Graph ids",
    ("social_item", "tagged"): "social network handles tagged on the post",
    ("social_item", "mentioned"): "social network handles mentioned on the post",
    ("tag_trace", "bound_rooms"): _NATIVE_LOG,
    ("tag_trace", "requirements"): _NATIVE_LOG,
    ("tag_trace", "sent_message_ids"): _NATIVE_LOG,
    ("tag_trace", "messages"): _NATIVE_LOG,
    ("tag_trace", "transcript"): _NATIVE_LOG,
    ("tool_call_log", "conversation_id"): _NATIVE_LOG,
    ("tool_call_log", "conversation_type"): _NATIVE_LOG,
    ("tool_call_log", "tag_id"): _NATIVE_LOG,
    ("tool_call_log", "tool_name"): _NATIVE_LOG,
    ("tool_call_log", "tool_input"): _NATIVE_LOG,
    ("tool_call_log", "tool_result"): _NATIVE_LOG,
    ("tool_call_log", "act_id"): "FK to nora_act.id (act primary key), not registry.id",
    ("watch_result", "content_hash"): "SHA-256 digest of watched page content",
})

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
        if spec.form == "scalar":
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
