"""Social stream, bridge transport, and API door counter specifications."""

from __future__ import annotations

from nora.domain.api import CONTRACT_NAMES, OPERATION_OUTCOMES, READ_OUTCOMES
from nora.domain.blobs import BROKEN_OFF
from nora.domain.config_reload import RELOAD_OUTCOMES
from nora.domain.social_stream import (
    BACKFILL_ENDS,
    BACKFILL_ITEM_OUTCOMES,
    BYTE_DELETION_REASONS,
    CUSTODY_OUTCOMES,
    POLL_OUTCOMES,
    POLL_STAGES,
    SKIP_REASONS,
)

SOCIAL_AND_BRIDGE_COUNTERS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "nora_social_polls_total",
        "Social stream probes and reads, one per social_poll row, by network, "
        "stage (" + " / ".join(POLL_STAGES) + ") and outcome ("
        + " / ".join(POLL_OUTCOMES) + ").",
        ("network", "stage", "outcome"),
    ),
    (
        "nora_social_upstream_calls_total",
        "Upstream calls the social poller spent against the login's hourly budget, "
        "by network and stage: a probe counts its source's probe cost, a read one.",
        ("network", "stage"),
    ),
    (
        "nora_social_poll_skipped_total",
        "Social poller ticks that stopped before every due member was probed, by "
        "network and reason (" + " / ".join(SKIP_REASONS) + ").",
        ("network", "reason"),
    ),
    (
        "nora_social_backfill_items_total",
        "Items on back-fill pages, by network and outcome ("
        + " / ".join(BACKFILL_ITEM_OUTCOMES) + "): past_limit is older than "
        "backfill_max_days or past backfill_max_items, and is not recorded.",
        ("network", "outcome"),
    ),
    (
        "nora_social_backfill_ended_total",
        "Members whose back-fill ended, by network and reason ("
        + " / ".join(BACKFILL_ENDS) + ").",
        ("network", "reason"),
    ),
    (
        "nora_social_counts_recorded_total",
        "social_item_count rows appended, by network: one per listed item whose "
        "likes, comments, reposts or hidden-likes switch differ from its latest "
        "row, on any list, back-fill, re-walk or recount page.",
        ("network",),
    ),
    (
        "nora_social_custody_total",
        "Media items of recorded social items, at the recording or the one later "
        "try, by network and what became of their bytes ("
        + " / ".join(CUSTODY_OUTCOMES) + "). Only stored names bytes in custody.",
        ("network", "outcome"),
    ),
    (
        "nora_social_story_bytes_deleted_total",
        "Story frame media deleted at their bound, one per content address "
        "tombstoned, by reason (" + " / ".join(BYTE_DELETION_REASONS) + "): embedded "
        "went story_media_keep_days after expiry once perceived and embedded, "
        "hard_limit at story_media_keep_max_days whatever existed.",
        ("reason",),
    ),
    (
        "nora_social_story_unembedded_total",
        "Story frames whose bytes went at the hard limit with no embedding: they "
        "stay unembedded for good. Counted, not an error.",
        (),
    ),
    (
        "nora_social_actions_total",
        "Mutative social actions and account-scoped request reads, by network, "
        "verb, status (ok / nothing_found / ambiguous / refused / unavailable) "
        "and occasion.",
        ("network", "verb", "status", "occasion"),
    ),
    (
        "nora_config_reloads_total",
        "Identity/policy reloads by outcome: " + ", ".join(RELOAD_OUTCOMES),
        ("file", "outcome"),
    ),
    (
        "nora_bridge_access_unknown_drops_total",
        "Events a bridge dropped while nobody could say which rooms are allowed, by "
        "admission.UnknownReason; no room, sender or content.",
        ("platform", "reason"),
    ),
    (
        "nora_bridge_queue_events_total",
        "Bridge queue lifecycle transitions, one per allowlisted JSON line. "
        "`event` is the telemetry.LifecycleEvent vocabulary.",
        ("platform", "event"),
    ),
    (
        "nora_bridge_work_attempts_total",
        "Bridge work attempts by terminal/non-terminal result. `outcome` is "
        "the telemetry.WorkOutcome vocabulary (bridge_work.state minus the "
        "non-results pending/running).",
        ("platform", "kind", "outcome"),
    ),
    (
        "nora_bridge_actions_total",
        "Bridge outbound actions counted at the DURABLE bridge_action result "
        "boundary, never at HTTP acceptance. `outcome` is the "
        "telemetry.ActionOutcome vocabulary.",
        ("platform", "op", "outcome"),
    ),
    (
        "nora_bridge_inspections_total",
        "Bridge queue inspections that RAN, by R-27 result. `result` is the "
        "telemetry.InspectionResult vocabulary — `unavailable` here means "
        "the read failed, and every gauge above is then ABSENT rather than "
        "a fabricated zero.",
        ("platform", "result"),
    ),
    (
        "nora_discord_thread_refusals_total",
        "Discord thread events, commands and effects refused, by reason: private, or unknown when "
        "the thread's privacy could not be read. It carries no thread id, name or content.",
        ("reason",),
    ),
    (
        "nora_telegram_updates_total",
        "Telegram updates confirmed, by outcome "
        "(captured, denied, refused, uncaptured) and reason; no chat id or content.",
        ("outcome", "reason"),
    ),
    (
        "nora_api_reads_total",
        "API reads by declared contract ("
        + "/".join(CONTRACT_NAMES)
        + "), declared collection and outcome ("
        + "/".join((*READ_OUTCOMES, BROKEN_OFF))
        + ").",
        ("contract", "collection", "outcome"),
    ),
    (
        "nora_api_operations_total",
        "API operations by declared contract ("
        + "/".join(CONTRACT_NAMES)
        + "), declared kind and outcome ("
        + "/".join(OPERATION_OUTCOMES)
        + ").",
        ("contract", "kind", "outcome"),
    ),
    (
        "nora_device_notices_total",
        "Tries to tell a device that Nora wrote to the portal, by how each ended: told (the push "
        "service took it), gone (the registration ended), away (it took nothing), refused, or "
        "uncertain.",
        ("outcome",),
    ),
)
