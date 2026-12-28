# ruff: noqa: S608 — every table and column name comes from the declarations, never from input
"""Declare for each table what of one unit it keeps, so that a unit can be erased whole
(`unit_erasure`). A table that is declared nowhere fails the tests."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType

from nora.infra.sql.history import HISTORY_TABLES

__all__ = [
    "BY_HASH", "ECHOES", "ERASED", "LOOSENED", "MADE", "NOTHING", "STAYS", "WHOLE", "Held",
    "Loosened", "written_after",
]

# A condition reads `t.column` as text and `j.column` as JSON, so that the same one finds a row and
# every earlier version of it in `row_history`. `unit_erasure` names its parameters. `{since}` and
# `{until}` are when a row was written and when it stopped being so; for a row as it is, now.
_COLUMN = re.compile(r"\b([tj])\.(\w+)")
_NOW = "(extract(epoch FROM now()) * 1000)"
_LIVE = {"{since}": _NOW, "{until}": _NOW}
_EARLIER = {"{since}": "(extract(epoch FROM h.recorded_at) * 1000)",
            "{until}": "(extract(epoch FROM coalesce(h.superseded_at, now())) * 1000)"}


@dataclass(frozen=True, slots=True)
class At:
    """Where and when a row was written that says no unit. It is the unit's where the place never
    was another's, else when the unit had the place in all of that time."""

    # What names the place, and among which names of the unit's own places it is looked for.
    where: str
    among: str
    # Milliseconds; the time from the first to the last of them. One that is empty does not count.
    when: tuple[str, ...]
    # Only of these rows; of the others something better tells whose they are.
    only: str = "true"
    # Whether the time is enough. What refuses a deletion lets none go by it.
    timed: bool = True


def _sure(at: At) -> str:
    within = f" OR {_in(at, 'own')}" if at.timed else ""
    return f"({at.only}) AND ({at.where} = ANY(:{at.among}){within})"


def _unsure(places: tuple[At, ...]) -> str:
    return " OR ".join(
        f"(({at.only}) AND {at.where} = ANY(:shared) AND NOT {_in(at, 'their')}"
        + (f" AND NOT {_in(at, 'own')}" if at.timed else "") + ")" for at in places) or "false"


def _in(at: At, whose: str) -> str:
    times = ", ".join(at.when)
    return (f"({at.where} = ANY(:shared) AND EXISTS (SELECT 1 FROM "
            f"unnest(:{whose}_names, :{whose}_since, :{whose}_until) s(name, since, until) "
            f"WHERE s.name = {at.where} AND s.since <= least({times}) "
            f"AND s.until >= greatest({times})))")


def written_after(at: At) -> str:
    """The rows of others that were written where this unit had been before."""
    return _live(f"({at.only}) AND {_in(at, 'their')} AND EXISTS (SELECT 1 FROM "
                 "unnest(:own_names, :own_since, :own_until) s(name, since, until) "
                 f"WHERE s.name = {at.where} AND s.until < {at.when[0]})")


@dataclass(frozen=True, slots=True)
class Through:
    """The rows whose column names a row of the unit's in another table, by that one's key."""

    column: str
    parent: str
    key: str = "id"
    # Nothing in the database keeps the row from staying when the other one goes.
    outlives: bool = False


@dataclass(frozen=True, slots=True)
class Held:
    """The rows of the unit in one table: by their own columns, by the row they hang on, or by
    where and when they were written."""

    own: str = "false"
    through: tuple[Through, ...] = ()
    at: tuple[At, ...] = ()
    # The rows that say themselves that nobody knows whose they are.
    nobody: str = "false"

    def rows(self) -> str:
        """The condition over the table itself, called `t`."""
        return _live(" OR ".join(f"({one})" for one in (
            self.own, *map(_sure, self.at), *map(_by_parent, self.through))
            if one != "false"))

    def earlier(self) -> str:
        """The same over `row_history h`, whose rows of the table are chosen by the caller."""
        return " OR ".join(f"({one})" for one in (
            _earlier(self.own), *(_earlier(_sure(at)) for at in self.at),
            *(_live_parent(_earlier(f"t.{one.column}"), one) for one in self.through),
            *(_gone_parent(_earlier(f"t.{one.column}"), one) for one in self.through
              if one.parent in HISTORY_TABLES)) if one != "false")

    def unsure(self) -> str:
        """The rows of which nobody can tell whether they are the unit's."""
        return (f"({_live(_unsure(self.at))} OR {_live(self.nobody)}) "
                f"AND NOT coalesce({self.rows()}, false)")

    def unsure_earlier(self) -> str:
        return f"({_earlier(_unsure(self.at))}) AND NOT coalesce({self.earlier()}, false)"


def _live(said: str) -> str:
    said = _COLUMN.sub(
        lambda m: f"to_jsonb(t.{m[2]})" if m[1] == "j" else f"t.{m[2]}", said)
    return _timed(said, _LIVE)


def _earlier(said: str) -> str:
    return _timed(_COLUMN.sub(
        lambda m: f"(h.image->{'' if m[1] == 'j' else '>'}'{m[2]}')", said), _EARLIER)


def _timed(said: str, times: Mapping[str, str]) -> str:
    for token, moment in times.items():
        said = said.replace(token, moment)
    return said


def _by_parent(one: Through) -> str:
    found = _live_parent(f"t.{one.column}", one)
    if one.outlives and one.parent in HISTORY_TABLES:
        found += f" OR {_gone_parent(f't.{one.column}', one)}"
    return found


def _live_parent(there: str, one: Through) -> str:
    return (f"{there}::text IN (SELECT t.{one.key}::text FROM {one.parent} t "
            f"WHERE {ERASED[one.parent].rows()})")


def _gone_parent(there: str, one: Through) -> str:
    """A row that is still there says itself whose it is, whatever an earlier version said."""
    return (f"{there}::text IN (SELECT h.image->>'{one.key}' FROM row_history h "
            f"WHERE h.table_name = '{one.parent}' AND ({ERASED[one.parent].earlier()}) "
            f"EXCEPT SELECT t.{one.key}::text FROM {one.parent} t)")


@dataclass(frozen=True, slots=True)
class Loosened:
    """A row that is not the unit's alone: it stays, and what names the unit goes from it."""

    where: Held
    change: str
    # Every other column of the table. One that is in neither fails the tests.
    keeps: frozenset[str]
    # Of those rows the ones that name nobody else. They go whole.
    alone: str = "false"

    def sets(self) -> frozenset[str]:
        return frozenset(re.findall(r"(?:^|, )(\w+) = ", self.change))


def _time(column: str) -> str:
    return f"(extract(epoch FROM (t.{column})::timestamptz) * 1000)"


def _ms(column: str) -> str:
    return f"(t.{column})::numeric"


def _room(
    *when: str, platform: str = "t.platform", chat: str = "t.conversation_id",
    only: str = "true", timed: bool = True,
) -> At:
    return At(f"({platform} || ':' || {chat})", "rooms", when, only, timed)


def _chat(when: str, only: str = "true") -> At:
    """For a row that says no platform."""
    return At("t.conversation_id", "chats", (when,), only)


def _name(column: str, *when: str, only: str = "true") -> At:
    return At(column, "names", when, only)


def _at(*places: At) -> Held:
    return Held(at=places)


_UNIT = "t.unit = :unit"
_UNPLACED = "t.unit IS NULL"


def _or_at(place: At) -> Held:
    """A row that was never given its unit is of the unit whose place it was written in."""
    return Held(_UNIT, at=(replace(place, only=_UNPLACED),))


def _declared(said: Mapping[str, str | Held]) -> Mapping[str, Held]:
    return MappingProxyType({
        table: Held(one) if isinstance(one, str) else one for table, one in said.items()})


def _of(column: str, parent: str, key: str = "id", *, outlives: bool = False) -> Held:
    return Held(through=(Through(column, parent, key, outlives),))


def _scoped(*when: str) -> Held:
    """What is so for a unit, a server or a room: for as long as the row stands."""
    return Held("t.scope_kind = 'unit' AND t.scope_id = ANY(:keys)", at=(_name(
        "t.scope_id", *when, "{until}", only="t.scope_kind IN ('space', 'room')"),))


def _owner(key: str, *when: str) -> Held:
    """The key is a unit's or a room's, and may add about whom it is and from which source."""
    return _at(_name(
        f"regexp_replace(t.{key}, '(#(unit|nora|character:[^\\x1f]*))?(\\x1f.*)?$', '')", *when))


def _hung(*when: str) -> Held:
    """What hangs on a message goes with it; one whose message is gone is known by its room."""
    return Held(_UNIT, (Through("message_id", "messages"),), (_origin(*when),))


def _guild(*when: str) -> At:
    return At("t.guild_id", "guilds", when)


def _origin(*when: str, timed: bool = True) -> At:
    return At("t.origin_room", "rooms", when, _UNPLACED, timed)


_CREATED, _UPDATED = _time("created_at"), _time("updated_at")


def _acted(*through: Through) -> Held:
    return Held(_UNIT, through, (_origin(_time("asserted_at"), timed=False),))


def _memory_node() -> Held:
    return Held(_UNIT, at=(_origin(_ms("at_ms")),))


_NODES = f"(SELECT t.kind, t.source_id FROM memory_node t WHERE {_memory_node().rows()})"
# An entry of the audit log is of the unit it says. One that says none is about the unit where it
# was done to the unit or a place of it, and to no other unit's.
_ENTRY = (
    "t.unit_id::text = ANY(:keys) OR (t.unit_id IS NULL AND {0} = ANY(:keys)) AND NOT {0} "
    "<> ALL(:keys)))").format("EXISTS (SELECT 1 FROM audit_log_target g WHERE g.entry_id = t.id "
                              "AND g.resource_id::text")
# What became of an arrival says its unit; one still on its way says only where it came from.
_ARRIVED = "coalesce(j.payload #>> '{handoff,unit}', j.payload #>> '{ingest_ended,unit}')"

#: Whose rows are erased, in this order: whatever a foreign key or another condition reads comes
#: after what reads it. What could make a new row of the unit goes first.
ERASED: Mapping[str, Held] = _declared({
    "managed_membership_support": _scoped(_CREATED),
    "managed_membership": _scoped(_CREATED),
    "managed_scoped_name": _scoped(_CREATED),
    "managed_observation": _scoped(_CREATED),
    # The registry's keys and ids are of whoever has the place now.
    "access_statement": Held(
        "t.resource_kind IN ('unit', 'space', 'room') AND t.resource_key = ANY(:keys)",
        at=(_name("t.resource_key", _CREATED, "{until}",
                  only="t.resource_kind IN ('space', 'room')"),)),
    "tool_permit": Held("t.resource_id::text = ANY(:keys)", at=(
        _name("t.resource_id::text", "{since}", "{until}"),)),
    "consolidation_watermark": _owner("scope_id", _UPDATED, "{until}"),
    "dream_schedule_state": _owner("scope_id", _UPDATED, "{until}"),
    "room_hold": _at(_name("t.room", _time("held_until"))),
    "work_hold": _at(_name("t.work", _time("held_until"))),
    "tag_debounce_state": _at(_room(_UPDATED, "{until}")),
    # What was still to be done.
    "reminders": _at(_room(_CREATED)),
    # Asked in one room for another; it is the asking one's, or of the other when that was private.
    "drafts": _at(
        _room(_time("made_at"), platform="t.source_platform", chat="t.source_conversation_id"),
        _room(_time("made_at"), only=(
            "NOT EXISTS (SELECT 1 FROM messages m WHERE m.conversation_type = 'group' "
            "AND m.platform = t.source_platform "
            "AND m.conversation_id = t.source_conversation_id)"))),
    # Where it was to go, and nothing that its words say.
    "bridge_action": Held(through=(Through("message_id", "messages"),), at=(
        _room(_CREATED, chat="(j.request #>> '{target,id}')",
              only="t.message_id IS NULL AND j.request #>> '{target,kind}' IS DISTINCT FROM 'dm'"),
    )),
    "bridge_work": Held(
        "j.payload->>'unit' = :unit", (Through("event_id", "bridge_event"),),
        (_room(_CREATED, only="t.event_id IS NULL AND j.payload->>'unit' IS NULL"),)),
    "bridge_event_alias": _of("event_ref", "bridge_event"),
    "bridge_event": Held(f"{_ARRIVED} = :unit", at=(
        _room(_ms("received_ms"), only=f"{_ARRIVED} IS NULL"),)),
    "compute_job_lease": _of("job_id", "compute_jobs"),
    "artifacts": Held(through=(
        Through("id", "compute_jobs", "artifact_id", outlives=True),
        Through("id", "computer_exports", "artifact_id", outlives=True))),
    "compute_jobs": _at(_room(_CREATED)),
    "version_announcements": _at(_room(_time("announced_at"))),
    "extraction_queue": _UNIT,
    "extraction_attempt": _of("extraction_id", "extraction"),
    "extraction_claim": _UNIT,
    "extraction": _UNIT,
    "music_queue": _at(_guild(_time("added_at"))),
    "music_session": _at(_guild(_UPDATED, "{until}")),
    "music_work": _UNIT,
    "music_lists": _UNIT,
    "music_operations": _UNIT,
    "music_sounds": _of("song", "music_songs"),
    "music_songs": _UNIT,
    # The unit's computer.
    "browser_tasks": "t.scope = ANY(:names)",
    "computer_tasks": Held("t.scope = ANY(:names)", at=(_room(
        _CREATED, platform="(j.origin->>'platform')", chat="(j.origin->>'conversation_id')"),)),
    "computer_events": Held(
        "t.unit = :unit OR (t.unit IS NULL AND t.scope = ANY(:names))",
        at=(_room(_CREATED, only=_UNPLACED, timed=False),)),
    "computer_exports": Held("t.scope = ANY(:names)", at=(_room(_CREATED, timed=False),)),
    "computer_sessions": Held("t.scope = ANY(:names)", at=(_room(_CREATED),)),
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
    "place_operation": _of("subject", "unit_place", outlives=True),
    "unit_place": _UNIT,
    "expired_coverage": _UNIT,
    "activity_event": _UNIT,
    "activity_session": _UNIT,
    "rollup_colocation": _UNIT,
    "rollup_coplay": _UNIT,
    "rollup_daybook": _UNIT,
    "rollup_outing": _UNIT,
    "rollup_response": _UNIT,
    "rollup_tie": _UNIT,
    "social_item_count": _UNIT,
    "social_item_state": _UNIT,
    "social_item": _UNIT,
    "social_poll": _UNIT,
    # The memory before the graph.
    "memory_projection_queue": f"(t.kind, t.source_id) IN {_NODES}",
    "memory_edge": f"(t.src_kind, t.src_id) IN {_NODES} OR (t.dst_kind, t.dst_id) IN {_NODES}",
    "memory_node": _memory_node(),
    "memory_operation": _UNIT,
    "legacy_graph_refusal": Held(through=(
        Through("part_id", "legacy_entity", outlives=True),
        Through("part_id", "legacy_relation", outlives=True))),
    "legacy_graph_arrival": _UNIT,
    "legacy_memory_work_item": _UNIT,
    "legacy_relation_evidence": Held(through=(
        Through("relation_id", "legacy_relation"), Through("entity_id", "legacy_entity"))),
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
    "fact_premise": Held(through=(
        Through("fact_id", "fact"), Through("premise_fact_id", "fact"))),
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
    "culture": _owner("key", _ms("updated_at"), "{until}"),
    # The one in use stays as long as what uses it.
    "culture_revision": _owner("culture_key", _ms("written_at"), (
        f"(SELECT {_NOW} FROM culture c WHERE c.head_revision_id::text = t.id::text)")),
    "standing_revision": _at(_room(_ms("updated_at"))),
    "standing": _at(_room(_ms("updated_at"))),
    "standing_commitment_revision": _UNIT,
    "standing_commitment": _UNIT,
    "standing_decision_revision": _UNIT,
    "standing_decision": _UNIT,
    "standing_thread_revision": _UNIT,
    "standing_thread": _UNIT,
    "language_observation": Held("t.scope_id = ANY(:keys)", at=(_chat(_ms("observed_at")),)),
    "exchange_observation": Held("t.scope_id = ANY(:keys)", at=(_chat(_ms("observed_at")),)),
    "room_lexeme": _at(_name("t.scope_id", _ms("first_seen_at"), _ms("last_seen_at"))),
    "room_exchange": _at(_name("t.scope_id", _ms("first_seen_at"), _ms("last_seen_at"))),
    "room_portrait": _at(_name("t.scope_id", _ms("synthesized_at"))),
    "rendered_claim": _or_at(_chat(_ms("last_rendered_at"))),
    # What was said, and what she did about it.
    "document_operation": _of("subject", "documents", outlives=True),
    "document_state": _of("document_id", "documents"),
    "document_revision": _of("document_id", "documents"),
    # As long as somebody wrote in it.
    "documents": _at(_room(_time("recorded_at"), (
        "(SELECT max(extract(epoch FROM r.recorded_at) * 1000) "
        "FROM document_revision r WHERE r.document_id::text = t.id::text)"))),
    "fetched_pages": _or_at(_chat(_time("fetched_at"))),
    "reasoning_strip_log": _of("tag_id", "tag_trace", "tag_id", outlives=True),
    "turn_verdict": Held(
        through=(Through("tag_id", "tag_trace", "tag_id", outlives=True),), at=(_chat(
            _ms("created_at"),
            "NOT EXISTS (SELECT 1 FROM tag_trace g WHERE g.tag_id = t.tag_id)"),)),
    "tag_trace": _or_at(_room(_ms("created_at"))),
    "tool_call_log": _or_at(_chat(_CREATED)),
    "nora_pass_output": _acted(),
    "nora_act_outcome": _acted(Through("act_id", "nora_act")),
    "nora_act": _acted(),
    "platform_object_state": _or_at(_room(_CREATED, _UPDATED)),
    "platform_observation": _or_at(_room(_ms("received_ms"))),
    "media_item": _hung(_time("asserted_at")),
    "message_reaction": _hung(_ms("ts")),
    "message_edit": _hung(_ms("ts")),
    "message_delete": _hung(_ms("ts")),
    "messages": _or_at(_room(_ms("ts"))),
    # Every one of these is a row for each graph row above, so they come last of those.
    "graph_search": _UNIT,
    "registry": _UNIT,
    # policy.toml as it was read at an earlier start, whole files that have the unit.
    "revision_blob": "t.sha256 = ANY(:revisions)",
    # What she did and what was done to the unit. What another unit's entries were done to goes from
    # them where that was a place of this one, and so does the room they are of: that by the
    # foreign key, with the room.
    "audit_log_count": _of("entry_id", "audit_log"),
    "audit_log_usage": _of("entry_id", "audit_log"),
    "audit_log": Held(_ENTRY, nobody="t.unplaced"),
    "audit_log_target": ("t.resource_id::text = ANY(:keys) OR t.entry_id IN "
                         f"(SELECT t.id FROM audit_log t WHERE {_ENTRY})"),
    # The unit itself.
    "room_name": _at(_room(_time("seen_at"), "{until}", chat="t.chat_id")),
    # Who was in a room, until somebody looked again.
    "room_roster": _at(_room(_time("observed_at"), (
        "coalesce((SELECT min(extract(epoch FROM r.observed_at) * 1000) FROM room_roster r "
        "WHERE r.platform = t.platform AND r.conversation_id = t.conversation_id "
        "AND r.observed_at > (t.observed_at)::timestamptz), {until})"))),
    "resource_channel_observation": _at(_guild("{since}", "{until}")),
    "resource_channel_listing": _at(_guild(_time("listed_at"), "{until}")),
    "platform_address": Held(
        "t.room_id::text = ANY(:keys) OR t.space_id::text = ANY(:keys)",
        at=(_name("coalesce(t.room_id, t.space_id)::text", "{since}", "{until}"),)),
    "room": "t.unit_id::text = ANY(:keys)",
    "space": "t.unit_id::text = ANY(:keys)",
    "unit": "t.id::text = ANY(:keys)",
    "resource": Held("t.kind IN ('unit', 'space', 'room') AND t.id::text = ANY(:keys)", at=(
        _name("t.id::text", "{since}", "{until}", only="t.kind IN ('space', 'room')"),)),
})

# A link of two accounts of one person lists the scopes that either had, each as "kind:id".
_SUPPORTS = (
    "SELECT k FROM jsonb_object_keys(CASE jsonb_typeof({0}) WHEN 'object' THEN {0} ELSE '{{}}' END)"
    " k WHERE split_part(k, ':', 1) IN ('unit', 'space', 'room') "
    "AND substr(k, strpos(k, ':') + 1) = ANY(:names)").format
#: Where the record of a change of access or of the registry says what it was about.
_RESOURCES = ("->>'resource'", "->>'unit'", "#>> '{asked,unit}'", "#>> '{asked,subject}'")

_OPERATION = frozenset({
    "id", "operation_id", "kind", "steps", "outcome", "actor", "created_at", "updated_at"})
_ALONE = "j.units = to_jsonb(ARRAY[:unit])"

#: Shared rows that name the unit beside others, or whose sums hold for the installation. None of
#: these tables is in `ERASED`.
LOOSENED: Mapping[str, tuple[Loosened, ...]] = MappingProxyType({
    "activity_head": (Loosened(
        Held("j.units ? :unit"), "units = array_remove(units, :unit)", frozenset({
            "person_id", "source", "account_key", "observed_at", "visibility", "availability",
            "activities", "sessions"}), _ALONE),),
    "social_perception": (Loosened(
        Held("j.units ? :unit"), "units = array_remove(units, :unit)", frozenset({
            "id", "network", "item_id", "person", "origin", "outcome", "calls", "reason", "at",
            "recorded_at", "faces"}), _ALONE),),
    "source_health": (Loosened(
        Held("j.units ? :unit OR j.registrations ? :unit"),
        "units = array_remove(units, :unit), registrations = registrations - :unit", frozenset({
            "id", "source", "scope", "event", "outcome", "detail", "at_ms", "recorded_at",
            "revoked"})),),
    # What calls cost stays in the sums; that this group had them made does not.
    "model_call": (Loosened(
        Held("t.unit_key = :unit"),
        "unit_key = NULL, pass_id = NULL, trace_id = NULL, occasion = NULL, woken_by = NULL, "
        "taken_up_by = NULL", frozenset({
            "id", "at", "job", "model", "served_model", "input_tokens", "cached_tokens",
            "output_tokens", "duration_ms", "outcome", "error_type"})),),
    # Who did what kind of thing and when stays; to what, and in which words, does not. It is the
    # unit's only where its scope or its resource says so: a person may be called as the unit is.
    "managed_operation": (Loosened(
        Held("t.kind <> 'erase_unit' AND (EXISTS (SELECT 1 FROM jsonb_path_query(j.snapshot, "
             "'strict $.** ? (@.kind == \"unit\" || @.kind == \"space\" || @.kind == \"room\")'"
             ") v WHERE jsonb_typeof(v) = 'object' AND v->>'id' = ANY(:names)) OR "
             + " OR ".join(f"j.snapshot {path} = ANY(:handles)" for path in _RESOURCES) + ")",
             at=(_name("(j.snapshot->>'resource')", _CREATED), *(
                 _name(f"(j.snapshot #>> '{{{scope},id}}')", _CREATED,
                       only=f"j.snapshot #>> '{{{scope},kind}}' IN ('space', 'room')")
                 for scope in ("scope", "target_scope", "profile_scope")))),
        "snapshot = '{}'::jsonb, detail = '', state = 'complete'", _OPERATION), Loosened(
        Held("EXISTS (" + _SUPPORTS("(j.snapshot->'supports')") + ")"),
        "snapshot = jsonb_set(snapshot, '{supports}', (snapshot->'supports') - "
        "ARRAY(" + _SUPPORTS("(snapshot->'supports')") + "))",
        _OPERATION | {"state", "detail"})),
})

#: Rows of other units that may repeat what was said here, for they were written in a room after
#: this unit had it. They stay as they are, and are told.
ECHOES: Mapping[str, At] = MappingProxyType({
    "tag_trace": _room(_ms("created_at"), only="t.unit IS DISTINCT FROM :unit"),
    "extraction": At("t.origin_room", "rooms", (_CREATED,), "t.unit <> :unit"),
    "standing": _room(_ms("updated_at")),
    "standing_revision": _room(_ms("updated_at")),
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

#: The database takes these away itself with the rows they belong to, and makes some anew
#: meanwhile. So they are in no sum: it would be another one before than after.
MADE = frozenset({"graph_search", "audit_log_target"})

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
    "setting_request": "what a person asked of a setting; none of them names a unit",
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
    "instagram_summons": "what somebody asked under a public post; no room is in it",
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
    "person_look", "portal_open", "rollup_build", "service_instance", "setting",
})
