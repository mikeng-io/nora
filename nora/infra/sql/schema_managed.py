"""Managed identity and scoped access tables (`docs/design/people/README.md`).

One canonical person across accounts and platforms; a matchable identifier
has exactly one owner, enforced by the identifier table's primary key —
Postgres, not a read-back, is what makes concurrent discovery safe.
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.infra.sql.metadata import METADATA, generated_id

MANAGED_PERSON = sa.Table(
    "managed_person", METADATA,
    sa.Column("person_id", sa.Text, primary_key=True),
    # active | suspended — the installation's global hold, kept DISTINCT
    # from a revoked binding or a room the person left.
    sa.Column("lifecycle", sa.Text, nullable=False, server_default="active"),
    # The person↔Kratos correlation. UNIQUE: one kratos identity maps to at
    # most one person, so two persons can never silently share a record.
    sa.Column("kratos_identity_id", sa.Text, unique=True),
    sa.Column("display_name", sa.Text, nullable=False, server_default=""),
    sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    # How often all of the person's client sign-ins were ended. An approval carries the count
    # it was given at, and only one that carries the present count is accepted.
    sa.Column("client_sign_ins_ended", sa.BigInteger, nullable=False, server_default="0"),
    # What a table that is made from now on names the person by.
    sa.Column("id", pg.UUID(as_uuid=True), nullable=False, server_default=generated_id()),
    sa.UniqueConstraint("id", name="managed_person_id_key"),
    sa.CheckConstraint(
        "lifecycle IN ('active','suspended')",
        name="ck_managed_person_lifecycle"),
)

MANAGED_IDENTITY_HOLD = sa.Table(
    "managed_identity_hold", METADATA,
    sa.Column("person_id", sa.Text,
              sa.ForeignKey("managed_person.person_id", ondelete="CASCADE",
                            name="managed_identity_hold_person_fkey"), primary_key=True),
    sa.Column("operation_id", sa.Text, primary_key=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
)

MANAGED_ACCOUNT = sa.Table(
    "managed_account", METADATA,
    sa.Column("account_id", pg.UUID(as_uuid=False), primary_key=True),
    sa.Column("person_id", sa.Text, nullable=False),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("label", sa.Text),
    # bound | revoked — a revoked binding ends resolution of its
    # identifiers while keeping the ownership record: one matchable
    # identifier names one account, ever.
    sa.Column("state", sa.Text, nullable=False, server_default="bound"),
    sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.Column("revoked_at", sa.DateTime(timezone=True)),
    sa.ForeignKeyConstraint(
        ["person_id"], ["managed_person.person_id"],
        name="managed_account_person_fkey", ondelete="RESTRICT"),
    sa.CheckConstraint(
        "state IN ('bound','revoked')",
        name="ck_managed_account_state"),
)

MANAGED_IDENTIFIER = sa.Table(
    "managed_identifier", METADATA,
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("value", sa.Text, nullable=False),
    sa.Column("account_id", pg.UUID(as_uuid=False), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    # The PRIMARY KEY IS the ownership rule: (platform, kind, value) names
    # exactly one account — a second claim is a constraint violation read
    # back as IdentifierConflictError, never a merge.
    sa.PrimaryKeyConstraint("platform", "kind", "value",
                            name="pk_managed_identifier"),
    sa.ForeignKeyConstraint(
        ["account_id"], ["managed_account.account_id"],
        name="managed_identifier_account_fkey", ondelete="RESTRICT"),
)

IDX_MANAGED_IDENTIFIER_ACCOUNT = sa.Index(
    "idx_managed_identifier_account", MANAGED_IDENTIFIER.c.account_id,
)

MANAGED_ALIAS = sa.Table(
    "managed_alias", METADATA,
    # A retired person id → the surviving canonical person, live persons
    # only: `add_alias` refuses to shadow a live row and consolidation
    # (Task 6) is what retires one — history resolves here, never rewritten.
    sa.Column("former_person_id", sa.Text, primary_key=True),
    sa.Column("person_id", sa.Text, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.ForeignKeyConstraint(
        ["person_id"], ["managed_person.person_id"],
        name="managed_alias_person_fkey", ondelete="RESTRICT"),
)

MANAGED_MEMBERSHIP = sa.Table(
    "managed_membership", METADATA,
    sa.Column("person_id", sa.Text, nullable=False),
    sa.Column("scope_kind", sa.Text, nullable=False),
    sa.Column("scope_id", sa.Text, nullable=False),
    # member | left — leaving is a state, not a delete, so the provenance
    # (which path established it) survives a rejoin.
    sa.Column("state", sa.Text, nullable=False),
    sa.Column("source", sa.Text, nullable=False),
    sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.PrimaryKeyConstraint("person_id", "scope_kind", "scope_id",
                            name="pk_managed_membership"),
    sa.ForeignKeyConstraint(
        ["person_id"], ["managed_person.person_id"],
        name="managed_membership_person_fkey", ondelete="RESTRICT"),
    sa.CheckConstraint(
        "scope_kind IN ('instance','unit','space','room')",
        name="ck_managed_membership_scope_kind"),
    sa.CheckConstraint(
        "state IN ('member','left')",
        name="ck_managed_membership_state"),
)

IDX_MANAGED_MEMBERSHIP_SCOPE = sa.Index(
    "idx_managed_membership_scope",
    MANAGED_MEMBERSHIP.c.scope_kind, MANAGED_MEMBERSHIP.c.scope_id,
)

# The live supports behind a membership row (`identity.md`): membership
# standing derives from these — a roster departure retracts only its own
# support, so an independently established membership survives it.
MANAGED_MEMBERSHIP_SUPPORT = sa.Table(
    "managed_membership_support", METADATA,
    sa.Column("person_id", sa.Text, nullable=False),
    sa.Column("scope_kind", sa.Text, nullable=False),
    sa.Column("scope_id", sa.Text, nullable=False),
    sa.Column("source", sa.Text, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.PrimaryKeyConstraint("person_id", "scope_kind", "scope_id", "source",
                            name="pk_managed_membership_support"),
    sa.ForeignKeyConstraint(
        ["person_id"], ["managed_person.person_id"],
        name="managed_membership_support_person_fkey", ondelete="RESTRICT"),
)

MANAGED_OPERATION = sa.Table(
    "managed_operation", METADATA,
    sa.Column("operation_id", sa.Text, primary_key=True),
    sa.Column("kind", sa.Text, nullable=False),
    # pending | incomplete | complete | blocked — see OperationJournalState:
    # `incomplete` means part of the effect committed and reconciliation is
    # still owed; it is never reported as `complete`.
    sa.Column("state", sa.Text, nullable=False),
    # Named store effects and their state (`pending`/`done`/`skipped`), so
    # reconciliation resumes the exact step a crash or outage left.
    sa.Column("steps", pg.JSONB, nullable=False,
              server_default=sa.text("'{}'::jsonb")),
    # The intended effect the operation_id is bound to — replay with a
    # different snapshot is a conflict, not a retry.
    sa.Column("snapshot", pg.JSONB, nullable=False,
              server_default=sa.text("'{}'::jsonb")),
    sa.Column("outcome", sa.Text, nullable=False, server_default=""),
    sa.Column("detail", sa.Text, nullable=False, server_default=""),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    # The person who asked, NULL for a service or where nobody recorded it. No foreign key: the
    # operator at the host may be nobody Nora knows.
    sa.Column("actor", sa.Text, nullable=True),
    # What a table that is made from now on names the operation by.
    sa.Column("id", pg.UUID(as_uuid=True), nullable=False, server_default=generated_id()),
    sa.UniqueConstraint("id", name="managed_operation_id_key"),
    sa.CheckConstraint(
        "state IN ('pending','incomplete','complete','blocked')",
        name="ck_managed_operation_state"),
)

IDX_MANAGED_OPERATION_STATE = sa.Index(
    "idx_managed_operation_state", MANAGED_OPERATION.c.state,
)
IDX_MANAGED_OPERATION_CLAIMS = sa.Index(
    "idx_managed_operation_claims", MANAGED_OPERATION.c.created_at,
    postgresql_where=MANAGED_OPERATION.c.kind == sa.literal_column("'claim_first_account'"),
)

ACCESS_STATEMENT = sa.Table(
    "access_statement", METADATA,
    # One row per statement and source. `subject_id` is NULL for *anyone*.
    sa.Column("subject_id", sa.Text, nullable=True),
    sa.Column("action", sa.Text, nullable=False),
    sa.Column("resource_kind", sa.Text, nullable=False),
    sa.Column("resource_key", sa.Text, nullable=False),
    sa.Column("effect", sa.Text, nullable=False),
    sa.Column("source", sa.Text, nullable=False),
    sa.Column("operation_id", sa.Text, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.Column("id", pg.UUID(as_uuid=True), primary_key=True, server_default=generated_id()),
    sa.UniqueConstraint(
        "subject_id", "action", "resource_kind", "resource_key", "effect", "source",
        name="uq_access_statement",
        postgresql_nulls_not_distinct=True,
    ),
    sa.CheckConstraint(
        "action IN ('speak','view','direct','manage_members','manage_grants','manage_rooms',"
        "'manage_settings','manage_credentials','delegate')",
        name="ck_access_statement_action"),
    sa.CheckConstraint(
        "resource_kind IN ('instance','unit','space','group_room')",
        name="ck_access_statement_resource_kind"),
    sa.CheckConstraint(
        "effect IN ('allow','deny')",
        name="ck_access_statement_effect"),
    sa.CheckConstraint(
        "subject_id IS NOT NULL OR (effect = 'allow' AND action IN ('speak','view'))",
        name="ck_access_statement_anyone"),
    sa.CheckConstraint(
        "action <> 'direct' OR (effect = 'allow' AND resource_kind = 'unit') "
        "OR (effect = 'deny' AND resource_kind IN ('unit','instance'))",
        name="ck_access_statement_direct_resource"),
    sa.CheckConstraint(
        "action NOT IN ('manage_settings','manage_credentials') OR resource_kind = 'instance'",
        name="ck_access_statement_instance_action"),
    sa.CheckConstraint(
        "subject_id IS NULL OR (length(btrim(subject_id)) > 0 AND subject_id = btrim(subject_id))",
        name="ck_access_statement_subject_id"),
    sa.CheckConstraint(
        "length(btrim(resource_key)) > 0 AND resource_key = btrim(resource_key)",
        name="ck_access_statement_resource_key"),
    sa.CheckConstraint(
        "length(btrim(source)) > 0",
        name="ck_access_statement_source"),
    sa.CheckConstraint(
        "length(btrim(operation_id)) > 0",
        name="ck_access_statement_operation_id"),
)

MANAGED_AUTHORITY_BLOCK = sa.Table(
    "managed_authority_block", METADATA,
    # A narrowing change blocks the whole subject (`subject_id` NULL for *anyone*)
    # in the same transaction until a publish completes and clears it.
    sa.Column("subject_id", sa.Text, nullable=True),
    sa.Column("operation_id", sa.Text, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.UniqueConstraint(
        "subject_id",
        name="uq_managed_authority_block_subject",
        postgresql_nulls_not_distinct=True,
    ),
    sa.CheckConstraint(
        "subject_id IS NULL OR (length(btrim(subject_id)) > 0 AND subject_id = btrim(subject_id))",
        name="ck_managed_authority_block_subject_id"),
    sa.CheckConstraint(
        "length(btrim(operation_id)) > 0",
        name="ck_managed_authority_block_operation_id"),
)

# Pending bilateral consent is separate from published account ownership.
MANAGED_LINK_REQUEST = sa.Table(
    "managed_link_request", METADATA,
    sa.Column("request_id", sa.Text, primary_key=True),
    sa.Column("snapshot", pg.JSONB, nullable=False),
)

MANAGED_LINK_DECISION = sa.Table(
    "managed_link_decision", METADATA,
    sa.Column("operation_id", sa.Text, primary_key=True),
    sa.Column("request_id", sa.Text,
              sa.ForeignKey("managed_link_request.request_id", ondelete="RESTRICT",
                            name="managed_link_decision_request_fkey"),
              nullable=False),
    sa.Column("effect_id", sa.Text, nullable=False),
    sa.Column("evidence", pg.JSONB, nullable=False),
    sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("clock_timestamp()")),
)

IDX_MANAGED_LINK_DECISION_REQUEST = sa.Index(
    "idx_managed_link_decision_request", MANAGED_LINK_DECISION.c.request_id,
)

# The private challenge each side was sent. Raw nonces live ONLY here —
# the request snapshot and decision evidence carry digests — and reads are
# single-side, so one holder's challenge can never reach the other.
MANAGED_LINK_DELIVERY = sa.Table(
    "managed_link_delivery", METADATA,
    sa.Column("request_id", sa.Text, nullable=False),
    sa.Column("side", sa.Text, nullable=False),
    sa.Column("nonce", sa.Text, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.ForeignKeyConstraint(
        ["request_id"], ["managed_link_request.request_id"],
        name="managed_link_delivery_request_fkey", ondelete="RESTRICT"),
    sa.PrimaryKeyConstraint("request_id", "side",
                            name="pk_managed_link_delivery"),
    sa.CheckConstraint(
        "side IN ('initiating','receiving')",
        name="ck_managed_link_delivery_side"),
)

# The durable per-source ordering mark: each (authenticated service,
# collection, scope) keeps the newest accepted instant plus the effect
# digest separating an exact replay from same-instant conflicting content.
MANAGED_OBSERVATION = sa.Table(
    "managed_observation", METADATA,
    sa.Column("service", sa.Text, primary_key=True),
    sa.Column("collection", sa.Text, primary_key=True),
    sa.Column("scope_kind", sa.Text, primary_key=True),
    sa.Column("scope_id", sa.Text, primary_key=True),
    sa.Column("observed_ms", sa.BigInteger, nullable=False),
    sa.Column("operation_id", sa.Text, nullable=False),
    sa.Column("effect", sa.Text, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    # How many listed identifiers name nobody; null where it was not counted, which is not zero.
    sa.Column("unnamed", sa.Integer),
    # Whose accounts it lists: a collection's id is only its platform's own.
    sa.Column("platform", sa.Text),
    sa.CheckConstraint(
        "scope_kind IN ('instance','unit','space','room')",
        name="ck_managed_observation_scope_kind"),
    sa.CheckConstraint("unnamed >= 0", name="ck_managed_observation_unnamed"),
)

# The canonical person's descriptive nickname inside ONE scope — Nora-owned
# metadata keyed by (canonical person, exact scope), `operation_id` its
# provenance; never an identifier, grant or linkage proof.
MANAGED_SCOPED_NAME = sa.Table(
    "managed_scoped_name", METADATA,
    sa.Column("person_id", sa.Text,
              sa.ForeignKey("managed_person.person_id", ondelete="CASCADE",
                            name="managed_scoped_name_person_fkey"),
              primary_key=True),
    sa.Column("scope_kind", sa.Text, primary_key=True),
    sa.Column("scope_id", sa.Text, primary_key=True),
    sa.Column("nickname", sa.Text, nullable=False),
    sa.Column("operation_id", sa.Text, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
    sa.ForeignKeyConstraint(
        ["operation_id"], ["managed_operation.operation_id"],
        name="managed_scoped_name_operation_fkey", ondelete="RESTRICT"),
    sa.CheckConstraint(
        "scope_kind IN ('instance','unit','space','room')",
        name="ck_managed_scoped_name_scope_kind"),
)


# How the agent behaves: one typed value for each declared setting that is set. No row means the
# default in code. `row_history` keeps what each was before.
SETTING = sa.Table(
    "setting", METADATA,
    sa.Column("name", sa.Text, primary_key=True),
    sa.Column("text_value", sa.Text),
    sa.Column("number_value", sa.Numeric),
    sa.Column("flag_value", sa.Boolean),
    sa.Column("operation_id", sa.Text, nullable=False),
    sa.ForeignKeyConstraint(
        ["operation_id"], ["managed_operation.operation_id"],
        name="setting_operation_fkey", ondelete="RESTRICT"),
    sa.CheckConstraint("btrim(name) <> ''", name="ck_setting_name"),
    sa.CheckConstraint(
        "num_nonnulls(text_value, number_value, flag_value) = 1", name="ck_setting_one_value"),
)

# A change of a setting that somebody asked for at the public door, which running Nora carries out
# and answers here. What was changed is in `managed_operation`; this keeps what was refused.
SETTING_REQUEST = sa.Table(
    "setting_request", METADATA,
    sa.Column("person_id", sa.Text, primary_key=True),
    sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
    sa.Column("name", sa.Text, nullable=False),
    # NULL sets it back.
    sa.Column("value", pg.JSONB(none_as_null=True)),
    # What the asker saw as set, NULL where nothing was.
    sa.Column("seen", pg.JSONB(none_as_null=True)),
    sa.Column("state", sa.Text, nullable=False, server_default="asked"),
    # Why it was refused, as `nora.infra.sql.setting_requests.Refusal` holds it.
    sa.Column("refusal", pg.JSONB(none_as_null=True)),
    sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("clock_timestamp()")),
    sa.CheckConstraint(
        "state IN ('asked','taken','complete','refused','denied','undone')",
        name="ck_setting_request_state"),
    sa.CheckConstraint(
        "(refusal IS NOT NULL) = (state = 'refused')", name="ck_setting_request_refusal"),
)

IDX_SETTING_REQUEST_OPEN = sa.Index(
    "idx_setting_request_open", SETTING_REQUEST.c.asked_at,
    postgresql_where=sa.text("state IN ('asked','taken')"),
)


# How a person chose to be drawn; what they left open is NULL. It is read only with a live
# person's record, so a merge keeps the survivor's own.
PERSON_LOOK = sa.Table(
    "person_look", METADATA,
    sa.Column("person_id", sa.Text, primary_key=True),
    sa.Column("hue", sa.Double),
    sa.Column("shape", sa.Text),
    sa.Column("eyes", sa.Text),
    sa.Column("mouth", sa.Text),
    sa.Column("chosen_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("clock_timestamp()")),
)


RESOURCE_CHANNEL_OBSERVATION = sa.Table(
    "resource_channel_observation", METADATA,
    sa.Column("guild_id", sa.Text, primary_key=True),
    sa.Column("channel_id", sa.Text, primary_key=True),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("retired", sa.Boolean, nullable=False),
    sa.Column("registered", sa.Boolean, nullable=False),
    # The category the channel stands in: '' for none, NULL when that is not known.
    sa.Column("category", sa.Text),
)

# When a server's channels were last listed whole: what makes its observations above
# current for a process that has no listing of its own.
RESOURCE_CHANNEL_LISTING = sa.Table(
    "resource_channel_listing", METADATA,
    sa.Column("guild_id", sa.Text, primary_key=True),
    sa.Column("listed_at", sa.DateTime(timezone=True), nullable=False),
)
