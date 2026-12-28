"""Check all owners before deleting bytes because distinct messages, stories and message rows can
share one content hash.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.lineage import PORTAL
from nora.domain.media import SOCIAL_MEDIA_SOURCE
from nora.infra.sql.schema import (
    BLOB_TOMBSTONE,
    COMPUTE_JOBS,
    COMPUTER_EVENTS,
    COMPUTER_EXPORTS,
    DOCUMENT_REVISION,
    FETCHED_PAGES,
    MEDIA_OBJECTS,
    MESSAGES,
    SOCIAL_ITEM,
    STICKER_INDEX,
)
from nora.infra.sql.schema_file_uploads import FILE_UPLOADS, KEPT
from nora.infra.sql.schema_gallery import SMALL_COPY
from nora.infra.sql.schema_group_music import MUSIC_SOUNDS

__all__ = ["BLOB_KEY_COLUMNS", "NAMES_A_KEY_WHERE", "NOT_BLOB_KEYS", "held_elsewhere"]

_STILL_KEPT = f"(t.begun_at)::timestamptz > clock_timestamp() - {KEPT.text}"

#: Every `(table, column)` that names a blob key, as `held_elsewhere` reads it.
#: A JSON column is matched as text, so a key under any field name counts.
BLOB_KEY_COLUMNS: frozenset[tuple[str, str]] = frozenset({
    ("messages", "media_json"),
    ("sticker_index", "sha256"),
    ("computer_events", "request"),
    ("computer_events", "result"),
    ("computer_events", "output_ref"),
    ("computer_exports", "sha256"),
    ("computer_exports", "blob_key"),
    ("document_revision", "media"),
    ("media_objects", "sha256"),
    ("social_item", "media_ref"),
    # A job still to run may name the media it acts on.
    ("compute_jobs", "payload"),
    # A live fetched page's crate: deleting the blob would dangle the row.
    ("fetched_pages", "blob_key"),
    # A song on a group's list, or one another unit still plays.
    ("music_sounds", "blob_key"),
    ("music_sounds", "sha256"),
    # A file somebody uploaded and may still send, and Nora's copy of it.
    ("file_uploads", "sha256"),
    ("file_uploads", "read_sha256"),
    # The files of a person's portal line as they sent them.
    ("messages", "raw_json"),
    # Bytes of its own, which go with the original they were made from.
    ("small_copy", "small_sha256"),
})

#: Which rows of such a column name a key, as a condition over the row `t`; every other column's do
#: in each of them.
NAMES_A_KEY_WHERE: Mapping[tuple[str, str], str] = {
    ("messages", "raw_json"): f"t.platform = '{PORTAL}'",
    ("file_uploads", "sha256"): _STILL_KEPT,
    ("file_uploads", "read_sha256"): _STILL_KEPT,
    ("small_copy", "small_sha256"): "t.state = 'kept'",
    ("media_objects", "sha256"): f"t.source <> '{SOCIAL_MEDIA_SOURCE}'",
    ("social_item", "media_ref"): (
        "t.source_kind <> 'story_frame' OR NOT EXISTS (SELECT 1 FROM blob_tombstone b "
        "WHERE strpos(t.media_ref::text, b.sha256) > 0 "
        "AND b.deleted_at > (t.recorded_at)::timestamptz)"),
}

_COVERAGE = "sources, times and a conclusion; no media"
_LINEAGE = "source lineage and disclosure predicates, never blob custody"
_TRACE = "a log of what a turn or session was shown; nothing reads bytes through it"

#: Columns that look like a key, or are JSON that could hold one under
#: another name, and name no blob that must stay, and why.
NOT_BLOB_KEYS: Mapping[tuple[str, str], str] = {
    ("reminders", "payload"): (
        "the old memory's reminders fire no more; what an intention rests on holds its own files"
    ),
    ("music_lists", "state"): "songs and places on a list by id; music_sounds names the bytes",
    ("face_reference", "picture_sha256"): "learned numbers outlive the picture they came from",
    ("face_reference", "quality"): "how clear the face was, in numbers",
    ("face_refusal", "picture_sha256"): "keeps a picture out of learning without holding it",
    ("small_copy", "original_sha256"): "says what it was made from; the item keeps the original",
    ("model_call", "woken_by"): "how many things of which kind a pass took up",
    ("graph_media_revocation", "sha256"): "denial digest records revocation without holding bytes",
    ("graph_replay_receipt", "inputs"): "graph identifiers and content digests",
    ("graph_replay_ready_state", "unavailable_inputs"): "counts of unprovable inputs by source",
    ("graph_stimulus_claim", "graph_id"): "stimulus graph reference",
    ("nora_pass_output", "authority_intention"): "graph reference authorizing the output",
    ("nora_act_outcome", "result"): "copies of executor evidence; the source retains bytes",
    ("nora_pass_output", "content"): "authored text values, without media custody",
    ("managed_link_request", "snapshot"): "typed account/consent state and nonce digests, no media",
    ("managed_link_decision", "evidence"): "account proof and nonce hash; no media",
    ("managed_operation", "snapshot"): "identity/scope/policy effects, never blob addresses",
    ("managed_operation", "steps"): "named journal step states, not payloads or blob addresses",
    ("setting_request", "value"): "the value asked for one setting",
    ("setting_request", "seen"): "the value of that setting its asker saw",
    ("setting_request", "refusal"): "why a change of a setting was refused",
    ("deploy_revision", "settings"): "names and values of the settings a start ran with",
    ("otp_challenge", "account_proof"): "retained account-authentication claims, not media custody",
    ("messages", "platform_message_ids_json"): (
        "confirmed native message identifiers; media_json owns attachment custody"
    ),
    ("bridge_action", "platform_refs"): (
        "confirmed native action result identifiers, never attachment addresses"
    ),
    ("notebook_entry_revision", "content"): (
        "entry prose and evidence keys; source rows own blob custody"
    ),
    ("event_revision", "citations"): (
        "per-field evidence keys an event rests on; source rows own blob custody"
    ),
    ("comprehend_result", "payload"): _TRACE,
    ("comprehend_web_page", "tool_call"): "web_fetch URL arguments and call id; no blob custody",
    ("legacy_entity", "attributes"): "semantic attributes; evidence source stores own blob custody",
    ("claim", "content"): (
        "claim slots and citation refs; evidence source rows own blob custody"
    ),
    ("claim", "lineage"): _LINEAGE,
    ("claim", "places"): "where a plan takes place: names, a town and a point on the map",
    ("claim", "repeats"): "how often a fact comes back, and one time it does",
    ("claim", "owed_by"): "who has to do it: a person's id, or nora",
    ("claim", "owed_to"): "for whom it has to be done: a person's id, or nora",
    ("edge", "lineage"): _LINEAGE,
    ("entity", "lineage"): _LINEAGE,
    ("watch_result", "lineage"): _LINEAGE,
    ("activity_event", "lineage"): _LINEAGE,
    ("activity_session", "lineage"): _LINEAGE,
    ("rollup_coplay", "lineage"): _LINEAGE,
    ("activity_session", "coverage"): _COVERAGE,
    ("rollup_coplay", "coverage"): _COVERAGE,
    ("activity_head", "activities"): "live titles and types only",
    ("activity_head", "sessions"): "debounce boundaries and titles only",
    ("presence_event", "lineage"): _LINEAGE,
    ("presence_event", "coverage"): _COVERAGE,
    ("graph_stimulus", "coverage"): _COVERAGE,
    ("intention_verdict", "coverage"): _COVERAGE,
    ("source_health", "registrations"): "retired graph ids by unit; no media",
    ("claim_support", "lineage"): _LINEAGE,
    ("lesson_tally", "lineage"): _LINEAGE,
    ("intention_verdict", "lineage"): _LINEAGE,
    ("dispute", "lineage"): _LINEAGE,
    ("intention_stop", "lineage"): _LINEAGE,
    ("forget_request", "lineage"): _LINEAGE,
    ("media_item", "lineage"): _LINEAGE,
    ("media_item", "sha256"): (
        "derived from its message's media_json, which is read; deleted with that message, "
        "it never holds bytes the message's own reference has let go"
    ),
    ("forget_request", "blocked"): "graph ids and names of referencing tables",
    ("room_roster", "members"): "platform member ids of one room, never blob custody",
    ("room_roster", "member_names"): "the names a room's members are listed under, never blobs",
    ("intention", "done_when"): "condition form and operands, never blob custody",
    ("intention", "event"): "when and where it takes place, never blob custody",
    ("intention", "drop_when"): "condition form and operands, never blob custody",
    ("intention", "holds_while"): "condition form and operands, never blob custody",
    ("intention", "lineage"): _LINEAGE,
    ("intention", "trigger"): "one delivery condition form, never blob custody",
    ("extraction", "snapshot"): "frozen source text; message rows own blob custody",
    ("extraction_claim", "content"): "statement slots and source ids, never blob custody",
    ("extraction_attempt", "dropped_claims"): "reason/count JSON only, never claim text",
    ("profile_line", "content"): "prose Character slots, never blob custody",
    ("profile_line", "strength"): "code-computed occasion roots and timestamps, never blob custody",
    ("profile_line", "fact_value"): (
        "typed identity labels, dates, lists and person references; never blob custody"
    ),
    ("revision_blob", "sha256"): "the hash of a text body stored in the row itself",
    ("document_revision", "sha256"): "the hash of the revision's own text",
    ("document_revision", "spec"): "a document's layout; its pictures are `media`",
    ("video_readings", "sha256"): "a reading cached by the bytes it read; it needs no bytes",
    ("graph_search", "text"): "lexical text only; the source tables own blob custody",
    ("graph_search", "lineage"): _LINEAGE,
    ("graph_deed", "lineage"): _LINEAGE,
    ("graph_deed", "text"): "deed summary text only, no media custody",
    ("graph_deed", "started_by"): "graph reference to the pass trigger",
    ("graph_deed", "intention_id"): "graph reference to the served intention",
    ("graph_deed", "handoff_note_id"): "graph reference to the pass handoff note",
    ("graph_exchange", "lineage"): _LINEAGE,
    ("memory_node", "sha256"): "the index, derived from the rows above and rebuilt from them",
    ("memory_node", "lineage"): _LINEAGE,
    ("blob_tombstone", "sha256"): "bytes already deleted",
    ("media_objects", "provenance"): (
        "a row's birth record; reference images a generation named are not "
        "needed to show what it made"
    ),
    ("fetched_pages", "provenance"): (
        "the fetch's saved_copy/truncated flags and image LINKS; the page's "
        "own bytes are `blob_key`, which is a held key"
    ),
    ("row_history", "image"): (
        "past versions of rows: a restore to before a deletion is incomplete "
        "for those bytes by design, and the tombstone says so"
    ),
    ("row_history", "row_key"): "a history row's key, never a blob",
    ("stimulus", "ref"): "a stimulus's source row (`social_read:<read id>`), never a blob",
    ("platform_observation", "payload"): (
        "typed variant bodies — emoji/vote refs, room fields, member and pin "
        "refs, and artifact source metadata (a contact's name/org, a link "
        "preview's url/title): `custody` is the declared/held/unavailable "
        "LABEL and `perception_ref` a reading id, never a blob address — "
        "byte custody is `messages.media_json`/`media_objects`"
    ),
    ("platform_observation", "coverage"): (
        "the observation's own complete/covered/gaps/reason claim, "
        "never blob custody"
    ),
    ("platform_object_state", "source_state"): (
        "the fold's head over the same payloads — votes, fields, member "
        "and pin sets, artifact refs and their source metadata; the same "
        "custody labels, never a blob address"
    ),
    ("platform_object_state", "coverage"): (
        "the head's folded coverage claim, never blob custody"
    ),
    ("bridge_event", "payload"): (
        "the retained inbound journal: media refs name bridge custody keys "
        "(truncated content handles) and may carry a content `sha256` for "
        "provenance — but the event's bytes are held by attachment custody "
        "for the volume's life, and any media_objects row under the same sha "
        "is re-derived content-addressed at ingest, so no blob obligation "
        "rides here"
    ),
    ("bridge_event", "admission"): "the engage verdict (engage/reason/ambient)",
    ("bridge_work", "payload"): (
        "queued obligation arguments; the ingest kind carries the same "
        "envelope snapshot — custody keys and a provenance content hash, "
        "never blob custody"
    ),
    ("bridge_work", "result"): "outcome verdicts, tag/message ids and attempt records",
    ("bridge_action", "request"): (
        "the outbound op body; `attachments[].key` are keys of files the bridge "
        "itself holds and serves, never a blob_store address"
    ),
    ("bridge_action", "error"): "failure kind and message",
    ("tool_call_log", "tool_input"): _TRACE,
    ("tool_call_log", "tool_result"): _TRACE,
    ("tag_trace", "messages"): _TRACE,
    ("tag_trace", "transcript"): _TRACE,
    ("tag_trace", "bound_rooms"): "room origins, never blob custody",
    ("tag_trace", "requirements"): "lineage and location subjects, never blob custody",
    ("tag_trace", "sent_message_ids"): "Record row ids, never blob custody",
    ("cognition_session", "situation"): _TRACE,
    ("cognition_session", "agenda"): _TRACE,
    ("cognition_session", "skill_versions"): "the versions of the skills a session loaded",
    ("cognition_self_wake", "subject_rows"): _TRACE,
    ("cognition_wake", "detail"): "why a wake fired or was braked",
    ("compute_jobs", "result_document_ids"): "documents a job wrote, by id",
    ("compute_jobs", "checkpoint"): "the compute backend's own resume state",
    # Task and tab rows point to VM state. Audit outputs and exports own retained bytes.
    ("computer_tasks", "payload"): "typed work ops and refs; never byte custody",
    ("computer_tasks", "origin"): (
        "delivery provenance (room, person, turn, session, operation ids); "
        "never blob custody"
    ),
    ("computer_tasks", "result"): (
        "typed result prose and provenance (path, url, a file's digest); "
        "byte custody is computer_events.output_ref and computer_exports"
    ),
    ("browser_tasks", "detail"): "live tab observation metadata; never blob custody",
    ("computer_sessions", "stopped_at_detail"): "why a computer session stopped",
    ("unit_erasure", "stretches"): "which unit had a room when",
    ("unit_erasure", "spelled"): "what a room is called in each table",
    ("unit_erasure", "echoes"): "counts of rows by table",
    ("doctrine_revision", "files"): "doctrine file paths to their `revision_blob` hashes",
    ("assess_report", "results"): "an assessment's scores",
    ("event_revision", "field_meta"): "who set each typed field of an event",
    ("events", "field_meta"): "who set each typed field of an event",
    ("presence_corridors", "sequence"): "places in order",
    ("presence_trips", "sequence"): "places in order",
    ("rollup_build", "detail"): "a build's counts",
    ("rollup_daybook", "stays"): "a day's stays",
    ("rollup_daybook", "rooms"): "a day's rooms",
    ("rollup_fold_state", "open_stay"): "a stay still open",
    ("room_exchange", "examples"): "quoted exchanges, text only",
    ("room_lexeme", "examples"): "quoted usages, text only",
    ("note", "object_refs"): "typed source scope and opaque object handles, never byte custody",
    ("standing", "working_set"): "a position's working notes, text only",
    ("standing_revision", "working_set"): "a position's working notes, text only",
    ("standing_thread", "spans"): "room, message ids and timestamps, never blob custody",
    ("standing_thread_revision", "spans"): "room, message ids and timestamps, never blob custody",
    **{
        (table, "lineage"): _LINEAGE
        for table in (
            "culture_revision", "event_revision", "events", "note", "note_revision",
            "notebook_entry_revision", "fetched_pages", "message_delete", "message_edit",
            "message_reaction", "messages", "platform_object_state", "platform_observation",
            "presence_places", "social_item", "social_item_count",
            "social_item_state", "social_poll",
            "computer_events", "nora_act", "nora_act_outcome", "nora_pass_output", "tool_call_log",
            "presence_corridors", "presence_derived_places", "presence_occupancy",
            "presence_place_rhythm", "presence_stays", "presence_trips",
            "rollup_colocation", "rollup_daybook", "rollup_outing", "rollup_response",
            "rollup_tie", "standing", "standing_revision",
            "standing_decision", "standing_decision_revision",
            "standing_commitment", "standing_commitment_revision",
            "standing_thread", "standing_thread_revision",
        )
    },
    **{
        (table, "build_lineage"): _LINEAGE
        for table in (
            "presence_corridors", "presence_derived_places", "presence_occupancy",
            "presence_place_rhythm", "presence_stays", "presence_trips",
            "rollup_colocation", "rollup_daybook", "rollup_outing", "rollup_response",
            "rollup_tie",
        )
    },
}


async def held_elsewhere(
    conn: AsyncConnection, shas: Iterable[str], *,
    letting_go: Iterable[tuple[str, str]] = (),
) -> set[str]:
    """The keys among `shas` that some row still names, other than the social
    items `letting_go` (`(network, item_id)` pairs) whose bytes the caller is
    deleting. A key absent from the answer is named by nothing else."""
    wanted = sorted(set(shas))
    if not wanted:
        return set()
    keys = (
        sa.func.unnest(sa.literal(wanted, type_=pg.ARRAY(sa.Text)))
        .table_valued("k").render_derived()
    )
    k = keys.c.k
    ev, ex, i = COMPUTER_EVENTS, COMPUTER_EXPORTS, SOCIAL_ITEM

    def text(column: sa.ColumnElement[object]) -> sa.ColumnElement[str]:
        return sa.cast(column, sa.Text)

    # ponytail: JSON is matched as text, a scan per key; deletion asks for a few keys a day. An
    # index of keys if that grows. A tombstoned story cannot claim bytes stored again since.
    deleted_since = sa.exists().where(
        BLOB_TOMBSTONE.c.sha256 == k, BLOB_TOMBSTONE.c.deleted_at > i.c.recorded_at,
    )
    others = sa.exists().where(
        i.c.media_ref.contains(k), ~sa.and_(i.c.source_kind == "story_frame", deleted_since),
    )
    gone = list(letting_go)
    if gone:
        others = others.where(sa.tuple_(i.c.network, i.c.item_id).not_in(gone))
    held = sa.or_(
        # Of a portal line's own record, its files: JSON escapes the quotation marks in its words.
        sa.exists().where(sa.or_(MESSAGES.c.media_json.contains(k), sa.and_(
            MESSAGES.c.platform == PORTAL,
            MESSAGES.c.raw_json.contains('"sha256": "' + k + '"')))),
        sa.exists().where(STICKER_INDEX.c.sha256 == k),
        sa.exists().where(sa.or_(
            text(ev.c.request).contains(k), text(ev.c.result).contains(k),
            text(ev.c.output_ref).contains(k),
        )),
        sa.exists().where(text(COMPUTE_JOBS.c.payload).contains(k)),
        sa.exists().where(sa.or_(ex.c.sha256 == k, ex.c.blob_key == k)),
        sa.exists().where(FETCHED_PAGES.c.blob_key == k),
        sa.exists().where(sa.or_(MUSIC_SOUNDS.c.blob_key == k, MUSIC_SOUNDS.c.sha256 == k)),
        sa.exists().where(sa.or_(FILE_UPLOADS.c.sha256 == k, FILE_UPLOADS.c.read_sha256 == k),
                          FILE_UPLOADS.c.begun_at > sa.func.clock_timestamp() - KEPT),
        sa.exists().where(SMALL_COPY.c.small_sha256 == k, SMALL_COPY.c.state == "kept"),
        sa.exists().where(k == sa.any_(DOCUMENT_REVISION.c.media)),
        sa.exists().where(
            MEDIA_OBJECTS.c.sha256 == k, MEDIA_OBJECTS.c.source != SOCIAL_MEDIA_SOURCE,
        ),
        others,
    )
    rows = await conn.execute(sa.select(k).select_from(keys).where(held))
    return set(rows.scalars())
