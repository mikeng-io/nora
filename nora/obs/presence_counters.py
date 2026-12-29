"""Presence and mobility-analytics counter specifications (name, help, labels)."""

from __future__ import annotations

PRESENCE_COUNTERS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "nora_presence_fixes_total",
        "Distinct location fixes written to presence_fixes, by circle and the "
        "wire_state the fix carried (live / stale). A change-recorder count: a "
        "still member does not increment it (docs/design/presence/README.md).",
        ("circle", "wire_state"),
    ),
    (
        "nora_presence_reads_total",
        "Life360 circle reads, by circle and outcome "
        "(ok / unavailable / challenge / banned).",
        ("circle", "status"),
    ),
    (
        "nora_presence_place_reads_total",
        "Life360 saved-place reads, by circle and outcome "
        "(ok / unavailable / challenge / banned).",
        ("circle", "status"),
    ),
    (
        "nora_presence_member_states_total",
        "Members classified per collection cycle, by wire_state "
        "(live / stale / sharing_off / disconnected / no_fix / unavailable).",
        ("wire_state",),
    ),
    (
        "nora_presence_auth_alarms_total",
        "Life360 auth/ban alarms from the client, by reason "
        "(banned / challenge / auth_403).",
        ("reason",),
    ),
    (
        "nora_presence_canary_total",
        "Presence collector canary trips, by reason (non_json / empty_circle).",
        ("reason",),
    ),
    (
        "nora_presence_disclosure_refusals_total",
        "Location answers that Clearance closed (docs/design/system/read-path.md). `reason`: "
        "`unread` (who is there could not be read; answered as unavailable), `off` "
        "(location is off in that room, or nobody there is known).",
        ("reason",),
    ),
    (
        "nora_analytics_stays_total",
        "Stays written to presence_stays, by subject.",
        ("subject",),
    ),
    (
        "nora_analytics_places_total",
        "Derived places upserted, by subject and kind (home/work).",
        ("subject", "kind"),
    ),
    (
        "nora_analytics_unlabeled_total",
        "Times a cluster resolved to unlabeled instead of home/work, or an "
        "existing place expired to unlabeled on a freshness recheck.",
        ("subject",),
    ),
    (
        "nora_analytics_occupancy_bins_total",
        "Hour-of-week occupancy bins updated (Tier 3), by subject.",
        ("subject",),
    ),
    (
        "nora_analytics_anomalies_total",
        "Newly closed stays that are unusual against the subject's own history "
        "(duration/arrival/departure robust |z| above anomaly_z_threshold at "
        "that place, a never-visited place, or somewhere other than where the "
        "hour-of-week forecast put them), by subject and kind.",
        ("subject", "kind"),
    ),
    (
        "nora_analytics_trips_total",
        "Trips written to presence_trips (Tier 5), by subject.",
        ("subject",),
    ),
    (
        "nora_analytics_corridors_total",
        "Corridors touched by clustering (Tier 5), by subject and outcome "
        "(created = a brand-new corridor row; reconfirmed = an existing one "
        "gained samples).",
        ("subject", "outcome"),
    ),
)
