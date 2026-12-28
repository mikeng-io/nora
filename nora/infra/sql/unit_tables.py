# ruff: noqa: S608 — every table and column name comes from the declarations, never from input
"""Declare for each table what of one unit it keeps, so that a unit can be erased whole
(`unit_erasure`). A table that is declared nowhere fails the tests."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from nora.infra.sql.history import HISTORY_TABLES

__all__ = ["BY_HASH", "ERASED", "LOOSENED", "NOTHING", "STAYS", "WHOLE", "Held", "Loosened"]

# A condition reads `t.column` as text and `j.column` as JSON, so that the same one finds a row and
# every earlier version of it in `row_history`. `unit_erasure.Erasing` names its parameters.
_COLUMN = re.compile(r"\b([tj])\.(\w+)")


@dataclass(frozen=True, slots=True)
class Held:
    """The rows of the unit in one table: by their own columns, or through a row they hang on."""

    own: str = "false"
    # The column, the table it points to and the column it names there.
    through: tuple[tuple[str, str, str], ...] = ()

    def rows(self) -> str:
        """The condition over the table itself, called `t`."""
        return self._with(
            lambda kind, column: f"to_jsonb(t.{column})" if kind == "j" else f"t.{column}")

    def earlier(self) -> str:
        """The same over `row_history h`, whose rows of the table are chosen by the caller."""
        return self._with(lambda kind, column: f"(h.image->{'' if kind == 'j' else '>'}'{column}')")

    def _with(self, column: Callable[[str, str], str]) -> str:
        found = [_COLUMN.sub(lambda m: column(m[1], m[2]), self.own)]
        for own, parent, key in self.through:
            held = ERASED[parent]
            there = column("t", own) + "::text"
            found.append(f"{there} IN (SELECT t.{key}::text FROM {parent} t WHERE {held.rows()})")
            if parent in HISTORY_TABLES:
                found.append(
                    f"{there} IN (SELECT h.image->>'{key}' FROM row_history h "
                    f"WHERE h.table_name = '{parent}' AND ({held.earlier()}))")
        return " OR ".join(f"({one})" for one in found if one != "false")


@dataclass(frozen=True, slots=True)
class Loosened:
    """A row that is not the unit's alone: it stays, and what names the unit goes from it."""

    where: Held
    change: str


def _here(platform: str = "platform", chat: str = "conversation_id") -> str:
    return f"(t.{platform} || ':' || t.{chat}) = ANY(:rooms)"


def _says(column: str, among: str) -> str:
    """Any value within the JSON is one of these."""
    return (f"EXISTS (SELECT 1 FROM jsonb_path_query(j.{column}, '$.**') v "
            f"WHERE v #>> '{{}}' = ANY({among}))")


_UNIT = "t.unit = :unit"
_ROOM = _here()
_CHAT = "t.conversation_id = ANY(:chats)"
_NAMED = "t.scope_id = ANY(:names)"
_SCOPED = "t.scope_kind IN ('unit', 'space', 'room') AND t.scope_id = ANY(:names)"
_GUILD = "t.guild_id = ANY(:guilds)"


def _or_unplaced(place: str) -> str:
    """A row that was never given its unit is of the unit whose room it was written in."""
    return f"t.unit = :unit OR (t.unit IS NULL AND {place})"


def _declared(said: Mapping[str, str | Held]) -> Mapping[str, Held]:
    return MappingProxyType({
        table: Held(one) if isinstance(one, str) else one for table, one in said.items()})


def _of(column: str, parent: str, key: str = "id") -> Held:
    return Held(through=((column, parent, key),))


def _culture(key: str) -> str:
    """The key is a unit's or a room's, and may add whose it is or about whom."""
    return f"regexp_replace(t.{key}, '#(unit|nora|character:.*)$', '') = ANY(:names)"


_ORIGIN = _or_unplaced("t.origin_room = ANY(:rooms)")

#: Whose rows are erased, in this order: whatever a foreign key or another condition reads comes
#: after what reads it. What could make a new row of the unit goes first.
ERASED: Mapping[str, Held] = _declared({
    "managed_membership_support": _SCOPED,
    "managed_membership": _SCOPED,
    "managed_scoped_name": _SCOPED,
    "managed_observation": _SCOPED,
    "access_statement": (
        "t.resource_kind IN ('unit', 'space', 'room') AND t.resource_key = ANY(:names)"),
    "tool_permit": "t.resource_key = ANY(:names)",
    "consolidation_watermark": _NAMED,
    "dream_schedule_state": _NAMED,
    "room_hold": "t.room = ANY(:names)",
    "work_hold": "t.work = ANY(:names)",
    "tag_debounce_state": _ROOM,
    # What was still to be done.
    "reminders": _ROOM,
    "drafts": f"{_here()} OR {_here('source_platform', 'source_conversation_id')}",
    "bridge_action": Held(_says("request", ":chats"), (("message_id", "messages", "id"),)),
    "bridge_work": Held(_here(), (("event_id", "bridge_event", "id"),)),
    "bridge_event_alias": _of("event_ref", "bridge_event"),
    "bridge_event": _ROOM,
    "instagram_summons": _of("message_id", "messages"),
    "compute_job_lease": _of("job_id", "compute_jobs"),
    "artifacts": Held(through=(("id", "compute_jobs", "artifact_id"),
                               ("id", "computer_exports", "artifact_id"))),
    "compute_jobs": _ROOM,
    "version_announcements": _ROOM,
    "extraction_queue": _UNIT,
    "extraction_attempt": _of("extraction_id", "extraction"),
    "extraction_claim": _UNIT,
    "extraction": _UNIT,
    "music_queue": _GUILD,
    "music_session": _GUILD,
    "music_work": _UNIT,
    "music_lists": _UNIT,
    "music_operations": _UNIT,
    "music_sounds": _of("song", "music_songs"),
    "music_songs": _UNIT,
    # The unit's computer.
    "browser_tasks": "t.scope = ANY(:names)",
    "computer_tasks": f"t.scope = ANY(:names) OR {_says('origin', ':chats')}",
    "computer_events": (
        f"t.unit = :unit OR (t.unit IS NULL AND (t.scope = ANY(:names) OR {_here()}))"),
    "computer_exports": f"t.scope = ANY(:names) OR {_here()}",
    "computer_sessions": f"t.scope = ANY(:names) OR {_here()}",
    # Her loop.
    "stimulus_pending": _UNIT,
    "stimulus_claim": _UNIT,
    "stimulus_retraction": _UNIT,
    "stimulus": _UNIT,
    "comprehend_result": _of("session_id", "cognition_session"),
    "comprehend_web_page": _UNIT,
    "cognition_session_close": _of("session_id", "cognition_session"),
    "cognition_self_wake": _UNIT,
    "cognition_carry": _UNIT,
    "cognition_wake_outcome": _UNIT,
    "cognition_wake": _UNIT,
    "cognition_session": _UNIT,
    "pending_pass_stimulus": _UNIT,
    "graph_stimulus_claim": _UNIT,
    "graph_stimulus": _UNIT,
    "graph_replay_receipt_input": _UNIT,
    "graph_replay_ready_input": _UNIT,
    "graph_replay_ready_state": _UNIT,
    "graph_replay_unknown_input": _UNIT,
    "graph_replay_receipt": _UNIT,
    "graph_aggregate_revocation": _UNIT,
    "graph_claim_revocation": _UNIT,
    "graph_restore_revocation": _UNIT,
    # Deleting one writes the search rows of its pictures again, so those come later.
    "graph_media_revocation": _UNIT,
    "forget_request": _UNIT,
    # What she knows.
    "claim_support": _UNIT,
    "lesson_tally": _UNIT,
    "intention_verdict": _UNIT,
    "intention_stop": _UNIT,
    "dispute": _UNIT,
    "watch_result": _UNIT,
    "edge": _UNIT,
    "claim": _UNIT,
    "intention": _UNIT,
    "entity": _UNIT,
    "graph_deed": _UNIT,
    "graph_exchange": _UNIT,
    "face_reference": _UNIT,
    "face_weighed": _UNIT,
    "profile_dispute": _UNIT,
    "profile_line": _UNIT,
    "profile": _UNIT,
    # Where people were and what they did, each unit's own copy.
    "presence_corridor_speed": _of("corridor_id", "presence_corridors"),
    "presence_corridors": _UNIT,
    "presence_derived_places": _UNIT,
    "presence_event": _UNIT,
    "presence_occupancy": _UNIT,
    "presence_place_rhythm": _UNIT,
    "presence_stays": _UNIT,
    "presence_trips": _UNIT,
    "presence_places": _UNIT,
    "presence_fixes": _UNIT,
    "place_operation": _of("subject", "unit_place"),
    "unit_place": _UNIT,
    "expired_coverage": _UNIT,
    "activity_head": "j.units = to_jsonb(ARRAY[:unit])",
    "activity_event": _UNIT,
    "activity_session": _UNIT,
    "rollup_colocation": _UNIT,
    "rollup_coplay": _UNIT,
    "rollup_daybook": _UNIT,
    "rollup_outing": _UNIT,
    "rollup_response": _UNIT,
    "rollup_tie": _UNIT,
    "social_perception": "j.units = to_jsonb(ARRAY[:unit])",
    "social_item_count": _UNIT,
    "social_item_state": _UNIT,
    "social_item": _UNIT,
    "social_poll": _UNIT,
    # The memory before the graph.
    "memory_projection_queue": (
        "(t.kind, t.source_id) IN (SELECT n.kind, n.source_id FROM memory_node n WHERE "
        "n.unit = :unit OR (n.unit IS NULL AND n.origin_room = ANY(:rooms)))"),
    "memory_edge": Held(
        "EXISTS (SELECT 1 FROM memory_node n WHERE (n.unit = :unit OR "
        "(n.unit IS NULL AND n.origin_room = ANY(:rooms))) AND "
        "((n.kind, n.source_id) = (t.src_kind, t.src_id) "
        "OR (n.kind, n.source_id) = (t.dst_kind, t.dst_id)))"),
    "memory_node": _ORIGIN,
    "memory_operation": _UNIT,
    "legacy_graph_refusal": Held(through=(("part_id", "legacy_entity", "id"),
                                          ("part_id", "legacy_relation", "id"))),
    "legacy_graph_arrival": _UNIT,
    "legacy_memory_work_item": _UNIT,
    "legacy_relation_evidence": Held(through=(("relation_id", "legacy_relation", "id"),
                                              ("entity_id", "legacy_entity", "id"))),
    "legacy_relation": _UNIT,
    "legacy_entity": _UNIT,
    "note_entity": _of("note_id", "note"),
    "note_merge_decision": _UNIT,
    "note_revision": _of("note_id", "note"),
    "note_candidate": _UNIT,
    "decision_log": _UNIT,
    "note": _UNIT,
    "notebook_entry_revision": _of("entry_id", "notebook_entry"),
    "notebook_entry": _UNIT,
    "fact_asserter": _of("fact_id", "fact"),
    "fact_premise": Held(through=(("fact_id", "fact", "id"), ("premise_fact_id", "fact", "id"))),
    "fact": _UNIT,
    "fact_candidate": _UNIT,
    "fact_entity": _UNIT,
    "event_rsvps": _of("event_id", "events"),
    "event_revision": _of("event_id", "events"),
    "events": "t.unit_id = :unit",
    "lesson_revision": _of("lesson_id", "lesson"),
    "lesson": _UNIT,
    "memo_revision": _of("memo_id", "memo"),
    "memo": _UNIT,
    "self_tension": _UNIT,
    "culture": _culture("key"),
    "culture_revision": _culture("culture_key"),
    "standing_revision": _ROOM,
    "standing": _ROOM,
    "standing_commitment_revision": _UNIT,
    "standing_commitment": _UNIT,
    "standing_decision_revision": _UNIT,
    "standing_decision": _UNIT,
    "standing_thread_revision": _UNIT,
    "standing_thread": _UNIT,
    "language_observation": "t.scope_id = ANY(:names) OR t.conversation_id = ANY(:chats)",
    "exchange_observation": "t.scope_id = ANY(:names) OR t.conversation_id = ANY(:chats)",
    "room_lexeme": _NAMED,
    "room_exchange": _NAMED,
    "room_portrait": _NAMED,
    "rendered_claim": _or_unplaced("t.conversation_id = ANY(:chats)"),
    # What was said, and what she did about it.
    "document_operation": _of("subject", "documents"),
    "document_state": _of("document_id", "documents"),
    "document_revision": _of("document_id", "documents"),
    "documents": _ROOM,
    "fetched_pages": _or_unplaced("t.conversation_id = ANY(:chats)"),
    "reasoning_strip_log": _of("tag_id", "tag_trace", "tag_id"),
    "turn_verdict": _CHAT,
    "tag_trace": _or_unplaced("t.conversation_id = ANY(:chats)"),
    "tool_call_log": _or_unplaced("t.conversation_id = ANY(:chats)"),
    "nora_pass_output": _ORIGIN,
    "nora_act_outcome": _ORIGIN,
    "nora_act": _ORIGIN,
    "platform_object_state": _or_unplaced(_here()),
    "platform_observation": _or_unplaced(_here()),
    "media_item": _ORIGIN,
    "message_reaction": _ORIGIN,
    "message_edit": _ORIGIN,
    "message_delete": _ORIGIN,
    "messages": _or_unplaced(_here()),
    # Every one of these is a row for each graph row above, so they come last of those.
    "graph_search": _UNIT,
    "registry": _UNIT,
    # Only what a setting said before: it is not erased while one names the unit now.
    "setting": "t.text_value = :unit",
    # The settings as they were read at an earlier start, whole files that name the unit.
    "revision_blob": (
        "t.sha256 IN (SELECT c.content_sha256 FROM config_revision c) AND t.content ~ :written"),
    # The unit itself.
    "room_name": Held(_here(chat="chat_id")),
    "room_roster": _ROOM,
    "resource_channel_observation": _GUILD,
    "resource_channel_listing": _GUILD,
    "platform_address": "t.room_key = ANY(:names) OR t.space_key = ANY(:names)",
    "room": "t.unit_key = :unit",
    "space": "t.unit_key = :unit",
    "unit": "t.key = :unit",
    "resource": "t.kind IN ('unit', 'space', 'room') AND t.key = ANY(:names)",
})

#: Shared rows that name the unit beside others, or whose sums hold for the installation.
LOOSENED: Mapping[str, Loosened] = MappingProxyType({
    "activity_head": Loosened(
        Held("j.units ? :unit"), "units = array_remove(units, :unit)"),
    "social_perception": Loosened(
        Held("j.units ? :unit"), "units = array_remove(units, :unit)"),
    "source_health": Loosened(
        Held("j.units ? :unit OR j.registrations ? :unit"),
        "units = array_remove(units, :unit), registrations = registrations - :unit"),
    # What calls cost stays in the sums; that this group had them made does not.
    "model_call": Loosened(
        Held("t.unit_key = :unit"),
        "unit_key = NULL, pass_id = NULL, trace_id = NULL, occasion = NULL"),
    # Who did what kind of thing and when stays; to what, and in which words, does not. A name
    # that is only spelled as the unit's key is somebody else's.
    "managed_operation": Loosened(
        Held("t.kind <> 'erase_unit' AND EXISTS (SELECT 1 FROM ("
             "SELECT p->>'value' AS v FROM jsonb_path_query(j.snapshot, "
             "'$.** ? (@.type() == \"object\").keyvalue() ? "
             "(!(@.key like_regex \"name|label|note\"))') p UNION ALL "
             "SELECT p #>> '{}' FROM jsonb_path_query(j.snapshot, "
             "'$.** ? (@.type() == \"array\")[*]') p) said WHERE said.v = ANY(:names))"),
        "snapshot = '{}'::jsonb, detail = '', state = 'complete'"),
})

#: What was made from bytes or belongs to them, by the column with their hash: it goes when nobody
#: else's row names those bytes.
BY_HASH: Mapping[str, str] = MappingProxyType({
    "media_objects": "sha256",
    "video_readings": "sha256",
    "sticker_index": "sha256",
    "small_copy": "original_sha256",
    "blob_tombstone": "sha256",
})

#: Rows point at rows of the same table, so all of a unit's go in one statement.
WHOLE = frozenset({
    "event_revision", "fact", "legacy_entity", "legacy_relation", "note",
    "notebook_entry_revision",
})

#: What touches a unit and stays all the same, and why.
STAYS: Mapping[str, str] = MappingProxyType({
    "row_history": "the earlier versions of rows: they go with the rows, table by table",
    "unit_erasure": "says which unit is being erased; empty again once that is done",
    "config_revision": "when which settings file was read, by its hash; the text goes",
    "deploy_revision": "what each start ran with; the key of a unit at most",
    "setting_request": "what a person asked of a setting; the key of a unit at most",
    "rollup_fold_state": (
        "where a person is just now, one row for all their units; it is led over to the copies "
        "of their other units first"),
    "presence_member_state": "a person's state in their own circle, which no unit owns",
    "source_health_stretch": "whether a source answered, by its own name",
    "geocode_cache": "the address of a point on the map; nobody's",
    "assess_report": "nightly counts with a few row ids, no words",
    "face_refusal": "a person's own word that a picture is not them",
    "face_operation": "what a person did with their own face",
    "file_uploads": "files a person has not sent anywhere; they go within a day",
    "notified_device": "a person's device; the number of a line it is owed at most",
    "account_relink": "a person's own account",
    "managed_link_decision": "a person's own accounts",
    "managed_link_delivery": "a person's own accounts",
    "managed_link_request": "a person's own accounts",
})

#: What holds nothing of any unit.
NOTHING = frozenset({
    "activity_admission", "alembic_version", "analytics_watermark", "connection", "credential",
    "credential_event", "doctrine_revision", "feature_change", "host_connection",
    "managed_account", "managed_alias", "managed_authority_block", "managed_identifier",
    "managed_identity_hold", "managed_person", "memory_index_state", "model_price",
    "notified_device_operation", "otp_attempt", "otp_challenge", "otp_claim", "person_consent",
    "person_look", "portal_open", "rollup_build",
})
