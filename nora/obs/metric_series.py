"""Gauge and histogram metric specifications (name, help, buckets/labels)."""

from __future__ import annotations

from nora.domain.media_join import JOIN_PATHS
from nora.domain.platform_state import PLATFORM_STATES

_DEFAULT_BUCKETS: tuple[float, ...] = (0.1, 0.25, 0.5, 1, 2, 5, 10, 15, 30)
_JOIN_PATHS = " / ".join(JOIN_PATHS)

GAUGE_SPECS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "nora_oauth_last_refresh_timestamp_seconds",
        "Unix time of the lane's last SUCCESSFUL token refresh (0: none under "
        "the current login). `time() - this` past twice the interval means the "
        "keepalive is not keeping the login alive.",
        ("lane",),
    ),
    (
        "nora_oauth_access_expiry_timestamp_seconds",
        "Unix time the lane's current access token expires (0: unknown).",
        ("lane",),
    ),
    (
        "nora_oauth_refresh_interval_seconds",
        "The lane's configured keepalive interval: the longest it goes without "
        "a refresh. The staleness alert compares against twice this.",
        ("lane",),
    ),
    (
        "nora_oauth_refresh_refused",
        "1 when the lane's last refresh failed for a reason no retry fixes (the "
        "issuer refused the refresh token, or the state file is unwritable); 0 "
        "after a success or at registration.",
        ("lane",),
    ),
    (
        "nora_music_expected_playing",
        "1 when nora believes a track is currently playing for the guild.",
        ("guild_id",),
    ),
    (
        "nora_music_controller_playing",
        "1 when the audio controller reports audio actually moving for the "
        "guild (status playing, position advancing, not autopaused). 0 when "
        "it reports otherwise. ABSENT, never 0, when nora could not read it "
        "— a gauge that cannot be measured must not assert a value.",
        ("guild_id",),
    ),
    ("nora_last_event_age_seconds", "Seconds since the last ingest event.", ()),
    (
        "nora_row_history_rows",
        "Hourly estimate of row_history versions per table; ABSENT if the sample met none.",
        ("table",),
    ),
    (
        "nora_row_history_bytes",
        "Hourly estimate of row_history bytes per table; ABSENT if the sample met none.",
        ("table",),
    ),
    (
        "nora_adapter_last_event_age_seconds",
        "Seconds since the last ingest event, per platform.",
        ("platform",),
    ),
    (
        "nora_identity_aliases",
        "Distinct id forms Nora recognises as her own, by platform. 1 means "
        "enrichment produced nothing beyond the configured primary.",
        ("platform",),
    ),
    (
        "nora_presence_last_collection_age_seconds",
        "Seconds since this circle's last SUCCESSFUL collection. Climbing means "
        "the daemon is up but not collecting.",
        ("circle",),
    ),
    (
        "nora_analytics_rollup_age_seconds",
        "Seconds since this subject's last successful analytics rollup run. "
        "Climbing means the daemon is up but not deriving.",
        ("subject",),
    ),
    (
        "nora_graph_observe_last_tick_age_seconds",
        "Seconds since GraphObserve's last completed tick, computed at scrape time.",
        (),
    ),
    (
        "nora_proactive_last_tick_age_seconds",
        "Seconds since ProactivePoller's last completed poll, computed at scrape time.",
        (),
    ),
    (
        "nora_wake_last_poll_age_seconds",
        "Seconds since WakePoller's last completed poll, computed at scrape time.",
        (),
    ),
    (
        "nora_summons_writes_blocked",
        "1 when the last public summons write was refused writes_blocked "
        "(the bridge latched comment writes off after an action block; an "
        "operator must clear it), 0 after a write published.",
        (),
    ),
    (
        "nora_stimulus_pending_age_seconds",
        "Age of a unit's oldest pending stimulus that could wake it, set by the wake "
        "evaluator each tick; 0 when nothing is pending "
        "(docs/design/cognition/loop.md). ABSENT until the "
        "evaluator's first tick for the unit.",
        ("unit",),
    ),
    (
        "nora_computer_up",
        "1 when Nora's last contact with computerd got an answer, 0 when it "
        "did not (refused, timed out, or a non-200 such as a 401 after a token "
        "rotation). Set by the timed probe AND by every computer call. ABSENT "
        "while [computer] is off and until the first probe: not applicable, "
        "never 0.",
        ("target",),
    ),
    (
        "nora_bridge_queue_waiting_entries",
        "Stream entries the consumer group has NEVER delivered — counted "
        "strictly after the group's last-delivered-id by "
        "nora/platform/bridge/inspection.py. NOT XLEN: stream length keeps "
        "ACKed and retained entries.",
        ("platform",),
    ),
    (
        "nora_bridge_queue_waiting_oldest_seconds",
        "Age of the oldest never-delivered entry. ABSENT when none wait.",
        ("platform",),
    ),
    (
        "nora_bridge_queue_pending_entries",
        "Entries delivered but not ACKed — the consumer-group PEL, a "
        "disjoint set from _waiting_entries, never summed into one backlog "
        "number.",
        ("platform",),
    ),
    (
        "nora_bridge_queue_pending_oldest_seconds",
        "Idle time of the longest-idle PEL entry — milliseconds since its "
        "last DELIVERY, from XPENDING's own time_since_delivered evidence; "
        "never the entry's enqueue age (an entry enqueued yesterday and "
        "delivered now is a fresh pending). ABSENT when none are pending.",
        ("platform",),
    ),
    (
        "nora_bridge_deferred_work_entries",
        "bridge_work rows still owning unfinished obligations, per "
        "non-terminal state (pending/running/retryable_failure). Redis empty "
        "does not mean all work finished — an ACKed event's transferred "
        "obligations live here.",
        ("platform", "state"),
    ),
    (
        "nora_bridge_retained_work_entries",
        "Terminal-but-retained bridge_work rows (failed_retained/uncertain) "
        "— the visible, requeueable record of what did not complete.",
        ("platform", "state"),
    ),
    (
        "nora_bridge_retained_actions",
        "bridge_action rows in a retained state (uncertain) — effects that "
        "may have happened and need an operator.",
        ("platform", "state"),
    ),
    (
        "nora_platform_state",
        "1 for the platform's current liveness state, 0 for the others: "
        + ", ".join(PLATFORM_STATES),
        ("platform", "state"),
    ),
)

HISTOGRAM_SPECS: tuple[tuple[str, str, tuple[float, ...], tuple[str, ...]], ...] = (
    (
        "nora_cognition_wake_seconds",
        "Wall-clock duration of one reflection wake pass.",
        (1, 5, 15, 30, 60, 120, 300, 600),
        (),
    ),
    (
        "nora_cognition_review_seconds",
        "Wall-clock duration of one reflection review pass.",
        (1, 5, 15, 30, 60, 120, 300, 600),
        (),
    ),
    (
        "nora_cognition_assembly_seconds",
        "Wall-clock duration of one pass context assembly, by pass_name.",
        (0.05, 0.1, 0.25, 0.5, 1, 2, 5, 12),
        ("pass_name",),
    ),
    (
        "nora_cognition_query_seconds",
        "Wall-clock duration of one scoped Cognitive Graph retrieval.",
        (0.05, 0.1, 0.25, 0.5, 1, 2, 5, 12),
        (),
    ),
    (
        "nora_tag_latency_seconds",
        "End-to-end tag latency, including the model call.",
        _DEFAULT_BUCKETS,
        (),
    ),
    (
        "nora_llm_latency_seconds",
        "Model invocation latency, by which path was speaking "
        '(audience="tag" | "heartbeat"). The two carry different timeouts.',
        _DEFAULT_BUCKETS,
        ("audience",),
    ),
    (
        "nora_overhead_seconds",
        "Tag latency excluding the model call.",
        _DEFAULT_BUCKETS,
        (),
    ),
    (
        "nora_messages_per_tag",
        "Messages actually delivered to the group per admitted tag.",
        (0, 1, 2, 3, 4, 5, 10),
        (),
    ),
    (
        "nora_speech_format_seconds",
        "Wall-clock duration of one speech-formatter model call, on every exit "
        "that made one, refusals and timeouts included.",
        (0.25, 0.5, 0.75, 1, 1.5, 2, 3, 5),
        (),
    ),
    (
        "nora_media_join_seconds",
        "Wall-clock cost of one media join, by the PATH that paid it "
        f"({_JOIN_PATHS}). Excludes calls with no media in the window.",
        (0.005, 0.025, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30),
        ("path",),
    ),
    (
        "nora_media_blobs_joined",
        "Distinct blobs looked up in one media join, by path — the count the "
        "latency above is a function of, and the reading that says whether "
        "`DEFAULT_MAX_BLOBS` is binding.",
        (1, 3, 8, 21, 50, 100, 200, 500),
        ("path",),
    ),
    (
        "nora_media_comprehension_seconds",
        "One media comprehension read's latency — the model call alone for an "
        "image, the whole chunk run for a video. Excludes cache hits.",
        (1, 2, 5, 10, 20, 40, 80, 160, 300),
        (),
    ),
    (
        "nora_bridge_queue_wait_seconds",
        "Source-independent enqueue→claim time per work item, measured from "
        "the envelope's queued_ms. Labels: platform.",
        _DEFAULT_BUCKETS,
        ("platform",),
    ),
    (
        "nora_bridge_stage_seconds",
        "One bridge stage's duration (a work attempt per kind, or the "
        "deliver/claim/ack operations). `stage` is the telemetry.QueueStage "
        "vocabulary; `outcome` the WorkOutcome/ActionOutcome sets.",
        _DEFAULT_BUCKETS,
        ("platform", "stage", "outcome"),
    ),
    (
        "nora_event_loop_lag_seconds",
        "How late the main asyncio event loop woke past its scheduled tick.",
        (0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
        (),
    ),
)
