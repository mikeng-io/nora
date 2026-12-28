"""Let nobody but the owner of `row_history` write without leaving history.

`nora.row_history` is a setting that any login may set for itself, and a process with a login of its
own had only to set it. The snapshot and the online migrations switch it off as the owner."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0236_history_kept_from_processes"
down_revision = "0235_registry_operations"
branch_labels = None
depends_on = None

_ANYBODY = "IF current_setting('nora.row_history', true) = 'off' THEN"
# The function runs with its owner's rights, so `current_user` would be the owner for everybody.
_THE_OWNER = """IF current_setting('nora.row_history', true) = 'off'
        AND pg_has_role(session_user, (SELECT relowner FROM pg_class
                         WHERE oid = 'public.row_history'::regclass), 'MEMBER') THEN"""


def _replace(before: str, after: str) -> None:
    written = op.get_bind().scalar(sa.text(
        "SELECT pg_get_functiondef('public.nora_row_history()'::regprocedure)"))
    if written.count(before) != 1:
        raise RuntimeError("nora_row_history() is not as the migrations before this one left it")
    op.get_bind().exec_driver_sql(written.replace(before, after))


def upgrade() -> None:
    _replace(_ANYBODY, _THE_OWNER)


def downgrade() -> None:
    _replace(_THE_OWNER, _ANYBODY)
