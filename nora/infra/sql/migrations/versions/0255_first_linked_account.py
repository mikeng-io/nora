"""Keep which account a phone linked, also once its session is gone, and say of a request to link
one whether it may be the first.

Until now the row of such an account went with its session, and the next phone would have been taken
for the first. The account that is there now is written down when Nora next starts."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0255_first_linked_account"
down_revision = "0254_settings_journal"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("host_connection", sa.Column("account_key", sa.Text))
    op.add_column("host_connection", sa.Column("linked_at", sa.DateTime(timezone=True)))
    op.add_column("host_connection", sa.Column(
        "here", sa.Boolean, nullable=False, server_default=sa.true()))
    op.create_check_constraint(
        "host_connection_account_check", "host_connection", "btrim(account_key) <> ''")
    op.create_check_constraint(
        "host_connection_here_check", "host_connection", "here OR account_key IS NOT NULL")
    op.add_column("account_relink", sa.Column(
        "first", sa.Boolean, nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("account_relink", "first")
    op.execute("DELETE FROM host_connection WHERE NOT here")
    op.drop_constraint("host_connection_here_check", "host_connection")
    op.drop_constraint("host_connection_account_check", "host_connection")
    for column in ("here", "linked_at", "account_key"):
        op.drop_column("host_connection", column)
