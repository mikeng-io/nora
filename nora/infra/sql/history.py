"""Declare how each table preserves system-time history so an as-of read can reconstruct state
from retained versions and append-only records. A trigger records every write path by
construction; a history that missed one write site would be silently incomplete.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.schema import ROW_HISTORY

__all__ = [
    "APPEND_ONLY",
    "CAPTURE_SETTING",
    "DEFERRED",
    "HISTORY_TABLES",
    "NOT_RESTORED",
    "append_only_as_of",
    "as_of",
    "copy_versions",
    "message_ids_as_of",
    "relink_versions",
]

#: Disable recording during restore because copying history must not assign fresh timestamps to
#: restored versions.
CAPTURE_SETTING = "nora.row_history"

#: Tables that change in place, and the columns that identify a row (the
#: trigger's arguments). Includes `sticker_index` (an in-place cache) and
#: `message_edit` (deleted by cascade when a message is pruned).
HISTORY_TABLES: dict[str, tuple[str, ...]] = {
    "pending_pass_stimulus": ("unit", "pass_id"),
    "graph_stimulus_claim": ("unit", "kind", "graph_id", "occurrence", "claimant"),
    "resource_channel_observation": ("guild_id", "channel_id"),
    # 0239_generated_ids: groups, servers and rooms, their ids and their tools.
    "resource": ("id",),
    "unit": ("id",),
    "space": ("id",),
    "room": ("id",),
    "platform_address": ("id",),
    "tool_permit": ("resource_id", "audience", "tool_server"),
    "managed_person": ("person_id",),
    "managed_account": ("account_id",),
    "managed_identifier": ("platform", "kind", "value"),
    "managed_alias": ("former_person_id",),
    "managed_membership": ("person_id", "scope_kind", "scope_id"),
    "managed_membership_support": ("person_id", "scope_kind", "scope_id", "source"),
    "access_statement": (
        "subject_id", "action", "resource_kind", "resource_key", "effect", "source",
    ),
    "managed_operation": ("operation_id",),
    "managed_authority_block": ("subject_id",),
    "managed_identity_hold": ("person_id", "operation_id"),
    "managed_link_request": ("request_id",),
    "managed_observation": ("service", "collection", "scope_kind", "scope_id"),
    "managed_scoped_name": ("person_id", "scope_kind", "scope_id"),
    "setting": ("name",),
    "legacy_graph_arrival": ("unit", "message_id", "revision"),
    # Legacy graph truth and retained work participate in the existing as-of
    # history; the graph cutover renamed them legacy_* and created the Cognitive Graph's
    # registry/entity/claim/intention/edge over the same identity history.
    "legacy_entity": ("id",),
    "legacy_relation": ("id",),
    "legacy_relation_evidence": ("id",),
    "legacy_memory_work_item": ("id",),
    "registry": ("id", "unit"),
    "graph_deed": ("unit", "graph_id"),
    "graph_exchange": ("unit", "graph_id"),
    "tool_call_log": ("id",),
    "watch_result": ("id",),
    "expired_coverage": ("id",),
    "forget_request": ("id",),
    "dispute": ("id",),
    "intention_stop": ("id",),
    "claim_support": ("claim_id", "unit"),
    "lesson_tally": ("claim_id", "unit"),
    "intention_verdict": ("intention_id", "unit"),
    "entity": ("id", "unit"),
    "claim": ("id", "unit"),
    "intention": ("id", "unit"),
    "edge": ("id", "unit"),
    "extraction": ("id",),
    "extraction_queue": ("id",),
    "extraction_claim": ("id",),
    "extraction_attempt": ("id",),
    "messages": ("id",),
    # Capture cascaded edit deletion because pruning the parent would otherwise erase edit
    # history. Removing the cascade would block pruning.
    "message_edit": ("id",),
    "note_candidate": ("id",),
    "note": ("id",),
    "culture": ("key",),
    "standing": ("platform", "conversation_id"),
    "standing_decision": ("id",),
    "standing_commitment": ("id",),
    "standing_thread": ("id",),
    "reminders": ("id",),
    "compute_jobs": ("id",),
    "instagram_summons": ("id",),
    "version_announcements": ("version", "platform", "conversation_id"),
    "dream_schedule_state": ("adaptor_name", "scope_id"),
    "consolidation_watermark": ("consolidator_name", "scope_id"),
    "analytics_watermark": ("deriver_name", "subject_id"),
    "tag_debounce_state": ("platform", "conversation_id"),
    "media_objects": ("sha256",),
    "video_readings": (
        "sha256", "provider", "model", "chunk_seconds", "chunk_max", "reading_digest",
    ),
    "presence_fixes": ("id",),
    "fetched_pages": ("conversation_id", "url"),
    "social_item": ("id",),
    "social_item_count": ("id",),
    "social_item_state": ("id",),
    "social_poll": ("id",),
    "music_queue": ("id",),
    "music_session": ("guild_id",),
    "geocode_cache": ("lat_rounded", "lng_rounded"),
    "sticker_index": ("platform", "fetch_token"),
    # Written append-only, but ON DELETE CASCADE from `messages`:
    # `message_edit`'s case exactly (0069).
    "message_reaction": ("id",),
    "message_delete": ("id",),
    # A visual attachment's item, derived from its message and deleted
    # by the same cascade. A restore copies the versions held at T and
    # `snapshot_at.seed` derives the rest from the messages it restored.
    "media_item": ("message_id", "sha256"),
    # Keep build versions because a historical read needs the Rollup that was current at that
    # instant.
    "presence_places": ("circle_id", "place_id", "unit"),
    # A place a person saved for their unit: renamed in place, deleted when it is removed.
    "unit_place": ("id",),
    "presence_stays": ("id",),
    "activity_event": ("id",),
    "activity_session": ("id",),
    "rollup_coplay": ("id",),
    "presence_event": ("id",),
    "presence_trips": ("id",),
    "presence_derived_places": ("id",),
    "presence_occupancy": ("id",),
    "presence_place_rhythm": ("subject_id", "place_id"),
    "presence_corridors": ("id",),
    "rollup_build": ("id",),
    "rollup_fold_state": ("build_id", "subject_id"),
    "rollup_colocation": ("id",),
    "rollup_outing": ("id",),
    "rollup_daybook": ("id",),
    "rollup_tie": ("id",),
    "rollup_response": ("id",),
    # 0074_event_revision: the head is the compare-and-swap cache over
    # `event_revision` (APPEND_ONLY, below).
    "events": ("id",),
    # 0153_topic_lineage: `retired` is updated in place by topic_set_status;
    # the head is a cache over `notebook_entry_revision` (APPEND_ONLY, below).
    "notebook_entry": ("id",),
    # 0082_computer_sessions: a session is
    # continued and expired in place; its versions are what it was at T.
    "computer_sessions": ("id",),
    # 0117_persona: an account's head, its `revision` bumped by every write.
    "profile": ("key",),
    # docs/design/platform/observations.md(0144): the typed observation history —
    # in place because `target_message_id` re-links a retained row when its
    # target arrives — and the fold's compare-and-swap head.
    "platform_observation": ("id",),
    "platform_object_state": ("id",),
}

#: Append-only tables a restore copies, and each one's system-time column.
APPEND_ONLY: dict[str, str] = {
    "presence_member_state": "recorded_at",
    # Retention removes expired readings, so an earlier cut proves less. The cutover places
    # readings stored without units once, and every cut keeps that placement.
    "source_health": "recorded_at",
    "nora_act": "asserted_at",
    "nora_act_outcome": "asserted_at",
    "nora_pass_output": "asserted_at",
    "managed_link_decision": "recorded_at",
    "managed_link_delivery": "created_at",
    "legacy_graph_refusal": "created_at",
    "comprehend_web_page": "recorded_at",
    "comprehend_result": "recorded_at",
    "notebook_entry_revision": "recorded_at",
    "note_revision": "recorded_at",
    # Immutable document revisions make the highest revision the current one.
    "documents": "recorded_at",
    "document_revision": "recorded_at",
    # 0087_document_state: a document's lifecycle, one row per change; the current
    # state is the latest row, so archive, delete and restore never update anything.
    "document_state": "recorded_at",
    # 0174_document_operation: append-only per-actor operation records for document changes.
    "document_operation": "recorded_at",
    "music_operations": "recorded_at",
    "notified_device_operation": "recorded_at",
    # 0178_memory_operation: append-only per-actor records of `intake` disputes and forgets.
    "memory_operation": "recorded_at",
    # 0198_saved_places: append-only per-actor records of saved, renamed and removed places.
    "place_operation": "recorded_at",
    # 0097_otp, 0184_otp_claim: a request for a one-time code, the sender's claim that made
    # its code, and the attempts against it; making, spending, failing and superseding a
    # code are all rows, so nothing is updated.
    "otp_challenge": "recorded_at",
    "otp_claim": "recorded_at",
    "otp_attempt": "recorded_at",
    "standing_revision": "recorded_at",
    "standing_decision_revision": "recorded_at",
    "standing_commitment_revision": "recorded_at",
    "standing_thread_revision": "recorded_at",
    "culture_revision": "recorded_at",
    # 0100_lessons: a lesson is an identity, and every change to it a revision.
    "lesson": "recorded_at",
    "lesson_revision": "recorded_at",
    # 0117_persona: a Profile line; a change is a new row that supersedes it.
    "profile_line": "recorded_at",
    # 0121_persona_dispute: a dispute of a line; what it DID to the line is a
    # new profile_line row, so a dispute row itself never changes.
    "profile_dispute": "recorded_at",
    # 0101_self_tension: a refused lesson and the law it pulled against.
    "self_tension": "recorded_at",
    # 0103_memos: a memo is an identity, and every change to it (a revision, a
    # withdrawal) a revision.
    "memo": "recorded_at",
    "memo_revision": "recorded_at",
    # 0108_social_perception: each attempt to perceive an item's media.
    "social_perception": "recorded_at",
    # 0109_blob_tombstone: a story frame's bytes deleted at their bound.
    "blob_tombstone": "recorded_at",
    "decision_log": "recorded_at",
    "note_merge_decision": "recorded_at",
    # 0081_computer_events: the computer audit,
    # two rows (started, finished) per computer tool call, never changed.
    "computer_events": "created_at",
    # 0083_computer_exports: every file that left
    # the computer, one row per export, never changed; a revision is a row.
    "computer_exports": "created_at",
    "revision_blob": "recorded_at",
    "doctrine_revision": "recorded_at",
    "config_revision": "recorded_at",
    "deploy_revision": "recorded_at",
    # A room's membership as seen, one row per change; the
    # roster at T is the room's newest row observed at or before T.
    "room_roster": "recorded_at",
    # The newest wake identifies the unit's watermark.
    "stimulus": "recorded_at",
    "graph_replay_receipt": "recorded_at",
    "graph_stimulus": "recorded_at",
    "cognition_wake": "recorded_at",
    # 0074_event_revision: the chain `events` is a compare-and-swap cache
    # over, and RSVPs, append-only — a repeat RSVP is an INSERT, never an
    # upsert; the current response is the newest row per (event_id, person_id).
    "event_revision": "recorded_at",
    "event_rsvps": "recorded_at",
    # 0077_assess_report: the Assess adaptor's one store. One row
    # per run, never rewritten — the next run is the next row
    # (`nora.domain.assess.AssessReport`).
    "assess_report": "recorded_at",
    # The Cognition session and its closes (0078): written once, never revised —
    # a session is a replay input, a close is its own row.
    "cognition_session": "recorded_at",
    "cognition_session_close": "recorded_at",
    # The pace verbs (`wake_at`/`wake_move`/`wake_cancel`): each transition is
    # its own row, never revised.
    "cognition_self_wake": "recorded_at",
    # The wake lifecycle: how a tracked wake ended (only `closed`
    # advances the watermark), what it returned to the next agenda, and the
    # `self` stimuli taken back.
    "cognition_wake_outcome": "recorded_at",
    "cognition_carry": "recorded_at",
    "stimulus_retraction": "recorded_at",
    # The stimuli a wake claimed — the pending read's consumption fact
    # (0151). One row per claimed stimulus, never revised.
    "stimulus_claim": "recorded_at",
}

#: Changes in place and not yet migrated. Not restorable as of T; `nora
#: snapshot` leaves them empty and names them. Currently empty; kept as a
#: named group so a table can be deferred again.
DEFERRED: dict[str, str] = {}

#: Not copied into a restore, each with why.
NOT_RESTORED: dict[str, str] = {
    "drafts": "words waiting for their asker's approval in the portal; no turn reads them",
    "file_uploads": "files no message has taken yet, let go within a day; no turn reads them",
    "music_lists": "a group's live music, played from the portal; no turn reads it",
    "music_songs": "the songs a group's music found and played; no turn reads them",
    "music_sounds": "fetched again when a list wants the song; let go once it was played",
    "small_copy": "made again from the original while a held post still shows it",
    "music_work": "fetching for a group's music, claimed and redone from the list",
    "activity_head": "live state and debounce only, rebuilt by the next poll",
    "activity_admission": "intake deduplication only, no collector runs during replay",
    "resource_channel_listing": "how fresh the running Nora's listing is; an old one says nothing",
    "row_history": "the chain itself; the snapshot copies it up to T on its own terms",
    "tag_trace": "a per-turn trace record; no turn reads it",
    "turn_verdict": "the verdict's table, its code deleted 2026-09-24",
    "reasoning_strip_log": "an operator log; no turn reads it",
    "artifacts": "generated-file metadata served by URL; not something she reasons over",
    "language_observation": "deprecated tier (2026-09-07); table kept, code gone",
    "room_lexeme": "deprecated tier (2026-09-07); table kept, code gone",
    "exchange_observation": "deprecated tier (2026-09-07); table kept, code gone",
    "room_exchange": "deprecated tier (2026-09-07); table kept, code gone",
    "room_portrait": "deprecated tier (2026-09-07); table kept, code gone",
    "fact_entity": "deprecated tier (2026-09-07); table kept, code gone",
    "fact_candidate": "deprecated tier (2026-09-07); table kept, code gone",
    "fact": "deprecated tier (2026-09-07); table kept, code gone",
    "fact_premise": "deprecated tier (2026-09-07); table kept, code gone",
    "fact_asserter": "deprecated tier (2026-09-07); table kept, code gone",
    "rendered_claim": "deprecated tier (2026-09-07); table kept, code gone",
    "note_entity": "deprecated chain (2026-09-08); nothing writes it",
    "presence_corridor_speed": (
        "retired writer (docs/design/cognition/loop.md): nothing writes it; table kept"
    ),
    # 0151: a cache of «live and not permanently consumed», deleted on
    # closed claims and retractions; `snapshot_at.seed` rebuilds it from the
    # restored rows exactly as `view` would lazily seed it.
    "stimulus_pending": "derived; snapshot_at.seed rebuilds it",
    "source_health_stretch": "derived; snapshot_at folds it from the restored readings",
    # 0105_memory_index: a projection of the stores above, so a restore leaves
    # it empty and `memory_index_state` reads `never` until a rebuild.
    "graph_search": "derived; rebuild_graph_search from the restored graph",
    "graph_restore_revocation": "current revocations, refreshed independently of the held cut",
    "graph_media_revocation": "live digest revocations; restored authority is the current overlay",
    "graph_claim_revocation": "claim revision revocations, rebuilt from the held source rows",
    "graph_aggregate_revocation": "held Rollup availability, derived from current revocations",
    "graph_replay_receipt_input": "derived from the copied replay receipts",
    "graph_replay_ready_input": "rebuild after restore and registration",
    "graph_replay_unknown_input": "rebuild after restore and registration",
    "graph_replay_ready_state": "readiness of the disposable replay projection",
    "memory_node": "derived; nora memory rebuild",
    "memory_edge": "derived; nora memory rebuild",
    "memory_projection_queue": "derived; nora memory rebuild",
    "memory_index_state": "derived; nora memory rebuild",
    # Exclude live bridge handoff state because replay would fabricate claims without a live
    # owner.
    "bridge_event": "live queue journal; restored with the deployment, not as of T",
    "bridge_event_alias": "dedupe legs of the live queue journal",
    "bridge_work": "live queue obligations; leasing rows no restore replays",
    "bridge_action": "live action ledger; reservations belong to the running deployment",
    "compute_job_lease": "live process leases on open compute jobs; no restore holds one",
    "setting_request": "asked in the web app and carried out at once; no turn reads it",
    "account_relink": "asked in the web app and carried out at once; no turn reads it",
    # A version kept here would outlive the credential somebody replaced or removed.
    "connection": "what the running Nora is connected to; a sandbox connects nothing",
    "host_connection": "what the running host keeps; a sandbox connects nothing",
    "credential": "sealed credentials keep no history and are copied nowhere",
    "credential_event": "who did what to a live credential; no turn reads it",
    "feature_change": "switches of the web app's own pages; no turn reads one",
    "room_name": "what the web app calls a room, read again from its platform; no turn reads it",
    "audit_log": "what happened, kept as it was written and deleted by age; no turn reads it",
    "audit_log_target": "a part of its entry in the audit log",
    "audit_log_count": "a part of its entry in the audit log",
    "audit_log_usage": "a part of its entry in the audit log",
    "service_instance": "when each process ran; a sandbox runs as another",
    "model_call": "what calls of models took, for the panel and deleted by age; no turn reads it",
    "model_price": "what models cost, for the panel; no turn reads it",
    "room_hold": "live holds on rooms' speaking slots; no restore speaks",
    "work_hold": "live holds on units' reflection and operations' identities; no restore runs",
    # Restore computer audit records only because the sandbox owns neither the live VMs nor
    # their tab leases.
    "computer_tasks": (
        "live scope-FIFO ledger; obligations of the running deployment, not replayed as of T"
    ),
    "browser_tasks": "live CDP target bindings; no restore holds tabs on absent VMs",
    # docs/design/media/recognition.md: references keep no history, and a restore applies again
    # every removal and every choice to be off made since. So none of these has a history
    # trigger or is copied as of T: a restore keeps the live rows, a deleted face stays deleted.
    "person_consent": "live consent; a restore keeps the current choice, never one as of T",
    "person_look": "the live choice of how to be drawn; a restore keeps the current one",
    "face_reference": "references keep no history; a deleted face is never copied anywhere",
    "face_refusal": "live refusals; a restore keeps the current ones, never those as of T",
    "notified_device": "live browsers of live sessions; one from T could ring a removed device",
    "portal_open": "which portals are looked at now; a row lapses within seconds",
    "face_operation": "written with the two above, so a restore keeps what it keeps of them",
    "face_weighed": "which posts were compared; one that a restore brings back is compared again",

}


def _history_as_of(table: str, at: datetime) -> sa.Select[Any]:
    """The versions of `table` open at `at`, oldest first."""
    return (
        sa.select(ROW_HISTORY.c.image)
        .where(
            ROW_HISTORY.c.table_name == table,
            ROW_HISTORY.c.recorded_at <= at,
            sa.or_(
                ROW_HISTORY.c.superseded_at.is_(None),
                ROW_HISTORY.c.superseded_at > at,
            ),
            # A `delete` version is the row being hidden: open at T means
            # hidden at T, so it is not in the head.
            ROW_HISTORY.c.op != "delete",
        )
        .order_by(ROW_HISTORY.c.recorded_at.asc(), ROW_HISTORY.c.id.asc())
    )


async def as_of(
    conn: AsyncConnection, table: str, at: datetime, *, batch: int = 1000,
) -> AsyncIterator[list[dict[str, Any]]]:
    """Stream snapshots in batches to bound memory. Include versions recorded exactly at the
    requested instant.
    """
    if table not in HISTORY_TABLES:
        raise ValueError(f"{table!r} keeps no row_history; see nora.infra.sql.history")
    result = await conn.stream(_history_as_of(table, at))
    async for part in result.partitions(batch):
        yield [row.image for row in part]


async def message_ids_as_of(
    conn: AsyncConnection, platform: str, room: str, at: datetime,
) -> set[int]:
    """Verify physical restore parity for one room using native IDs alone."""
    image = ROW_HISTORY.c.image
    stmt = _history_as_of("messages", at).with_only_columns(image["id"].as_integer()).where(
        image["platform"].as_string() == platform,
        image["conversation_id"].as_string() == room,
    )
    return set(await conn.scalars(stmt))


async def append_only_as_of(
    conn: AsyncConnection, table: str, at: datetime, *, batch: int = 1000,
) -> AsyncIterator[list[dict[str, Any]]]:
    """Every row of an append-only `table` recorded at or before `at`."""
    column = APPEND_ONLY.get(table)
    if column is None:
        raise ValueError(f"{table!r} is not append-only; see nora.infra.sql.history")
    stmt = sa.text(
        f'SELECT to_jsonb(t) AS image FROM "{table}" t '  # noqa: S608 — table and column names are module constants, never input
        f'WHERE t."{column}" <= :at ORDER BY t."{column}"'
    ).columns(image=pg.JSONB).bindparams(at=at)
    result = await conn.stream(stmt)
    async for part in result.partitions(batch):
        yield [row.image for row in part]


async def copy_versions(
    conn: AsyncConnection,
    table: str,
    copies: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]],
) -> None:
    """Give each copy (source key, copy key, overlay) its source's versions, links as they were,
    so a past clock holds it when it held the source. The copy's own insert closes the chain."""
    if not copies:
        return
    await conn.execute(sa.text("""
        WITH pairs AS (
            SELECT * FROM jsonb_to_recordset(CAST(:pairs AS jsonb))
                AS p(source_key jsonb, copy_key jsonb, overlay jsonb)
        ), ordered AS (
            SELECT h.id AS source_id, h.superseded_by AS source_next, p.copy_key, h.op,
                   h.image || p.overlay AS image, h.recorded_at, h.superseded_at
              FROM row_history h JOIN pairs p ON h.row_key = p.source_key
             WHERE h.table_name = :table
             ORDER BY h.recorded_at, h.id
        ), versions AS MATERIALIZED (
            SELECT ordered.*, nextval('row_history_id_seq') AS id FROM ordered
        )
        INSERT INTO row_history
            (id, table_name, row_key, op, image, recorded_at, superseded_at, superseded_by)
        SELECT v.id, :table, v.copy_key, v.op, v.image, v.recorded_at,
               CASE WHEN n.id IS NOT NULL THEN v.superseded_at END, n.id
          FROM versions v
          LEFT JOIN versions n ON n.source_id = v.source_next AND n.copy_key = v.copy_key
    """), {"table": table, "pairs": json.dumps([
        {"source_key": source, "copy_key": copy, "overlay": overlay}
        for source, copy, overlay in copies
    ], default=str)})


async def relink_versions(
    conn: AsyncConnection, table: str, column: str, moves: list[dict[str, Any]],
) -> None:
    """Point `column` from source to copy in every version in each move's (unit, source, copy)
    unit, whatever the row's live link names now."""
    if not moves:
        return
    await conn.execute(sa.text("""
        UPDATE row_history h
           SET image = jsonb_set(h.image, ARRAY[CAST(:column AS text)], to_jsonb(m.copy))
          FROM jsonb_to_recordset(CAST(:moves AS jsonb)) AS m(unit text, source integer,
                                                             copy integer)
         WHERE h.table_name = :table AND h.image ->> 'unit' = m.unit
           AND h.image ->> CAST(:column AS text) = CAST(m.source AS text)
    """), {"table": table, "column": column, "moves": json.dumps(moves)})
