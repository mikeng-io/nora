"""Generated rows for `test_snapshot_holds_what_was_held`: `ROWS` is a valid
row per in-place table for key `i`, `REVISE` the column each revision moves,
`APPEND` one append-only row per table citing the stable key-0 parents."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from tests.integration import managed_snapshot_rows as managed_rows

T0 = datetime(2026, 9, 1, tzinfo=UTC)
MS0 = int(T0.timestamp() * 1000)


def _uuid(table: str, i: int) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{table}:{i}"))


def _hex(table: str, i: int) -> str:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"{table}:{i}").hex


#: What every presence Rollup row carries (0071).
_ROLLUP: dict[str, Any] = {"build_id": 1, "build_lineage": [["presence", "s", None]]}


def _UNIT_ROLLUP(i: int) -> dict[str, Any]:
    return {
        "build_id": 1, "unit": "u", "build_lineage": [["presence", "a", None]],
        "valid_from_ms": MS0 + i, "valid_to_ms": MS0 + 1000 + i, "as_of_ms": MS0 + i,
    }


#: A valid row per in-place table, for key `i`.
ROWS: dict[str, Callable[[int], dict[str, Any]]] = {
    "graph_exchange": lambda i: {
        "unit": "u", "graph_id": f"generated-exchange-{i}", "basis": "computed",
        "platform": "signal", "conversation_id": "room", "first_ts": MS0 + i,
        "first_id": i, "last_ts": MS0 + i, "last_id": i,
        "text": f"Fixture: exchange {i}", "members": [f"generated-message-{i}"],
        "asserted_at": T0, "occurred_at": T0, "valid_from": T0, "valid_to": T0,
        "lineage": {}, "exposure": "internal", "state": "live",
    },
    "graph_deed": lambda i: {
        "unit": "u", "graph_id": f"generated-deed-{i}", "pass_id": f"generated-deed-pass-{i}",
        "pass": f"generated-deed-pass-{i}", "occasion": "called", "origin_room": "signal:room",
        "text": f"Fixture: deed {i}", "outcome": "answered", "asserted_at": T0, "occurred_at": T0,
    },
    **managed_rows.ROWS,
    "graph_stimulus_claim": lambda n: {
        "unit": "u", "kind": "intention_due", "graph_id": f"generated-due-{n}",
        "occurrence": "", "claimant": "proactive", "pass_id": f"proactive-pass-{n}",
        "state": "parked", "claimed": T0, "settled": T0, "attempts": 3,
    },
    "pending_pass_stimulus": lambda n: {
        "unit": "u", "pass_id": f"generated-pass-{n}", "proactive": False, "eligible_at": T0,
    },
    "watch_result": lambda n: {
        "id": 93000 + n, "unit": "u", "graph_id": f"generated-watch-item-{n}",
        "watch_edge": f"generated-watch-edge-{n}", "content_hash": f"generated-watch-hash-{n}",
        "occurred_at": T0 + timedelta(seconds=n), "valid_from": T0 + timedelta(seconds=n),
    },
    "presence_event": lambda n: {
        "id": 94000 + n, "subject_id": "generated-person", "person_id": "generated-person",
        "circle_id": "generated-circle", "event": "stay_began", "episode_ts": MS0 + n,
        "at_ts": MS0 + n, "source_healthy": True, "proof_from_ts": MS0, "proof_to_ts": MS0 + n,
    },
    "activity_event": lambda n: {
        "id": 95000 + n, "activity": "playing", "title": f"Generated Game {n}",
        "activity_key": f"playing:generated-{n}", "source": "ea", "person_id": "generated-person",
        "event": "session_began", "stimulates": False, "graph_id": f"generated-activity-event-{n}",
        "unit": "u", "occurred_at": T0 + timedelta(seconds=n),
        "valid_from": T0 + timedelta(seconds=n),
    },
    "activity_session": lambda n: {
        "id": 96000 + n, "activity": "playing", "title": f"Generated Game {n}",
        "activity_key": f"playing:generated-{n}", "source": "ea", "person_id": "generated-person",
        "last_confirmed_at": T0 + timedelta(seconds=n),
        "begin_event": f"generated-activity-event-{n}", "coverage": {"state": "covered"},
        "graph_id": f"generated-activity-session-{n}", "unit": "u",
        "occurred_at": T0 + timedelta(seconds=n), "valid_from": T0 + timedelta(seconds=n),
    },
    "rollup_coplay": lambda n: {
        "id": 97000 + n, "activity": "playing", "title": f"Generated Game {n}",
        "activity_key": f"playing:generated-{n}", "unit": "u", "coverage": {"state": "covered"},
        "occurred_at": T0 + timedelta(seconds=n), "valid_from": T0 + timedelta(seconds=n),
    },
    "tool_call_log": lambda n: {
        "id": _uuid("tc", n), "conversation_id": "g1", "conversation_type": "group",
        "tag_id": f"t{n}", "tool_name": "clock_read", "tool_input": {}, "tool_result": {"n": n},
    },
    "intention_verdict": lambda i: {
        "intention_id": f"cg-verdict-parent-{i}", "unit": "u", "graph_id": f"generated-verdict-{i}",
        "ending": "unknown", "ended_at": T0, "form": "achieve", "owed_to": "generated-person",
        "condition_form": "untyped",
    },
    "intention_stop": lambda i: {
        "id": 93000 + i, "unit": "u", "author": "generated-person",
        "graph_id": f"generated-stop-{i}", "intention_id": f"cg-stop-parent-{i}",
    },
    "lesson_tally": lambda i: {
        "claim_id": f"cg-lesson-parent-{i}", "unit": "u", "graph_id": f"generated-lesson-tally-{i}",
        "support": 2, "contradiction": 1,
    },
    "claim_support": lambda i: {
        "claim_id": f"cg-tally-parent-{i}", "unit": "u", "graph_id": f"generated-tally-{i}",
        "support_count": 1, "last_evidenced_at": T0,
    },
    "forget_request": lambda i: {
        "id": 91000 + i, "unit": "u", "author": "generated-person",
        "graph_id": f"generated-forget-{i}", "targets": ["cg-claim-0"], "delete_now": True,
    },
    "dispute": lambda i: {
        "id": 92000 + i, "unit": "u", "author": "generated-person",
        "graph_id": f"generated-dispute-{i}", "claim_id": "cg-claim-0",
    },
    "expired_coverage": lambda i: {
        "id": 90000 + i, "unit": "u", "source": "messages",
        "identity": "generated-person", "from": T0, "to": T0 + timedelta(hours=1),
    },
    # The Cognitive Graph's tables (0155): `registry` rows are spare identities
    # nothing references; the kind tables' registry parents are seeded by
    # `_write` — the same registry+row write the store makes.
    "registry": lambda i: {
        "id": f"cg-spare-{i}", "unit": "u", "kind": "entity", "table_name": "entity",
    },
    "entity": lambda i: {
        "id": f"cg-entity-{i}", "kind": "entity", "basis": "computed", "unit": "u",
        "exposure": "internal", "writer": "generated", "state": "admitted",
        "name": f"Generated entity {i}",
        "source_ref_kind": "page", "source_ref_value": f"https://example.invalid/entity-{i}",
    },
    "claim": lambda i: {
        "id": f"cg-claim-{i}", "kind": "claim", "basis": "inferred",
        "reasoning": "deduced", "confidence": "high", "unit": "u",
        "exposure": "internal", "writer": "generated", "state": "live",
        "part": "fact", "content": {"text": f"Generated claim {i}"},
    },
    "intention": lambda i: {
        "id": f"cg-intention-{i}", "kind": "intention", "basis": "committed",
        "unit": "u", "exposure": "internal", "writer": "generated", "state": "open",
        "owner": "nora", "owed_to": "person:mike", "form": "achieve",
        "done_when_form": "act_event", "done_when": {"act": f"act-{i}"},
        "delivery_mode": "when_it_comes_up",
    },
    "edge": lambda i: {
        "id": f"cg-edge-{i}", "kind": "edge", "basis": "computed", "unit": "u",
        "exposure": "internal", "writer": "generated", "state": "live",
        "type": "about", "src_id": f"cg-anchor-src-{i}", "dst_id": f"cg-anchor-dst-{i}",
    },
    "messages": lambda i: {
        "id": 1000 + i, "platform": "signal", "conversation_id": "g1",
        "conversation_type": "group", "sender_id": f"s{i}", "sender_name": f"n{i}",
        "ts": MS0 + i, "body": f"message {i}", "is_nora": 0,
    },
    "message_edit": lambda i: {
        "id": 3000 + i, "message_id": 1000, "ts": MS0 + i, "body": f"edit {i}",
    },
    # The two cascading children of `messages` (0069).
    "message_reaction": lambda i: {
        "id": 4000 + i, "message_id": 1000, "sender_id": f"s{i}", "emoji": "👍",
        "ts": MS0 + i,
    },
    "message_delete": lambda i: {
        "id": 5000 + i, "message_id": 1000, "sender_id": "", "ts": MS0 + i,
    },
    # A visual attachment's item, keyed by its message and digest.
    "media_item": lambda i: {
        "message_id": 1000, "sha256": f"{i:064x}", "media_type": "image/png",
    },
    "compute_jobs": lambda i: {
        "id": _uuid("job", i), "backend_job_id": f"b{i}", "task": "t", "platform": "signal",
        "conversation_id": "g1", "conversation_type": "group", "requester_person_id": "p",
        "created_at": T0, "state": "pending", "kind": "subagent", "payload": {},
    },
    "instagram_summons": lambda i: {
        "id": _uuid("ig", i), "message_id": f"m{i}", "media_id": "md", "shortcode": "sc",
        "author_igid": "a", "state": "claimed", "mode": "dry_run",
    },
    "analytics_watermark": lambda i: {
        "deriver_name": "d", "subject_id": f"s{i}", "last_fix_id": i,
    },
    "tag_debounce_state": lambda i: {
        "platform": "signal", "conversation_id": f"g{i}", "last_allowed_at": MS0,
    },
    "media_objects": lambda i: {
        "sha256": f"{i:064x}", "source": "inbound", "description": f"shows {i}",
        "created_at_ms": MS0,
    },
    "video_readings": lambda i: {
        "sha256": f"{i:064x}", "provider": "p", "model": "m", "chunk_seconds": 10,
        "chunk_max": 3, "reading_digest": "d", "reading": f"reading {i}",
    },
    "presence_fixes": lambda i: {
        "id": 2000 + i, "circle_id": "c", "person_id": "p", "ts": MS0 + i, "lat": 22.25,
        "lng": 114.125, "wire_state": "ok", "recorded_at": MS0 + i,
    },
    "music_queue": lambda i: {
        "id": _hex("mq", i), "guild_id": "g", "position": i, "source": "youtube",
        "url": f"u{i}", "title": f"t{i}", "added_by_person_id": "p", "added_at": T0,
    },
    "music_session": lambda i: {
        "guild_id": f"g{i}", "voice_channel_id": "v", "notify_channel_id": "n",
        "paused": False, "volume": 1.0, "updated_at": T0,
    },
    "geocode_cache": lambda i: {
        "lat_rounded": 22.0 + i / 8, "lng_rounded": 114.0, "address": f"street {i}",
    },
    "sticker_index": lambda i: {
        "platform": "signal", "fetch_token": f"t{i}", "sha256": f"{i:064x}",
    },
    # Migration 0071: the Rollup's builds, fold states, presence rows and
    # unit rollups, and the collector's saved places.
    "fetched_pages": lambda i: {
        "conversation_id": "g1", "url": f"https://example.invalid/generated/{i}",
        "blob_key": f"generated-page-{i}", "fetched_at": T0, "expires_at": T0 + timedelta(days=1),
    },
    "social_item": lambda i: {
        "id": _uuid("si", i), "network": "instagram", "item_id": f"item{i}",
        "person": "ken", "account": "10000001", "source_kind": "post", "taken_at": T0,
        "seen_at": T0, "origin": "poll",
    },
    "social_item_count": lambda i: {
        "id": _uuid("sc", i), "network": "instagram", "item_id": f"item{i}",
        "likes": i, "comments": 1, "likes_hidden": False,
    },
    "social_item_state": lambda i: {
        "id": _uuid("ss", i), "network": "instagram", "item_id": f"item{i}", "source_state": "gone",
    },
    "social_poll": lambda i: {
        "id": _uuid("sp", i), "network": "instagram", "person": "ken", "stage": "probe",
        "outcome": "unchanged",
    },
    "presence_places": lambda i: {
        "circle_id": "c", "place_id": f"pl{i}", "unit": None, "name": f"place {i}", "lat": 22.30,
        "lng": 114.20, "updated_ms": MS0 + i,
    },
    "presence_stays": lambda i: {
        "id": 6000 + i, "subject_id": "s", "person_id": "s", "circle_id": "c",
        "started_ts": MS0 + i, "ended_ts": MS0 + 600_000 + i, "lat": 22.35, "lng": 114.30,
        "radius_m": 50.0, "fix_count": 3, **_ROLLUP,
    },
    "presence_trips": lambda i: {
        "id": 6100 + i, "subject_id": "s", "person_id": "s", "circle_id": "c",
        "started_ts": MS0 + i, "ended_ts": MS0 + 60_000 + i, "distance_m": 500.0,
        "avg_speed_kmh": 30.0, "fix_count": 3, "sequence": [], **_ROLLUP,
    },
    "presence_derived_places": lambda i: {
        "id": 6200 + i, "subject_id": "s", "circle_id": "c", "lat": 22.40, "lng": 114.40,
        "radius_m": 100.0, "source_kind": "unlabeled", "place_confidence": 0.5,
        "first_seen_ts": MS0, "last_seen_ts": MS0, **_ROLLUP,
    },
    "presence_occupancy": lambda i: {
        "id": 6300 + i, "subject_id": "s", "place_id": 6200, "hour_of_week": i,
        "dwell_ms": 1000, "updated_ts": MS0, **_ROLLUP,
    },
    "presence_place_rhythm": lambda i: {
        "subject_id": "s", "place_id": 6200 + i, "sample_count": 1, "updated_ts": MS0,
        **_ROLLUP,
    },
    "presence_corridors": lambda i: {
        "id": 6400 + i, "subject_id": "s", "sequence": ["Road A"], "sample_count": 3,
        "first_seen_ts": MS0, "last_seen_ts": MS0, **_ROLLUP,
    },
    "rollup_build": lambda i: {
        "id": 1 + i, "code_version": "test", "params_sha256": "", "status": "building",
    },
    "rollup_fold_state": lambda i: {
        "build_id": 1, "subject_id": f"s{i}", "pos_recorded_ms": MS0 + i, "pos_rank": 0,
        "pos_id": i, "logical_now_ms": MS0 + i, "frontier_ts": MS0,
    },
    "rollup_colocation": lambda i: {
        "id": 6500 + i, "persons": ["a", "b"], "lat": 22.45, "lng": 114.50,
        "radius_m": 50.0, "stay_count": 2, **_UNIT_ROLLUP(i),
    },
    "rollup_outing": lambda i: {
        "id": 6600 + i, "persons": ["a", "b"], "lat": 22.50, "lng": 114.60,
        **_UNIT_ROLLUP(i),
    },
    "rollup_daybook": lambda i: {
        "id": 6700 + i, "person_id": "a", "local_date": f"2026-09-0{1 + i}", "stays": [],
        "stay_ms": 0, "home_ms": 0, "colocation_ms": 0, "outings": 0, "rooms": {},
        "messages": i, "reactions": 0, **_UNIT_ROLLUP(i),
    },
    "rollup_tie": lambda i: {
        "id": 6800 + i, "person_a": "a", "person_b": "b", "iso_week": f"2026-W3{i}",
        "replies_ab": i, "replies_ba": 0, "mentions_ab": 0, "mentions_ba": 0,
        "reactions_ab": 0, "reactions_ba": 0, "colocation_ms": 0, **_UNIT_ROLLUP(i),
    },
    "rollup_response": lambda i: {
        "id": 6900 + i, "message_id": 1000 + i, "platform": "signal",
        "conversation_id": "g1", "sent_ts": MS0 + i, "replies": 0, "reactions": 0,
        "edits": 0, "outcome": "open", **_UNIT_ROLLUP(i),
    },
    # Migration 0082: one open session per scope.
    "computer_sessions": lambda i: {
        "id": _uuid("cs", i), "platform": "signal", "conversation_id": f"g{i}",
        "scope": f"{i:02x}" * 16, "objective": f"task {i}", "status": "open",
        "created_at": T0, "updated_at": T0, "last_activity_at": T0,
        "actor": "tag", "created_by_tag": f"t{i}",
    },
    # 0144_platform_observation: the typed history, carrying BOTH message
    # links the way production sets them — `delivered_message_id` the
    # utterance that carried the fact and `target_message_id` the message it
    # affects. `target_message_id` is SET NULL when its message is pruned,
    # and re-linked in place by the resolve pass.
    "platform_observation": lambda i: {
        "id": 7000 + i, "contract": 1, "source_kind": "reaction",
        "event_id": f"ev-{i}", "source_digest": f"digest-{i}",
        "platform": "signal", "account_key": "acct",
        "conversation_id": "g1", "object_ref": f"msg:s{i}:{MS0 + i}",
        "operation": "add",
        "target_key": f"ts:{MS0 + i}:author:s{i}",
        "target_author_id": f"s{i}",
        "target_message_id": 1000 + i, "delivered_message_id": 1000,
        "actor_id": f"s{i}", "actor_status": "known",
        "occurred_ms": MS0 + i, "received_ms": MS0 + i,
        "time_quality": "upstream",
        "payload": {"emoji": "👍", "covered_emojis": [], "covered_actors": [],
                    "counts": {}, "reactors": None},
        "coverage": {"complete": True, "covered": "event",
                     "gaps": [], "reason": ""},
    },
    # The fold's compare-and-swap head over the same object.
    "platform_object_state": lambda i: {
        "id": 7100 + i, "platform": "signal", "account_key": "acct",
        "conversation_id": "g1", "source_kind": "reaction",
        "object_ref": f"msg:s{i}:{MS0 + i}",
        "source_state": {"standing": {"👍": [f"s{i}"]}, "counts": {},
                  "reactors": [f"s{i}"], "snapshot": False},
        "applied": 1, "head_observation_id": 7000 + i,
        "observed_ms": MS0 + i, "ordering": "arrival",
        "coverage": {"complete": True, "covered": "event",
                     "gaps": [], "reason": ""},
        "projection_rev": 1,
    },
}

#: The column each revision moves, and to what.
REVISE: dict[str, tuple[str, Callable[[int], Any]]] = {
    "pending_pass_stimulus": ("eligible_at", lambda n: T0 + timedelta(seconds=n)),
    "graph_stimulus_claim": ("settled", lambda n: T0 + timedelta(seconds=n)),
    "tool_call_log": ("tool_result", lambda i: {"revised": i}),
    "watch_result": ("content_hash", lambda i: f"generated-watch-hash-revised-{i}"),
    "presence_event": ("state", lambda i: "tombstoned"),
    "activity_event": ("title", lambda i: f"Revised Game {i}"),
    "activity_session": ("title", lambda i: f"Revised Game {i}"),
    "rollup_coplay": ("title", lambda i: f"Revised Game {i}"),
    "claim_support": ("support_count", lambda i: i + 2),
    "lesson_tally": ("contradiction", lambda i: i + 2),
    "intention_verdict": ("state", lambda i: "tombstoned"),
    "intention_stop": ("author", lambda i: f"generated-revised-person-{i}"),
    "forget_request": ("blocked", lambda i: [{"graph_id": "cg-claim-0", "table": "fixture"}]),
    "dispute": ("author", lambda i: f"generated-revised-person-{i}"),
    "expired_coverage": ("to", lambda i: T0 + timedelta(hours=2 + i)),
    **managed_rows.REVISE,
    "registry": ("content_hash", lambda i: f"hash-{i}"),
    "graph_exchange": ("text", lambda i: f"Fixture: revised exchange {i}"),
    "graph_deed": ("text", lambda i: f"Fixture: revised deed {i}"),
    "entity": ("name", lambda i: f"Revised entity {i}"),
    "claim": ("content", lambda i: {"text": f"Revised claim {i}"}),
    "intention": ("review_time", lambda i: T0 + timedelta(hours=100 + i)),
    "edge": ("state", lambda i: "retired"),
    # The CHECK keeps the column closed: a revision cycles the legitimate
    # non-seed statuses (seeds are `pending`) instead of inventing values.
    "messages": ("delivery_status",
                 lambda i: ("sent", "failed", "uncertain")[i % 3]),
    "message_edit": ("body", lambda i: f"re-edited {i}"),
    "message_reaction": ("removed", lambda i: 1),
    "message_delete": ("ts", lambda i: MS0 + 100 + i),
    "media_item": ("filename", lambda i: f"revised-{i}.png"),
    "computer_sessions": ("objective", lambda i: f"task {i}, continued"),
    "compute_jobs": ("state", lambda i: "firing"),
    "instagram_summons": ("state", lambda i: "published"),
    "analytics_watermark": ("last_fix_id", lambda i: 100 + i),
    "tag_debounce_state": ("last_allowed_at", lambda i: MS0 + 5 + i),
    "media_objects": ("description", lambda i: f"now shows {i}"),
    "video_readings": ("reading", lambda i: f"re-read {i}"),
    "presence_fixes": ("address", lambda i: f"near {i}"),
    "music_queue": ("position", lambda i: 50 + i),
    "music_session": ("paused", lambda i: True),
    "geocode_cache": ("address", lambda i: f"renamed {i}"),
    "sticker_index": ("hits", lambda i: 7 + i),
    "fetched_pages": ("blob_key", lambda i: f"generated-page-revision-{i}"),
    "social_item": ("caption", lambda i: f"edited caption {i}"),
    "social_item_count": ("likes", lambda i: i + 10),
    "social_item_state": ("source_state", lambda i: "hidden"),
    "social_poll": ("outcome", lambda i: "read_ok"),
    "presence_places": ("name", lambda i: f"renamed place {i}"),
    "presence_stays": ("place_id", lambda i: 6200 + i),
    "presence_trips": ("corridor_id", lambda i: 6400 + i),
    "presence_derived_places": ("label", lambda i: f"label {i}"),
    "presence_occupancy": ("dwell_ms", lambda i: 2000 + i),
    "presence_place_rhythm": ("sample_count", lambda i: 5 + i),
    "presence_corridors": ("sample_count", lambda i: 9 + i),
    "rollup_build": ("status", lambda i: "abandoned"),
    "rollup_fold_state": ("logical_now_ms", lambda i: MS0 + 99 + i),
    "rollup_colocation": ("stay_count", lambda i: 3 + i),
    "rollup_outing": ("open", lambda i: 1),
    "rollup_daybook": ("messages", lambda i: 10 + i),
    "rollup_tie": ("replies_ba", lambda i: 1 + i),
    "rollup_response": ("outcome", lambda i: "responded"),
    # 0144: the table's real in-place write — a retained observation's
    # target re-linking (`resolve_targets`/`relink_arriving_targets`).
    "platform_observation": ("target_message_id", lambda i: 1000),
    # The fold's head re-folding (`_apply_head`'s UPDATE).
    "platform_object_state": ("source_state", lambda i: {
        "standing": {"👀": [f"s{i}"]}, "counts": {},
        "reactors": [f"s{i}"], "snapshot": False}),
}

#: One append-only row, number `n`, citing the stable key-0 parents.
APPEND: dict[str, Callable[[int], dict[str, Any]]] = {
    **managed_rows.APPEND,
    "music_operations": lambda n: {
        "actor": "p", "id": _uuid("mo", n), "kind": "add", "unit": "u", "digest": f"{n:064x}",
        "outcome": "complete", "revision": n,
    },
    "graph_replay_receipt": lambda n: {
        "unit": "u", "pass_id": f"generated-replay-{n}", "clock": T0,
        "inputs": {f"generated-item-{n}": "generated-digest"},
    },
    "room_roster": lambda n: {
        "platform": "signal", "conversation_id": f"generated-room-{n}", "status": "ok",
        "members": [[f"generated-member-{n}"]], "observed_at": T0,
    },
    "graph_stimulus": lambda n: {
        "unit": "u", "kind": "new_item", "graph_id": f"generated-stimulus-item-{n}",
        "eligible_at": T0, "source": "message",
    },
    "nora_act": lambda n: {
        "id": f"generated-act-{n}", "graph_id": f"generated-act-item-{n}", "unit": "u",
        "executor": "test.deliver", "trigger_id": f"generated-trigger-{n}", "ordinal": 0,
        "destination": "test-destination", "act_kind": "delivery", "guarantee": "unknown",
    },
    "nora_act_outcome": lambda n: {
        "id": n, "act_id": f"generated-act-{n}", "unit": "u",
        "graph_id": f"generated-outcome-item-{n}", "verdict": "done",
    },
    "nora_pass_output": lambda n: {
        "id": f"generated-output-{n}", "graph_id": f"generated-output-item-{n}", "unit": "u",
        "pass": f"generated-pass-{n}", "output_kind": "expression", "content": ["Generated draft"],
    },
    "decision_log": lambda n: {
        "id": f"d{n}", "writer": "tag", "platform": "signal", "conversation_id": "g1",
        "verdict": "replied", "ts": MS0 + n,
    },
    "computer_events": lambda n: {
        "id": _uuid("ce", n), "operation_id": _uuid("ce-op", n), "phase": "finished",
        "started_at": T0, "finished_at": T0, "actor": "tag",
        "platform": "signal", "conversation_id": "g1", "conversation_type": "group",
        "tag_id": f"t{n}", "scope": "ab" * 16, "tool": "computer_run", "path": "direct",
        "trace_id": "", "span_id": "", "status": "ok",
        "request": {"command": f"echo {n}"},
    },
    # 0084_documents: a document's identity and one snapshot per revision.
    "documents": lambda n: {
        "id": _uuid("doc", n), "platform": "signal", "conversation_id": "g1",
        "created_by": "ken",
    },
    "document_revision": lambda n: {
        "document_id": _uuid("doc", n), "revision": 1, "title": f"doc {n}",
        "spec": {"version": 1}, "text": f"doc {n}", "sha256": f"{n:064x}",
        "written_by": "tag",
    },
    # 0087_document_state: one row per change of a document's state.
    "document_state": lambda n: {
        "document_id": _uuid("doc", n), "state": "archived", "set_by": "ken",
    },
    # 0174_document_operation: one append-only record per document API operation.
    "document_operation": lambda n: {
        "actor": "ken", "id": _uuid("doc-op", n), "kind": "archive",
        "subject": _uuid("doc", n), "digest": f"{n:064x}", "outcome": "complete",
        "reason": None, "revision": 1, "state": "archived",
    },
    # 0178_memory_operation: one append-only record per `intake` dispute or forget.
    "memory_operation": lambda n: {
        "actor": "ken", "id": _uuid("memory-op", n), "kind": "dispute", "unit": "friends",
        "subject": f"claim-{n}", "digest": f"{n:064x}", "outcome": "complete",
        "reason": None,
    },
    # 0097_otp: a one-time code, and one check of it.
    "otp_challenge": lambda n: {
        "challenge_id": _uuid("otp", n), "person_id": "ken", "purpose": "sign_in",
        "platform": "signal", "code_hash": f"{n:064x}", "issued_at": T0,
        "expires_at": T0 + timedelta(minutes=5),
    },
    "otp_attempt": lambda n: {
        "challenge_id": _uuid("otp", n), "ok": False, "attempted_at": T0,
    },
    # 0184_otp_claim: the sender's claim of a request, holding its code's hash.
    "otp_claim": lambda n: {"challenge_id": _uuid("otp", n), "code_hash": f"{n:064x}"},
    # 0108_social_perception: one attempt to perceive an item's media.
    "social_perception": lambda n: {
        "id": _uuid("sv", n), "network": "instagram", "item_id": f"item{n}",
        "person": "ken", "units": ["friends"], "origin": "poll", "outcome": "ok",
        "calls": 1, "at": T0,
    },
    # 0109_blob_tombstone: a story frame's bytes deleted at their bound.
    "blob_tombstone": lambda n: {
        "id": _uuid("bt", n), "sha256": f"{n:064x}", "kind": "story_frame", "reason": "hard_limit",
        "deleted_at": T0,
    },
    # 0101_self_tension: a lesson refused by the law.
    "self_tension": lambda n: {
        "id": _uuid("st", n), "unit": "friends", "source": "lesson",
        "doctrine_file": "rooms/conduct.md", "doctrine_line": n + 1,
        "doctrine_text": f"rule {n}", "would_have_said": f"lesson {n}",
        "citations": [f"response:{n + 1}"], "why": "it loosens the rule",
        "written_at": MS0 + n, "established_by": "test",
    },
    # Migration 0083: one row per file that left the computer.
    "computer_exports": lambda n: {
        "id": _uuid("cx", n), "platform": "signal", "conversation_id": "g1",
        "scope": "ab" * 16, "path": f"out/{n}.png", "destination": "link",
        "sha256": f"{n:064x}", "size_bytes": n, "media_type": "image/png",
        "title": f"page {n}", "tag_id": f"t{n}", "operation_id": _uuid("cx-op", n),
        "artifact_id": f"art_{n}", "url": f"https://example.invalid/{n}",
    },
    "revision_blob": lambda n: {"sha256": f"{n:064x}", "content": f"text {n}"},
    "doctrine_revision": lambda n: {
        "corpus": "doctrine", "content_sha256": f"{n:064x}", "files": {}, "loaded_at": T0,
    },
    "source_health": lambda n: {
        "source": "presence", "scope": "c1", "event": "poll", "outcome": "ok", "at_ms": MS0 + n,
    },
    "presence_member_state": lambda n: {
        "circle_id": "generated-circle", "person_id": "generated-person", "state": "live",
        "at_ms": MS0 + n,
    },
    "config_revision": lambda n: {
        "file": "policy.toml", "path": "/p", "content_sha256": f"{n:064x}", "loaded_at": T0,
    },
    "deploy_revision": lambda n: {"started_at": T0, "manifest_status": "absent"},
    # Migration 0077_assess_report: the Assess adaptor's one store.
    "assess_report": lambda n: {
        "kind": "nightly_dq", "run_at_ms": MS0 + n,
        "results": [{"check": "cross_room_duplicate_events", "status": "ok"}],
    },
}

#: Rebuilt from restored sources, never copied from the snapshot source.
DERIVED = {
    "graph_search": lambda i: {
        "graph_id": ROWS["registry"](i)["id"], "unit": "u", "text": f"Derived text {i}",
    },
}
