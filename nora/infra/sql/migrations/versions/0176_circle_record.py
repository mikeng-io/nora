"""Let `config_revision` record the managed circles' membership as file `circles`."""

from __future__ import annotations

from alembic import op

revision = "0176_circle_record"
down_revision = "0175_intention_date_moves"
branch_labels = None
depends_on = None

_FILES = ("config.toml", "policy.toml", "identity.toml")


def _check(files: tuple[str, ...]) -> None:
    op.drop_constraint("config_revision_file_check", "config_revision", type_="check")
    op.create_check_constraint(
        "config_revision_file_check", "config_revision", f"file IN {files!s}")


def upgrade() -> None:
    _check((*_FILES, "circles"))


def downgrade() -> None:
    # Refused by the constraint while circle records exist: they are never deleted here.
    _check(_FILES)
