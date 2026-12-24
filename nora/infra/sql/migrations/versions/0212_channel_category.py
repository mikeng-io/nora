"""Add `resource_channel_observation.category`: the Discord category a channel stands in, which
words the label of a channel whose name another room of its unit has.

The column is empty for the channels already stored, which reads as not known. Nora's next whole
listing of a server fills it.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0212_channel_category"
down_revision = "0211_presence_person_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("resource_channel_observation", sa.Column("category", sa.Text, nullable=True))


def downgrade() -> None:
    op.drop_column("resource_channel_observation", "category")
