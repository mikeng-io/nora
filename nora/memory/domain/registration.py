"""The sources, families and exclusions of graph registration."""

from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

from nora.memory.domain.graph import Exposure


@dataclass(frozen=True, slots=True)
class ItemSource:
    identity_columns: tuple[str, ...]
    exposure: Exposure
    writer: str


BACKFILL_ITEM_SOURCES = MappingProxyType({
    "messages": ItemSource(("person_id",), "external", "SqlRecordStore"),
    "message_edit": ItemSource(("messages.person_id",), "external", "SqlRecordStore"),
    "message_reaction": ItemSource(("person_id",), "external", "SqlRecordStore"),
    "message_delete": ItemSource(("person_id",), "external", "SqlRecordStore"),
    "fetched_pages": ItemSource((), "external", "SqlFetchedPageStore"),
    "social_item": ItemSource(("person",), "external", "SqlSocialStreamStore"),
    "social_item_count": ItemSource(("social_item.person",), "external", "SqlSocialStreamStore"),
    "social_item_state": ItemSource(("social_item.person",), "external", "SqlSocialStreamStore"),
    "social_poll": ItemSource(("person",), "external", "SqlSocialStreamStore"),
    "platform_observation": ItemSource(("actor_id", "target_author_id"), "external",
                                       "SqlObservationStore"),
})

ITEM_SOURCES = MappingProxyType({
    **BACKFILL_ITEM_SOURCES,
    "activity_event": ItemSource(("person_id",), "external", "SqlActivityStore"),
    # Derived from its registered message (nora.infra.sql.media_items), never registered alone.
    "media_item": ItemSource(("messages.person_id",), "external", "SqlRecordStore"),
    "nora_act": ItemSource(("authority_identity",), "internal", "SqlActStore"),
    "nora_act_outcome": ItemSource(("nora_act.authority_identity",), "internal", "SqlActStore"),
    "nora_pass_output": ItemSource((), "internal", "SqlActStore"),
    "computer_events": ItemSource(("requester_person_id",), "internal", "SqlComputerEventStore"),
    "tool_call_log": ItemSource((), "internal", "SqlToolCallLogStore"),
    "watch_result": ItemSource((), "internal", "SqlWatchResults"),
    "presence_event": ItemSource(("subject_id",), "location", "SqlMobilityStore"),
    "forget_request": ItemSource(("author",), "internal", "SqlMemoryIntake"),
    "dispute": ItemSource(("author",), "internal", "SqlMemoryIntake"),
})

# ponytail: Nora's own act records are kept until a design ruling sets their retention.
PROTECTED_ITEM_SOURCES = frozenset({
    "nora_act", "nora_act_outcome", "nora_pass_output", "computer_events",
})

AggregateFamily = Literal["interval", "bucket", "head"]
BACKFILL_AGGREGATE_FAMILIES: MappingProxyType[str, AggregateFamily] = MappingProxyType({
    "presence_stays": "interval",
    "presence_trips": "interval",
    "presence_derived_places": "interval",
    "presence_occupancy": "bucket",
    "presence_place_rhythm": "bucket",
    "presence_corridors": "interval",
    "rollup_colocation": "interval",
    "rollup_outing": "interval",
    "rollup_response": "interval",
    "rollup_tie": "interval",
    "rollup_daybook": "interval",
    "presence_places": "head",
    "platform_object_state": "head",
})

AGGREGATE_FAMILIES: MappingProxyType[str, AggregateFamily] = MappingProxyType({
    **BACKFILL_AGGREGATE_FAMILIES,
    "activity_session": "interval",
    "rollup_coplay": "interval",
    "graph_deed": "head",
    "graph_exchange": "interval",
    "claim_support": "head",
    "intention_verdict": "head",
    "lesson_tally": "head",
})

AGGREGATE_SUPPORT_SOURCES = (
    "presence_stays", "presence_trips", "presence_derived_places", "graph_exchange",
)
#: A touch leaves every read together with its message, and has no hidden state of its own.
TOUCH_SUPPORT_SOURCES = ("message_edit", "message_reaction", "message_delete")
DERIVED_SUPPORT_SOURCES = (*AGGREGATE_SUPPORT_SOURCES, *TOUCH_SUPPORT_SOURCES, "media_item")
CLAIM_SUPPORT_SOURCES = (*ITEM_SOURCES, *AGGREGATE_SUPPORT_SOURCES)

NonGraphReason = Literal[
    "graph kind", "operational", "transport", "blob storage", "legacy", "derived",
]
ROLLUP_CONTENT_FIELDS = MappingProxyType({
    "presence_stays": ("place_label", "address", "place_kind"),
    "presence_trips": ("distance_m", "avg_speed_kmh"),
    "presence_derived_places": ("source_kind", "label"),
    "rollup_colocation": ("place_label", "open"),
    "rollup_outing": ("place_label", "open"),
    "rollup_daybook": ("local_date", "stay_ms", "home_ms", "colocation_ms",
                      "outings", "messages", "reactions"),
    "rollup_tie": ("iso_week", "replies_ab", "replies_ba", "mentions_ab", "mentions_ba",
                   "reactions_ab", "reactions_ba", "colocation_ms"),
})

#: Intervals that are episodes: each a moment of a life, open until its end.
EPISODE_SOURCES = frozenset({
    "presence_stays", "presence_trips", "rollup_colocation", "rollup_outing",
})

SEARCHABLE_SOURCES = MappingProxyType({
    "activity_session": ("activity", "title"),
    "activity_event": ("activity", "title"),
    "graph_exchange": ("text",),
    "media_item": ("title", "description"),
    "presence_stays": ("subject_id", "place_label", "valid_from", "valid_to"),
    "presence_trips": ("subject_id", "sequence", "valid_from", "valid_to"),
    "rollup_colocation": ("persons", "place_label", "valid_from", "valid_to"),
    "rollup_outing": ("persons", "place_label", "district", "city", "valid_from", "valid_to"),
    "fetched_pages": ("url",),
    "social_item": ("caption", "alt_text"),
    "nora_act_outcome": ("document",),
    "graph_deed": ("text",),
    "claim": ("content",),
    "intention": ("content", "done_when", "holds_while", "drop_when"),
    "entity": ("name", "aliases"),
})

NON_GRAPH_TABLES: MappingProxyType[str, NonGraphReason] = MappingProxyType({
    "access_statement": "operational",
    "activity_head": "operational",
    "activity_admission": "operational",
    "analytics_watermark": "operational",
    "artifacts": "blob storage",
    "assess_report": "operational",
    "blob_tombstone": "blob storage",
    "bridge_action": "operational",
    "bridge_event": "transport",
    "bridge_event_alias": "transport",
    "bridge_work": "transport",
    "browser_tasks": "operational",
    "claim": "graph kind",
    "cognition_carry": "operational",
    "cognition_self_wake": "operational",
    "cognition_session": "operational",
    "cognition_session_close": "legacy",
    "cognition_wake": "operational",
    "cognition_wake_outcome": "operational",
    "comprehend_result": "legacy",
    "comprehend_web_page": "legacy",
    "compute_job_lease": "operational",
    "compute_jobs": "operational",
    "computer_exports": "blob storage",
    "computer_sessions": "operational",
    "computer_tasks": "operational",
    "config_revision": "operational",
    "room_roster": "operational",
    "consolidation_watermark": "operational",
    "culture": "legacy",
    "culture_revision": "legacy",
    "decision_log": "operational",
    "deploy_revision": "operational",
    "doctrine_revision": "operational",
    "document_operation": "operational",
    "document_revision": "operational",
    "document_state": "operational",
    "documents": "operational",
    "dream_schedule_state": "operational",
    "edge": "graph kind",
    "entity": "graph kind",
    "event_revision": "legacy",
    "event_rsvps": "legacy",
    "events": "legacy",
    "exchange_observation": "legacy",
    "extraction": "legacy",
    "extraction_attempt": "legacy",
    "extraction_claim": "legacy",
    "extraction_queue": "legacy",
    "expired_coverage": "operational",
    "fact": "legacy",
    "fact_asserter": "legacy",
    "fact_candidate": "legacy",
    "fact_entity": "legacy",
    "fact_premise": "legacy",
    "geocode_cache": "operational",
    "pending_pass_stimulus": "operational",
    "graph_stimulus": "graph kind",
    "graph_replay_receipt": "operational",
    "graph_replay_receipt_input": "derived",
    "graph_replay_ready_input": "derived",
    "graph_replay_unknown_input": "derived",
    "graph_replay_ready_state": "derived",
    "graph_stimulus_claim": "operational",
    "instagram_summons": "transport",
    "intention": "graph kind",
    "language_observation": "legacy",
    "legacy_entity": "legacy",
    "legacy_graph_arrival": "legacy",
    "legacy_graph_refusal": "legacy",
    "legacy_memory_work_item": "legacy",
    "legacy_relation": "legacy",
    "legacy_relation_evidence": "legacy",
    "lesson": "legacy",
    "lesson_revision": "legacy",
    "managed_account": "operational",
    "managed_alias": "operational",
    "managed_authority_block": "operational",
    "managed_identifier": "operational",
    "managed_identity_hold": "operational",
    "managed_link_decision": "operational",
    "managed_link_delivery": "operational",
    "managed_link_request": "operational",
    "managed_membership": "operational",
    "managed_membership_support": "operational",
    "managed_observation": "operational",
    "managed_operation": "operational",
    "managed_person": "operational",
    "managed_scoped_name": "operational",
    "media_objects": "blob storage",
    "memo": "legacy",
    "memo_revision": "legacy",
    "memory_edge": "legacy",
    "memory_index_state": "legacy",
    "graph_search": "derived",
    "graph_restore_revocation": "derived",
    "graph_media_revocation": "derived",
    "graph_claim_revocation": "derived",
    "graph_aggregate_revocation": "derived",
    "memory_node": "legacy",
    "memory_operation": "operational",
    "memory_projection_queue": "legacy",
    "music_queue": "operational",
    "music_session": "operational",
    "note": "legacy",
    "note_candidate": "legacy",
    "note_entity": "legacy",
    "note_merge_decision": "legacy",
    "note_revision": "legacy",
    "notebook_entry": "legacy",
    "notebook_entry_revision": "legacy",
    "otp_attempt": "operational",
    "otp_challenge": "operational",
    "presence_corridor_speed": "legacy",
    "presence_fixes": "operational",
    "presence_member_state": "operational",
    "profile": "legacy",
    "profile_dispute": "legacy",
    "profile_line": "legacy",
    "reasoning_strip_log": "operational",
    "registry": "graph kind",
    "reminders": "legacy",
    "rendered_claim": "legacy",
    "resource_channel_observation": "operational",
    "revision_blob": "blob storage",
    "rollup_build": "operational",
    "rollup_fold_state": "operational",
    "room_exchange": "legacy",
    "room_lexeme": "legacy",
    "room_portrait": "legacy",
    "row_history": "operational",
    "self_tension": "operational",
    "social_perception": "operational",
    "source_health": "operational",
    "standing": "legacy",
    "standing_commitment": "legacy",
    "standing_commitment_revision": "legacy",
    "standing_decision": "legacy",
    "standing_decision_revision": "legacy",
    "standing_revision": "legacy",
    "standing_thread": "legacy",
    "standing_thread_revision": "legacy",
    "sticker_index": "blob storage",
    "stimulus": "legacy",
    "stimulus_claim": "legacy",
    "stimulus_pending": "legacy",
    "stimulus_retraction": "legacy",
    "tag_debounce_state": "operational",
    "tag_trace": "operational",
    "turn_verdict": "operational",
    "version_announcements": "transport",
    "video_readings": "legacy",
})
