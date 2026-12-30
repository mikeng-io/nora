"""Presence source tables, derived stays, places, trips, corridors, and geocode cache."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.infra.sql.metadata import METADATA
from nora.infra.sql.schema_helpers import recorded_at

# Co-locate raw presence fixes with the Record so analytics can derive stays without
# copying source data.
PRESENCE_FIXES = sa.Table(
    "presence_fixes",
    METADATA,
    sa.Column("id", sa.Integer, sa.Identity(always=False), primary_key=True),
    sa.Column("circle_id", sa.Text, nullable=False),
    sa.Column("person_id", sa.Text, nullable=False),
    # The observing unit this collector copy belongs to; NULL is unscoped input,
    # never a graph registration.
    sa.Column("unit", sa.Text),
    # Epoch milliseconds — the position's own timestamp (Life360's unit). BIGINT
    # for the same overflow reason `messages.ts` is.
    sa.Column("ts", sa.BigInteger, nullable=False),
    sa.Column("lat", sa.Float, nullable=False),
    sa.Column("lng", sa.Float, nullable=False),
    sa.Column("accuracy_m", sa.Float),
    sa.Column("is_driving", sa.Integer),
    sa.Column("battery", sa.Float),
    sa.Column("address", sa.Text),
    # Life360's own reported ground speed, km/h, converted from wire m/s at
    # parse time; the wire's `-1` unknown sentinel arrives here as `None`.
    sa.Column("speed_kmh", sa.Float),
    # Epoch milliseconds: when Life360 says the member came to where this position is.
    sa.Column("arrived_ms", sa.BigInteger),
    sa.Column("wire_state", sa.Text, nullable=False),
    # Epoch milliseconds: when Nora wrote this row, distinct from `ts`. Kept
    # separate because a stationary phone holds one fix for many minutes — `ts`
    # is the age of the position, `recorded_at` the age of the observation.
    sa.Column("recorded_at", sa.BigInteger, nullable=False),
)

# Alembic cannot compare the descending expression. Keep the newest fix first within
# each circle and person.
IDX_PRESENCE_MEMBER_TS = sa.Index(
    "idx_presence_member_ts",
    PRESENCE_FIXES.c.circle_id,
    PRESENCE_FIXES.c.person_id,
    sa.text("ts DESC"),
)

# A person's fixes from every circle: beside an instant, and as they were recorded.
IDX_PRESENCE_PERSON_TS = sa.Index(
    "idx_presence_person_ts", PRESENCE_FIXES.c.person_id, PRESENCE_FIXES.c.ts,
)
IDX_PRESENCE_PERSON_RECORDED = sa.Index(
    "idx_presence_person_recorded",
    PRESENCE_FIXES.c.person_id, PRESENCE_FIXES.c.recorded_at, PRESENCE_FIXES.c.id,
)

# Named household landmarks are independent of inferred stays.
PRESENCE_PLACES = sa.Table(
    "presence_places",
    METADATA,
    sa.Column("circle_id", sa.Text, nullable=False),
    sa.Column("place_id", sa.Text, nullable=False),
    sa.Column("name", sa.Text),
    sa.Column("lat", sa.Float),
    sa.Column("lng", sa.Float),
    sa.Column("radius_m", sa.Float),
    # Life360 wire address (address1/address2 joined) — falls back to null, never fabricated.
    sa.Column("address", sa.Text),
    # Epoch milliseconds: when Nora last saw this place on the wire.
    sa.Column("updated_ms", sa.BigInteger, nullable=False),
)

# Track derivation progress separately so rebuilding stays and places never mutates source fixes.
PRESENCE_STAYS = sa.Table(
    "presence_stays",
    METADATA,
    sa.Column("id", sa.Integer, sa.Identity(always=False), primary_key=True),
    # The stable key: person_id is mutable (a rename splits one person) and is kept as observed.
    sa.Column("subject_id", sa.Text, nullable=False),
    sa.Column("person_id", sa.Text, nullable=False),
    sa.Column("circle_id", sa.Text, nullable=False),
    sa.Column("started_ts", sa.BigInteger, nullable=False),
    sa.Column("ended_ts", sa.BigInteger, nullable=False),
    sa.Column("lat", sa.Float, nullable=False),
    sa.Column("lng", sa.Float, nullable=False),
    sa.Column("radius_m", sa.Float, nullable=False),
    sa.Column("fix_count", sa.Integer, nullable=False),
    sa.Column("place_id", sa.Integer, nullable=True),
    # The mode Life360 address of the stay's fixes, kept so a place's name is a
    # function of its stays, not of the one cycle that saw their fixes.
    sa.Column("address", sa.Text, nullable=True),
    # The build that computed this row, the lineage it rests on (one person's
    # fixes, `[["presence", <subject>, null]]`) and system time.
    sa.Column("build_id", sa.BigInteger, nullable=False),
    sa.Column("build_lineage", pg.JSONB, nullable=False),
    recorded_at(),
)

# Keep descending order within each subject for the latest stay lookup.
IDX_PRESENCE_STAYS_SUBJECT_TS = sa.Index(
    "idx_presence_stays_subject_ts",
    PRESENCE_STAYS.c.subject_id,
    sa.text("started_ts DESC"),
)

PRESENCE_DERIVED_PLACES = sa.Table(
    "presence_derived_places",
    METADATA,
    sa.Column("id", sa.Integer, sa.Identity(always=False), primary_key=True),
    sa.Column("subject_id", sa.Text, nullable=False),
    sa.Column("circle_id", sa.Text, nullable=False),
    sa.Column("lat", sa.Float, nullable=False),
    sa.Column("lng", sa.Float, nullable=False),
    sa.Column("radius_m", sa.Float, nullable=False),
    sa.Column("source_kind", sa.Text, nullable=False),
    sa.Column("place_confidence", sa.Float, nullable=False),
    sa.Column("label", sa.Text, nullable=True),
    sa.Column("saved_place_id", sa.Text, nullable=True),
    sa.Column("first_seen_ts", sa.BigInteger, nullable=False),
    sa.Column("last_seen_ts", sa.BigInteger, nullable=False),
    # Build, lineage, system time — see `presence_stays`.
    sa.Column("build_id", sa.BigInteger, nullable=False),
    sa.Column("build_lineage", pg.JSONB, nullable=False),
    recorded_at(),
    sa.CheckConstraint(
        "source_kind IN ('home','work','unlabeled')", name="ck_derived_places_kind"
    ),
)

IDX_PRESENCE_DERIVED_PLACES_SUBJECT_KIND = sa.Index(
    "idx_presence_derived_places_subject_kind",
    PRESENCE_DERIVED_PLACES.c.subject_id,
    PRESENCE_DERIVED_PLACES.c.source_kind,
)

# Key occupancy and rhythm by derived place so observations share a stable spatial identity.
PRESENCE_OCCUPANCY = sa.Table(
    "presence_occupancy",
    METADATA,
    sa.Column("id", sa.Integer, sa.Identity(always=False), primary_key=True),
    sa.Column("subject_id", sa.Text, nullable=False),
    sa.Column("place_id", sa.Integer, nullable=False),
    # 0..167, Monday 00:00 local = 0; Asia/Hong_Kong has no DST, so a flat day step is safe.
    sa.Column("hour_of_week", sa.Integer, nullable=False),
    sa.Column("dwell_ms", sa.BigInteger, nullable=False, server_default=sa.text("0")),
    sa.Column("updated_ts", sa.BigInteger, nullable=False),
    # Build, lineage, system time — see `presence_stays`.
    sa.Column("build_id", sa.BigInteger, nullable=False),
    sa.Column("build_lineage", pg.JSONB, nullable=False),
    recorded_at(),
    sa.UniqueConstraint(
        "subject_id", "place_id", "hour_of_week", name="uq_occupancy_bin"
    ),
    sa.CheckConstraint(
        "hour_of_week >= 0 AND hour_of_week < 168", name="ck_occupancy_how"
    ),
)

# Replace the whole rhythm on recomputation so obsolete bins cannot survive.
PRESENCE_PLACE_RHYTHM = sa.Table(
    "presence_place_rhythm",
    METADATA,
    sa.Column("subject_id", sa.Text, primary_key=True),
    sa.Column("place_id", sa.Integer, primary_key=True),
    # Circular mean, local time-of-day in minutes (0..1439.999) — an arithmetic mean of 23:50 and
    # 00:10 yields 12:00; the circular mean stays near 00:00.
    sa.Column("mean_arrival_minute", sa.Float, nullable=True),
    sa.Column("mean_departure_minute", sa.Float, nullable=True),
    sa.Column("duration_median_ms", sa.BigInteger, nullable=True),
    sa.Column("duration_mad_ms", sa.BigInteger, nullable=True),
    sa.Column("sample_count", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column("updated_ts", sa.BigInteger, nullable=False),
    # Build, lineage, system time — see `presence_stays`.
    sa.Column("build_id", sa.BigInteger, nullable=False),
    sa.Column("build_lineage", pg.JSONB, nullable=False),
    recorded_at(),
)

# Keep individual journeys distinct from recurring corridors and their speed summaries.
PRESENCE_TRIPS = sa.Table(
    "presence_trips",
    METADATA,
    sa.Column("id", sa.Integer, sa.Identity(always=False), primary_key=True),
    sa.Column("subject_id", sa.Text, nullable=False),
    sa.Column("person_id", sa.Text, nullable=False),
    sa.Column("circle_id", sa.Text, nullable=False),
    sa.Column("started_ts", sa.BigInteger, nullable=False),
    sa.Column("ended_ts", sa.BigInteger, nullable=False),
    sa.Column("distance_m", sa.Float, nullable=False),
    sa.Column("avg_speed_kmh", sa.Float, nullable=False),
    sa.Column("fix_count", sa.Integer, nullable=False),
    # The trip's road sequence for re-clustering against later trips; [] means no address,
    # NULL means an older row lacking a recorded sequence.
    sa.Column("sequence", pg.JSONB, nullable=True),
    # NULL marks an unclustered trip eligible for a later pass.
    sa.Column("corridor_id", sa.Integer, nullable=True),
    # Build, lineage, system time — see `presence_stays`.
    sa.Column("build_id", sa.BigInteger, nullable=False),
    sa.Column("build_lineage", pg.JSONB, nullable=False),
    recorded_at(),
)

IDX_PRESENCE_TRIPS_SUBJECT_STARTED = sa.Index(
    "idx_presence_trips_subject_started",
    PRESENCE_TRIPS.c.subject_id, sa.text("started_ts DESC"),
)

# Store a representative address sequence for matching new trips to a named corridor.
PRESENCE_CORRIDORS = sa.Table(
    "presence_corridors",
    METADATA,
    sa.Column("id", sa.Integer, sa.Identity(always=False), primary_key=True),
    sa.Column("subject_id", sa.Text, nullable=False),
    sa.Column("sequence", pg.JSONB, nullable=False),
    sa.Column("sample_count", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column("first_seen_ts", sa.BigInteger, nullable=False),
    sa.Column("last_seen_ts", sa.BigInteger, nullable=False),
    # Build, lineage, system time — see `presence_stays`.
    sa.Column("build_id", sa.BigInteger, nullable=False),
    sa.Column("build_lineage", pg.JSONB, nullable=False),
    recorded_at(),
)

IDX_PRESENCE_CORRIDORS_SUBJECT = sa.Index(
    "idx_presence_corridors_subject", PRESENCE_CORRIDORS.c.subject_id,
)

# Every reader of the presence Rollup reads one build (the current one, or the
# one a run writes), so each is scoped by `(build_id, subject_id)` first.
IDX_PRESENCE_STAYS_BUILD_SUBJECT = sa.Index(
    "idx_presence_stays_build_subject",
    PRESENCE_STAYS.c.build_id, PRESENCE_STAYS.c.subject_id, PRESENCE_STAYS.c.started_ts,
)
IDX_PRESENCE_TRIPS_BUILD_SUBJECT = sa.Index(
    "idx_presence_trips_build_subject",
    PRESENCE_TRIPS.c.build_id, PRESENCE_TRIPS.c.subject_id, PRESENCE_TRIPS.c.started_ts,
)
# Registration copies a derived place or corridor per unit and repoints its children by link.
IDX_PRESENCE_STAYS_PLACE = sa.Index("idx_presence_stays_place", PRESENCE_STAYS.c.place_id)
IDX_PRESENCE_TRIPS_CORRIDOR = sa.Index("idx_presence_trips_corridor", PRESENCE_TRIPS.c.corridor_id)
IDX_PRESENCE_DERIVED_PLACES_BUILD_SUBJECT = sa.Index(
    "idx_presence_derived_places_build_subject",
    PRESENCE_DERIVED_PLACES.c.build_id, PRESENCE_DERIVED_PLACES.c.subject_id,
)
IDX_PRESENCE_CORRIDORS_BUILD_SUBJECT = sa.Index(
    "idx_presence_corridors_build_subject",
    PRESENCE_CORRIDORS.c.build_id, PRESENCE_CORRIDORS.c.subject_id,
)

# Restore-only through `snapshot_at`. Holds the paired fix and cluster cursors.
ANALYTICS_WATERMARK = sa.Table(
    "analytics_watermark",
    METADATA,
    sa.Column("deriver_name", sa.Text, primary_key=True),
    sa.Column("subject_id", sa.Text, primary_key=True),
    sa.Column("last_fix_id", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column("last_cluster_id", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column(
        "updated_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("now()"),
    ),
)

# Persist geocoding results across restarts to avoid repeating provider calls. Keyed on the
# ~11 m rounding the in-process cache uses, so a persisted row and a cache hit agree.
GEOCODE_CACHE = sa.Table(
    "geocode_cache",
    METADATA,
    sa.Column("lat_rounded", sa.Float, primary_key=True),
    sa.Column("lng_rounded", sa.Float, primary_key=True),
    sa.Column("address", sa.Text, nullable=False),
    sa.Column(
        "resolved_at", sa.DateTime(timezone=True), nullable=False,
        server_default=sa.text("now()"),
    ),
    # Areas from the same geocode's address components.
    sa.Column("district", sa.Text, nullable=True),
    sa.Column("city", sa.Text, nullable=True),
)
