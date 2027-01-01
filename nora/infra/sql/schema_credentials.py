"""What an instance is connected to, and the credentials it is known by, sealed
(docs/design/system/connections.md)."""

from __future__ import annotations

import sqlalchemy as sa

from nora.domain.credentials import CREDENTIAL_ACTS, CREDENTIAL_FAILURES, CREDENTIAL_STATES
from nora.infra.sql.metadata import METADATA

__all__ = ["CONNECTION", "CREDENTIAL", "CREDENTIAL_EVENT", "HOST_CONNECTION"]


def _one_of(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{value}'" for value in values) + ")"


CONNECTION = sa.Table(
    "connection", METADATA,
    sa.Column("service", sa.Text, primary_key=True),
    # Empty until the service said whose account it is, which the main process alone writes.
    sa.Column("account_key", sa.Text),
    sa.Column("wanted", sa.Text, nullable=False, server_default="on"),
    # What changed it last. Whoever asks for a change names the one they saw.
    sa.Column("operation_id", sa.Text, nullable=False),
    # What people know that account by, in the service's own words.
    sa.Column("account_name", sa.Text),
    sa.ForeignKeyConstraint(["operation_id"], ["managed_operation.operation_id"],
                            name="connection_operation_fkey"),
    sa.CheckConstraint("btrim(service) <> ''", name="connection_service_check"),
    sa.CheckConstraint("btrim(account_key) <> ''", name="connection_account_check"),
    sa.CheckConstraint("wanted IN ('on', 'paused')", name="connection_wanted_check"),
)

# The services whose credential stands in the host's files or with its bridge, as the main process
# finds them: the public door cannot see those. Of an account that a phone links here the row stays
# once it is gone, so that no other takes its place as if it were the first.
HOST_CONNECTION = sa.Table(
    "host_connection", METADATA,
    sa.Column("service", sa.Text, primary_key=True),
    sa.Column("account_name", sa.Text),
    # By the platform's own id, and since when it is known.
    sa.Column("account_key", sa.Text),
    sa.Column("linked_at", sa.DateTime(timezone=True)),
    sa.Column("here", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.CheckConstraint("btrim(service) <> ''", name="host_connection_service_check"),
    sa.CheckConstraint("btrim(account_key) <> ''", name="host_connection_account_check"),
    sa.CheckConstraint("here OR account_key IS NOT NULL", name="host_connection_here_check"),
)

CREDENTIAL = sa.Table(
    "credential", METADATA,
    sa.Column("service", sa.Text, primary_key=True),
    sa.Column("name", sa.Text, primary_key=True),
    # Whoever adds one may not name it, so what is added is always a candidate.
    sa.Column("state", sa.Text, primary_key=True, server_default="candidate"),
    sa.Column("sealed_value", sa.LargeBinary, nullable=False),
    sa.Column("sealed_data_key", sa.LargeBinary, nullable=False),
    sa.Column("master_key_id", sa.Text, nullable=False),
    # The operation that gave the value, and so its version: the seal is bound to it.
    sa.Column("operation_id", sa.Text, nullable=False),
    sa.ForeignKeyConstraint(["service"], ["connection.service"],
                            name="credential_connection_fkey"),
    sa.ForeignKeyConstraint(["operation_id"], ["managed_operation.operation_id"],
                            name="credential_operation_fkey"),
    # A version stands once in its place, so what is done to a candidate never meets the one in use.
    sa.UniqueConstraint("service", "name", "operation_id", name="credential_version_key"),
    sa.CheckConstraint("btrim(name) <> ''", name="credential_name_check"),
    sa.CheckConstraint(_one_of("state", CREDENTIAL_STATES), name="credential_state_check"),
)

# One row for each thing done to a credential, added and never changed. `recorded_at` and
# `written_by` are the database's own word: no running process may name them.
CREDENTIAL_EVENT = sa.Table(
    "credential_event", METADATA,
    sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
    sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("clock_timestamp()")),
    sa.Column("written_by", sa.Text, nullable=False, server_default=sa.text("SESSION_USER")),
    sa.Column("service", sa.Text, nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("version", sa.Text, nullable=False),
    sa.Column("act", sa.Text, nullable=False),
    sa.Column("person_id", sa.Text),
    sa.Column("process", sa.Text),
    # Empty where it was done; else why not.
    sa.Column("failure", sa.Text),
    sa.CheckConstraint(_one_of("act", CREDENTIAL_ACTS), name="credential_event_act_check"),
    sa.CheckConstraint("num_nonnulls(person_id, process) = 1", name="credential_event_who_check"),
    sa.CheckConstraint(_one_of("failure", CREDENTIAL_FAILURES),
                       name="credential_event_failure_check"),
)
sa.Index("idx_credential_event_place", CREDENTIAL_EVENT.c.service, CREDENTIAL_EVENT.c.name,
         CREDENTIAL_EVENT.c.id)
