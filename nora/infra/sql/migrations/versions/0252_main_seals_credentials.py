"""Let the main process keep a sealed credential that the operator gives at the private door,
which it serves. It could open, replace and remove one, and only the public door could add one."""

from __future__ import annotations

from alembic import op

revision = "0252_main_seals_credentials"
down_revision = "0251_unit_tells_across_rooms"
branch_labels = None
depends_on = None

_OPENER = "nora_credential_opener"
#: As the public door has them: what is added is always a candidate.
_RIGHTS = (
    ("EXECUTE", "FUNCTION nora_ask_connection(text, text, text, jsonb)"),
    ("INSERT (service, operation_id)", "connection"),
    ("INSERT (service, name, sealed_value, sealed_data_key, master_key_id, operation_id)",
     "credential"),
)


def upgrade() -> None:
    for right, thing in _RIGHTS:
        op.execute(f"GRANT {right} ON {thing} TO {_OPENER}")


def downgrade() -> None:
    for right, thing in _RIGHTS:
        op.execute(f"REVOKE {right} ON {thing} FROM {_OPENER}")
