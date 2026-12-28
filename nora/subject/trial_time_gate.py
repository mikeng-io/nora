"""Catalog-driven evidence gate for a rewound eval database."""

from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from hashlib import sha256

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.history import APPEND_ONLY, HISTORY_TABLES
from nora.infra.sql.snapshot_at import copied_tables
from nora.memory import AGGREGATE_FAMILIES, ITEM_SOURCES
from nora.subject.eval_evidence import EvidenceError

# Future dates in these fields were already knowable at the time of writing.
_FUTURE_DATES = {
    "artifacts": {"expires_at"},  # Published expiry.
    "bridge_work": {"due_at", "leased_until"},  # Scheduled work and lease expiry.
    "claim": {"window_end"},  # End of the claim's evidence window.
    "cognition_self_wake": {"at_ms"},  # Scheduled wake.
    "computer_tasks": {"deadline_at"},  # Requested task deadline.
    "event_revision": {"when", "end"},  # Scheduled event.
    "events": {"when", "end"},  # Scheduled event.
    "extraction": {"due_at"},  # Retry schedule.
    "fetched_pages": {"expires_at"},  # Cache expiry.
    "graph_stimulus": {"eligible_at"},  # Eligibility schedule.
    "intention": {"deadline", "review_time"},  # Planned deadline and review.
    "legacy_memory_work_item": {"due_at"},  # Work schedule.
    "lesson_revision": {"relearn_after"},  # Scheduled reconsideration.
    "note": {"revisit_at"},  # Scheduled revisit.
    "otp_challenge": {"expires_at"},  # Issued expiry.
    "profile_line": {"valid_until", "prediction_window_end"},  # Declared validity.
    "reminders": {"due_at", "due_tick", "recurrence_until", "series_anchor_at"},  # Schedule.
    "social_item": {"expires_at"},  # Platform expiry.
    "standing_commitment": {"due_at"},  # Agreed deadline.
    "standing_commitment_revision": {"due_at"},  # Agreed deadline.
    "stimulus": {"due_ms", "due_tick"},  # Scheduled stimulus.
}
# These clocks date current privacy authority or derived machinery whose
# membership/content is tied to the rewound sources in sandbox_trial.
_MAINTENANCE_CLOCKS = {
    "graph_aggregate_revocation": {"revoked_at"},  # Current deny overlay.
    "graph_replay_ready_state": {"as_of"},  # Projection build time.
    "graph_search": {"embedded_at"},  # Adopted vector for identical source text.
    "stimulus_pending": {"recorded_at"},  # Rebuilt from trimmed wakes and stimuli.
}
# Declared validity can extend beyond a recorded assertion in these stores.
_VALIDITY = (
    ITEM_SOURCES.keys() | AGGREGATE_FAMILIES.keys()
    | {"claim", "edge", "entity", "intention", "graph_search", "fact", "legacy_relation",
       "profile_line"}
)
_CLOCKLESS = {
    "alembic_version",  # Migration bookkeeping.
    "graph_claim_revocation", "graph_media_revocation", "graph_restore_revocation",  # Deny keys.
    "graph_media_revocation_candidates",  # Derived candidate deny keys.
    "graph_replay_receipt_input",  # Membership of a timestamped receipt.
    "resource_channel_observation",  # Existence and updates from row history.
    "setting",  # The same.
    # The registry's tables: likewise.
    "resource", "unit", "space", "room", "platform_address", "tool_permit",
    "resource_tree",  # A view of three of them.
    "first_account_door",  # A view of the operation journal, for the bridges alone.
    "managed_link_request", "legacy_relation_evidence",  # Existence from row history.
    "bridge_event_alias", "fact_premise", "note_entity",  # Excluded from the snapshot.
    "connection", "credential", "host_connection",  # Likewise: a sandbox connects nothing.
    "audit_log_target", "audit_log_count", "audit_log_usage",  # Likewise, with their entry.
}
# Numeric durations and counters whose names resemble epoch milliseconds.
_NOT_CLOCKS = {
    ("audit_log", "duration_ms"),
    ("model_call", "duration_ms"),
    ("presence_occupancy", "dwell_ms"),
    ("presence_place_rhythm", "duration_median_ms"),
    ("presence_place_rhythm", "duration_mad_ms"),
    ("rollup_daybook", "home_ms"), ("rollup_daybook", "stay_ms"),
    ("rollup_daybook", "colocation_ms"), ("social_poll", "latency_ms"),
}
# Legacy clocks stored in text rather than a timestamp type.
_TEXT_CLOCKS = {
    ("messages", "created_at"), ("message_delete", "created_at"),
    ("message_reaction", "created_at"),
}
# Clocks that establish existence when there is no trusted birth image.
# Other observed clocks may change in place, so they can only force a revert.
_CREATION_CLOCKS = {
    "pending_pass_stimulus": {"eligible_at"},
    "extraction_attempt": {"started_at"},
    "extraction_claim": {"built_at"},
    "extraction_queue": {"queued_at"},
    "graph_stimulus_claim": {"claimed"},
    "legacy_graph_arrival": {"queued_at"},
    "media_objects": {"created_at_ms"},
    "message_delete": {"ts", "created_at"},
    "message_reaction": {"ts", "created_at"},
    "messages": {"ts", "created_at"},
    "music_queue": {"added_at"},
    "platform_observation": {"recorded_at"},
    "presence_fixes": {"ts", "recorded_at"},
    "registry": {"registered_at"},
    "row_history": {"recorded_at"},
    "standing_commitment": {"made_at"},
    "standing_decision": {"opened_at"},
    "standing_thread": {"opened_at"},
    "version_announcements": {"announced_at"},
}
# The source writers date these observations or derived versions when recorded.
# Use that clock as birth evidence only when earlier birth history is missing.
_BIRTH_FALLBACK_CLOCKS = {
    "graph_exchange": "asserted_at",
    "presence_corridors": "recorded_at",
    "presence_derived_places": "recorded_at",
    "presence_occupancy": "recorded_at",
    "presence_place_rhythm": "recorded_at",
    "presence_places": "updated_ms",  # The wire observation is the only source clock.
    "presence_stays": "recorded_at",
    "presence_trips": "recorded_at",
    "social_item": "recorded_at",
    "social_item_count": "recorded_at",
    "social_item_state": "recorded_at",
    "social_poll": "recorded_at",
}
_CATALOG = sa.text("""
    SELECT c.table_schema, c.table_name, c.column_name, c.data_type
      FROM information_schema.columns c
      JOIN information_schema.tables t USING (table_schema, table_name)
     WHERE t.table_type = 'BASE TABLE'
       AND c.table_schema NOT IN ('pg_catalog', 'information_schema')
       AND c.table_schema NOT LIKE 'pg_temp_%'
     ORDER BY c.table_schema, c.table_name, c.ordinal_position
""")


@dataclass(frozen=True)
class Clock:
    expression: str
    parameter: str
    guard: str = ""
    indexed_expression: str | None = None
    name: str = ""

    def bounds(self, *, indexed: bool = False, bounded: bool = False) -> str:
        expr = (self.indexed_expression or self.expression) if indexed else self.expression
        if self.parameter == "naive":
            lower = "(CAST(:at AS timestamptz) AT TIME ZONE 'UTC')"
            upper = "(CAST(:through_at AS timestamptz) AT TIME ZONE 'UTC')"
        else:
            lower, upper = f":{self.parameter}", f":through_{self.parameter}"
        conditions = [f"{expr} > {lower}"]
        if bounded:
            conditions.append(f"{expr} <= {upper}")
        if self.guard:
            conditions.append(self.guard)
        return "(" + " AND ".join(conditions) + ")"


def _clock(schema: str, table: str, name: str, column: str, kind: str) -> Clock | None:
    if schema == "public":
        if name in _FUTURE_DATES.get(table, ()) or name in _MAINTENANCE_CLOCKS.get(table, ()):
            return None
        if table in _VALIDITY and name in {
            "valid_from", "valid_to", "valid_from_ms", "valid_to_ms",
        }:
            return None
        if (table, name) in _NOT_CLOCKS:
            return None
        if (table, name) in _TEXT_CLOCKS:
            return Clock(f"CAST({column} AS timestamptz)", "at",
                         indexed_expression=f"public.nora_e6_rewind_timestamp({column})")
        if (name == "asserted_at" and name != APPEND_ONLY.get(table)
                and table in ITEM_SOURCES.keys() | AGGREGATE_FAMILIES.keys()):
            # Before registration the default graph clock dates no assertion.
            return Clock(column, "at", "graph_id IS NOT NULL")
        if table == "registry" and name == "registered_at":
            # Physical registration performed after the template cut for backfilled
            # sources. A future historical registration and every other kind is gated.
            return Clock(
                column, "at", f"({column} <= :template_cut OR kind NOT IN ('item', 'aggregate') "
                "OR table_name IS NULL OR NOT table_name = "
                "ANY(CAST(:registered_sources AS text[])))",
            )
    if kind in {"timestamp without time zone", "date"}:
        return Clock(column, "naive")
    if kind == "timestamp with time zone":
        return Clock(column, "at")
    if kind in {"bigint", "integer", "smallint", "numeric"} and (
        name in {"ts", "as_of", "prediction_window_end"} or name.endswith(
            ("_ms", "_at", "_before", "_after", "_since", "_until", "_ts", "_tick"),
        )
    ):
        return Clock(column, "before_ms")
    return None


@dataclass
class ClockChecks:
    creation: list[Clock] = field(default_factory=list)
    updates: list[Clock] = field(default_factory=list)
    fallback_birth: Clock | None = None

    def observed_sql(self, *, indexed: bool = False, bounded: bool = False) -> str:
        return " OR ".join(
            check.bounds(indexed=indexed, bounded=bounded)
            for check in (*self.creation, *self.updates)
        )

    def creation_sql(self, *, indexed: bool = False, bounded: bool = False) -> str:
        checks = [*self.creation]
        if self.fallback_birth is not None:
            checks.append(self.fallback_birth)
        return " OR ".join(check.bounds(indexed=indexed, bounded=bounded) for check in checks)

    def update_only(self, *, indexed: bool = False, bounded: bool = False) -> str:
        updates = " OR ".join(
            check.bounds(indexed=indexed, bounded=bounded) for check in self.updates
        )
        creation = self.creation_sql(indexed=indexed)
        return f"({updates}) AND ({creation}) IS NOT TRUE" if creation else updates


def _missing_birth(table: str) -> str:
    # HISTORY_TABLES shares the recorder's JSON key shape, including nullable placement keys.
    fields = ", ".join(f"""'{key}', "{table}"."{key}" """ for key in HISTORY_TABLES[table])
    return (
        "NOT EXISTS (SELECT 1 FROM public.row_history h "  # noqa: S608 -- static history names
        f"WHERE h.table_name = '{table}' AND h.row_key = jsonb_build_object({fields}) "
        "AND h.recorded_at <= :at AND h.op IN ('insert', 'backfill'))"
    )


async def future_predicates(conn: AsyncConnection) -> dict[tuple[str, str], ClockChecks]:
    """Discover the temporal checks shared by trimming and verification."""
    predicates: dict[tuple[str, str], ClockChecks] = defaultdict(ClockChecks)
    quote = conn.dialect.identifier_preparer.quote_identifier
    for schema, table, name, kind in await conn.execute(_CATALOG):
        checks = predicates[schema, table]
        predicate = _clock(schema, table, name, quote(name), kind)
        if predicate is None:
            continue
        predicate = replace(predicate, name=name)
        if schema == "public" and name == _BIRTH_FALLBACK_CLOCKS.get(table):
            checks.fallback_birth = replace(predicate, guard=_missing_birth(table))
        creation = schema == "public" and (
            name == "created_at" or name == APPEND_ONLY.get(table)
            or name in _CREATION_CLOCKS.get(table, ())
        )
        if (schema, table, name) == ("public", "edge", "asserted_at"):
            computed_record_link = (
                "basis = 'computed' AND (writer = 'SqlExchanges' "
                "OR (writer = 'SqlCognitiveGraph' AND type = 'about'))"
            )
            checks.creation.append(replace(predicate, guard=computed_record_link))
            predicate = replace(predicate, guard=f"NOT ({computed_record_link})")
        (checks.creation if creation else checks.updates).append(predicate)
    if ("public", "row_history") not in predicates:
        raise EvidenceError("trial cut gate: SQL catalog is missing row_history")
    return dict(predicates)


def cut_parameters(
    at: datetime, before_ms: int, template_cut: datetime,
) -> dict[str, object]:
    return {"at": at, "before_ms": before_ms, "template_cut": template_cut,
            "registered_sources": sorted(ITEM_SOURCES.keys() | AGGREGATE_FAMILIES.keys())}


async def prepare_rewind_indexes(conn: AsyncConnection) -> None:
    """Index the clock ranges once on a disposable registered root."""
    await conn.execute(sa.text("""
        CREATE OR REPLACE FUNCTION public.nora_e6_rewind_timestamp(value text)
        RETURNS timestamptz LANGUAGE sql IMMUTABLE STRICT
        SET TimeZone TO 'UTC' SET DateStyle TO 'ISO, YMD'
        AS $$ SELECT value::timestamptz $$
    """))
    clocks = await future_predicates(conn)
    quote = conn.dialect.identifier_preparer.quote_identifier
    for table in (*copied_tables(), "row_history", "graph_search"):
        checks = clocks["public", table]
        expressions = {clock.indexed_expression or clock.expression
                       for clock in (*checks.creation, *checks.updates)}
        for expr in sorted(expressions):
            digest = sha256(f"{table}:{expr}".encode()).hexdigest()[:20]
            await conn.execute(sa.text(
                f"CREATE INDEX IF NOT EXISTS nora_e6_cut_{digest} "
                f"ON public.{quote(table)} (({expr})) WHERE ({expr}) IS NOT NULL"
            ))
    await conn.execute(sa.text("""
        CREATE INDEX IF NOT EXISTS nora_e6_cut_message_history ON public.row_history
            ((CAST(image->>'ts' AS bigint))) WHERE table_name = 'messages'
    """))


def end_parameters(through: datetime) -> dict[str, datetime | int]:
    return {"through_at": through, "through_before_ms": (
        through - datetime(1970, 1, 1, tzinfo=UTC)
    ) // datetime.resolution // 1000}


async def _future_columns(
    conn: AsyncConnection, relation: str, checks: ClockChecks, params: dict[str, object],
    table: str, future: dict[str, int], unreverted: dict[str, int],
) -> None:
    clocks = (*checks.creation, *checks.updates)
    updates = checks.update_only()
    predicates = [clock.bounds() for clock in clocks]
    predicates.extend(f"({clock.bounds()}) AND ({updates})" for clock in checks.updates)
    counts = ", ".join(f"count(*) FILTER (WHERE {condition})" for condition in predicates)
    row = (await conn.execute(sa.text(
        f"SELECT {counts} FROM {relation} WHERE {checks.observed_sql()}"  # noqa: S608
    ), params)).one()
    for clock, count in zip(clocks, row[:len(clocks)], strict=True):
        if count:
            future[f"{table}.{clock.name}"] = count
    for clock, count in zip(checks.updates, row[len(clocks):], strict=True):
        if count:
            unreverted[f"{table}.{clock.name}"] = count


async def future_rows(
    conn: AsyncConnection, at: datetime, before_ms: int, template_cut: datetime,
    *, columns: tuple[dict[str, int], dict[str, int]] | None = None,
) -> tuple[dict[str, int], dict[str, int]]:
    """Count future rows and surviving future updates by table."""
    predicates = await future_predicates(conn)
    quote = conn.dialect.identifier_preparer.quote_identifier
    counts: dict[str, int] = {}
    unreverted: dict[str, int] = {}
    params = cut_parameters(at, before_ms, template_cut)
    for (schema, table), checks in predicates.items():
        label = table if schema == "public" else f"{schema}.{table}"
        observed = checks.observed_sql()
        if not observed:
            if schema != "public" or (
                table not in _CLOCKLESS and table not in _MAINTENANCE_CLOCKS
            ):
                raise EvidenceError(f"trial cut gate: unclassified clocks in {label}")
            continue
        update_count = f"count(*) FILTER (WHERE {checks.update_only()})" if checks.updates else "0"
        relation = f"{quote(schema)}.{quote(table)}"
        count, updates = (await conn.execute(sa.text(
            f"SELECT count(*), {update_count} FROM {relation} "  # noqa: S608
            f"WHERE {observed}"
        ), params)).one()
        counts[label] = int(count)
        if updates:
            unreverted[label] = int(updates)
        if count and columns is not None:
            await _future_columns(conn, relation, checks, params, label, *columns)
    return counts, unreverted
