"""Add `setting_request`, the changes of a setting asked for at the public door, and what each start
of Nora ran with (`deploy_revision.settings`, unknown for the starts before this).
"""

from __future__ import annotations

from alembic import op

revision = "0229_setting_request"
down_revision = "0228_search_room_written_in"
branch_labels = None
depends_on = None

_UP = """
CREATE TABLE setting_request (
    person_id TEXT NOT NULL,
    id UUID NOT NULL,
    name TEXT NOT NULL,
    value JSONB,
    seen JSONB,
    state TEXT DEFAULT 'asked' NOT NULL,
    refusal JSONB,
    asked_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
    PRIMARY KEY (person_id, id),
    CONSTRAINT ck_setting_request_state
        CHECK (state IN ('asked','taken','complete','refused','denied','undone')),
    CONSTRAINT ck_setting_request_refusal
        CHECK ((refusal IS NOT NULL) = (state = 'refused'))
);
CREATE INDEX idx_setting_request_open ON setting_request (asked_at)
    WHERE state IN ('asked','taken');
ALTER TABLE deploy_revision ADD COLUMN settings JSONB;
"""


def upgrade() -> None:
    op.get_bind().exec_driver_sql(_UP)


def downgrade() -> None:
    op.drop_column("deploy_revision", "settings")
    op.drop_table("setting_request")
