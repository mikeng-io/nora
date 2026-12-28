"""The audit log as tables (`docs/design/obs/audit-log.md`): an entry for each thing that happened,
and beside it what it was done to, how many of what, and what a model used. Which run of which
process an entry goes on in says who may close it."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.infra.sql.metadata import METADATA, generated_id


def _id() -> sa.Column[UUID]:
    return sa.Column("id", pg.UUID(as_uuid=True), primary_key=True, server_default=generated_id())


def _time_of_id(name: str) -> sa.Column[Any]:
    return sa.Column(name, sa.DateTime(timezone=True),
                     sa.Computed("uuid_extract_timestamp(id)", persisted=False))


def _key(
    table: str, column: str, to: str, on_delete: str | None = None, **more: Any,
) -> sa.Column[Any]:
    return sa.Column(
        column, pg.UUID(as_uuid=True),
        sa.ForeignKey(f"{to}.id", name=f"{table}_{column.removesuffix('_id')}_fkey",
                      ondelete=on_delete), **more)


# One run of one process, from its start to its stop; OpenTelemetry's service.instance.id.
SERVICE_INSTANCE = sa.Table(
    "service_instance", METADATA,
    _id(),
    _time_of_id("started_at"),
    sa.Column("service", sa.Text, nullable=False),
    sa.Column("version", sa.Text, nullable=False),
    # Renewed while it runs.
    sa.Column("last_sign_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    # It stopped in order. Empty where it died.
    sa.Column("ended_at", sa.DateTime(timezone=True)),
    # Only this login may say that it ended.
    sa.Column("written_by", sa.Text, nullable=False, server_default=sa.text("SESSION_USER")),
    sa.CheckConstraint("service ~ '^[a-z][a-z0-9_-]*$'", name="ck_service_instance_service"),
    sa.CheckConstraint("version ~ '^[A-Za-z0-9._+-]+$'", name="ck_service_instance_version"),
)
sa.Index("service_instance_service", SERVICE_INSTANCE.c.service, SERVICE_INSTANCE.c.id.desc())

# An id begins with its time, so ids are in the order of time and a month is a range of them.
AUDIT_LOG = sa.Table(
    "audit_log", METADATA,
    _id(),
    _time_of_id("began_at"),
    sa.Column("ended_at", sa.DateTime(timezone=True)),
    # By the clock of the process that did it, never counted from the two times. Empty where
    # nobody measured it, as when another closed the entry.
    sa.Column("duration_ms", sa.BigInteger),
    sa.Column("kind", sa.Text, nullable=False),
    # Empty while it goes on. unknown: it may have happened.
    sa.Column("status", sa.Text),
    # Why, in one declared word.
    sa.Column("status_code", sa.Text),
    # The name of an error, never its message.
    sa.Column("error_type", sa.Text),
    sa.Column("cause", sa.Text),
    sa.Column("actor", sa.Text, nullable=False),
    _key("audit_log", "person_id", "managed_person", "SET NULL"),
    _key("audit_log", "service_instance_id", "service_instance", nullable=False),
    # Of a room: the unit it is in at this moment, which a trigger fills in.
    _key("audit_log", "unit_id", "unit"),
    _key("audit_log", "room_id", "room", "SET NULL"),
    # It belongs to a unit that is no row here yet, so nothing says which.
    sa.Column("unplaced", sa.Boolean, nullable=False, server_default=sa.false()),
    _key("audit_log", "parent_id", "audit_log", "SET NULL"),
    _key("audit_log", "taken_up_by_id", "audit_log", "SET NULL"),
    # What her memory knows the pass by. No key: that outlives the entry.
    sa.Column("pass_id", sa.Text),
    sa.Column("trace_id", sa.Text),
    sa.Column("span_id", sa.Text),
    # The login, which nobody has the right to name.
    sa.Column("written_by", sa.Text, nullable=False, server_default=sa.text("SESSION_USER")),
    sa.CheckConstraint("uuid_extract_version(id) = 7", name="ck_audit_log_id"),
    sa.CheckConstraint("duration_ms >= 0", name="ck_audit_log_duration"),
    sa.CheckConstraint(r"kind ~ '^[a-z_]+(\.[a-z_]+)+$'", name="ck_audit_log_kind"),
    sa.CheckConstraint("status IN ('success', 'failure', 'unknown')", name="ck_audit_log_status"),
    sa.CheckConstraint("status_code ~ '^[a-z_]+$'", name="ck_audit_log_status_code"),
    sa.CheckConstraint("error_type ~ '^[A-Za-z0-9_.]{1,120}$'", name="ck_audit_log_error_type"),
    sa.CheckConstraint("cause ~ '^[a-z_]+$'", name="ck_audit_log_cause"),
    sa.CheckConstraint("actor IN ('nora', 'person', 'service', 'host', 'unknown')",
                       name="ck_audit_log_actor"),
    sa.CheckConstraint("trace_id ~ '^[0-9a-f]{32}$' AND trace_id !~ '^0+$'",
                       name="ck_audit_log_trace"),
    sa.CheckConstraint("span_id ~ '^[0-9a-f]{16}$' AND span_id !~ '^0+$'",
                       name="ck_audit_log_span"),
    sa.CheckConstraint("(ended_at IS NULL) = (status IS NULL)", name="ck_audit_log_ended"),
    sa.CheckConstraint("ended_at >= uuid_extract_timestamp(id)", name="ck_audit_log_order"),
    sa.CheckConstraint("status IS NOT NULL OR num_nonnulls(duration_ms, status_code) = 0",
                       name="ck_audit_log_goes_on"),
    sa.CheckConstraint("error_type IS NULL OR status IS NOT NULL AND status <> 'success'",
                       name="ck_audit_log_error"),
    sa.CheckConstraint("person_id IS NULL OR actor = 'person'", name="ck_audit_log_person"),
    sa.CheckConstraint("room_id IS NULL OR unit_id IS NOT NULL", name="ck_audit_log_room"),
    sa.CheckConstraint("NOT unplaced OR unit_id IS NULL", name="ck_audit_log_unplaced"),
    sa.CheckConstraint("(trace_id IS NULL) = (span_id IS NULL)", name="ck_audit_log_trace_span"),
    # What she did without a unit she did in a private room: what a model used stays, and nothing
    # that leads there.
    sa.CheckConstraint(
        "actor <> 'nora' OR unit_id IS NOT NULL OR unplaced OR kind = 'model.call' "
        "AND num_nonnulls(parent_id, taken_up_by_id, pass_id, trace_id, cause) = 0",
        name="ck_audit_log_private"),
)
_A = AUDIT_LOG.c
sa.Index("audit_log_unit", _A.unit_id, _A.id.desc())
sa.Index("audit_log_kind", _A.kind, _A.id.desc())
sa.Index("audit_log_person", _A.person_id, _A.id.desc(),
         postgresql_where=sa.text("person_id IS NOT NULL"))
sa.Index("audit_log_parent", _A.parent_id, postgresql_where=sa.text("parent_id IS NOT NULL"))
sa.Index("audit_log_taken", _A.taken_up_by_id,
         postgresql_where=sa.text("taken_up_by_id IS NOT NULL"))
sa.Index("audit_log_pass", _A.pass_id, postgresql_where=sa.text("pass_id IS NOT NULL"))
sa.Index("audit_log_status", _A.status, _A.id.desc(),
         postgresql_where=sa.text("status <> 'success'"))
# What a run left open when it ended or died.
sa.Index("audit_log_open", _A.service_instance_id, postgresql_where=sa.text("status IS NULL"))


def _entry(table: str) -> sa.Column[Any]:
    return _key(table, "entry_id", "audit_log", "CASCADE", primary_key=True)


# What it was done to: none, one or many.
AUDIT_LOG_TARGET = sa.Table(
    "audit_log_target", METADATA,
    _entry("audit_log_target"),
    sa.Column("position", sa.SmallInteger, primary_key=True),
    sa.Column("role", sa.Text, nullable=False, server_default="target"),
    sa.Column("type", sa.Text, nullable=False),
    _key("audit_log_target", "resource_id", "resource"),
    _key("audit_log_target", "person_id", "managed_person", "SET NULL"),
    # A thing of another area. No key: the entry outlives it.
    sa.Column("object_id", pg.UUID(as_uuid=True)),
    # A word that a release or a tool server declares, never what somebody typed.
    sa.Column("name", sa.Text),
    sa.CheckConstraint("position > 0", name="ck_audit_log_target_position"),
    sa.CheckConstraint("role IN ('target', 'affected', 'related')",
                       name="ck_audit_log_target_role"),
    sa.CheckConstraint("type ~ '^[a-z_]+$'", name="ck_audit_log_target_type"),
    sa.CheckConstraint("name ~ '^[A-Za-z][A-Za-z0-9_.-]{0,99}$'", name="ck_audit_log_target_name"),
    sa.CheckConstraint("num_nonnulls(resource_id, person_id, object_id, name) <= 1",
                       name="ck_audit_log_target_one"),
    sa.CheckConstraint(
        "resource_id IS NULL OR type IN ('instance', 'unit', 'space', 'room')",
        name="ck_audit_log_target_resource"),
    sa.CheckConstraint("person_id IS NULL OR type = 'person'", name="ck_audit_log_target_person"),
)
_T = AUDIT_LOG_TARGET.c
for _name, _columns in {
    "resource": (_T.resource_id,), "person": (_T.person_id,), "object": (_T.object_id,),
    "name": (_T.type, _T.name),
}.items():
    sa.Index(f"audit_log_target_{_name}", *_columns, _T.entry_id.desc(),
             postgresql_where=_columns[-1].is_not(None))

# How many of what. No row: nobody counted it. Zero: counted, and there was none.
AUDIT_LOG_COUNT = sa.Table(
    "audit_log_count", METADATA,
    _entry("audit_log_count"),
    sa.Column("part", sa.Text, primary_key=True),
    sa.Column("sort", sa.Text, primary_key=True),
    sa.Column("n", sa.BigInteger, nullable=False),
    sa.CheckConstraint("part IN ('woke', 'saw', 'came', 'size')", name="ck_audit_log_count_part"),
    sa.CheckConstraint("sort ~ '^[a-z_]+$'", name="ck_audit_log_count_sort"),
    sa.CheckConstraint("n >= 0", name="ck_audit_log_count_n"),
)

# What a model call used. A count that the provider did not tell is empty, never zero.
AUDIT_LOG_USAGE = sa.Table(
    "audit_log_usage", METADATA,
    _entry("audit_log_usage"),
    sa.Column("job", sa.Text, nullable=False),
    sa.Column("model", sa.Text, nullable=False),
    # The one that answered, by the provider's own word.
    sa.Column("served_model", sa.Text),
    # Whose model it is, where that is known.
    sa.Column("provider", sa.Text),
    # The cached and the written ones are among the input.
    sa.Column("input_tokens", sa.BigInteger),
    sa.Column("cached_tokens", sa.BigInteger),
    sa.Column("cache_write_tokens", sa.BigInteger),
    sa.Column("output_tokens", sa.BigInteger),
    sa.CheckConstraint("input_tokens >= 0", name="ck_audit_log_usage_input"),
    sa.CheckConstraint("cached_tokens >= 0", name="ck_audit_log_usage_cached"),
    sa.CheckConstraint("cache_write_tokens >= 0", name="ck_audit_log_usage_cache_write"),
    sa.CheckConstraint(
        "coalesce(cached_tokens, 0) + coalesce(cache_write_tokens, 0) <= input_tokens",
        name="ck_audit_log_usage_of_input"),
    sa.CheckConstraint("output_tokens >= 0", name="ck_audit_log_usage_output"),
)
