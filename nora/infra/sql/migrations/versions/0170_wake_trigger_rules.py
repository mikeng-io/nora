"""Record what a stimulus came from and which source rule each wake spends."""

import sqlalchemy as sa
from alembic import op

revision = "0170_wake_trigger_rules"
down_revision = "0169_source_coverage"
branch_labels = None
depends_on = None

# Static per-source backfills matching `emission_names()` and live touch registration.
_BACKFILL_STATEMENTS: tuple[str, ...] = (
    """
    UPDATE graph_stimulus AS s
    SET platform = COALESCE(s.platform, src.network),
        event_kind = COALESCE(s.event_kind, src.source_kind)
    FROM social_item AS src
    WHERE s.source = 'social_item' AND s.unit = src.unit AND s.graph_id = src.graph_id
      AND (s.platform IS NULL OR s.event_kind IS NULL)
    """,
    """
    UPDATE graph_stimulus AS s
    SET platform = COALESCE(s.platform, src.network)
    FROM social_item_count AS src
    WHERE s.source = 'social_item_count' AND s.unit = src.unit AND s.graph_id = src.graph_id
      AND s.platform IS NULL
    """,
    """
    UPDATE graph_stimulus AS s
    SET platform = COALESCE(s.platform, src.network)
    FROM social_item_state AS src
    WHERE s.source = 'social_item_state' AND s.unit = src.unit AND s.graph_id = src.graph_id
      AND s.platform IS NULL
    """,
    """
    UPDATE graph_stimulus AS s
    SET platform = COALESCE(s.platform, src.network)
    FROM social_poll AS src
    WHERE s.source = 'social_poll' AND s.unit = src.unit AND s.graph_id = src.graph_id
      AND s.platform IS NULL
    """,
    """
    UPDATE graph_stimulus AS s
    SET platform = COALESCE(s.platform, src.platform)
    FROM messages AS src
    WHERE s.source = 'messages' AND s.unit = src.unit AND s.graph_id = src.graph_id
      AND s.platform IS NULL
    """,
    """
    UPDATE graph_stimulus AS s
    SET platform = COALESCE(s.platform, src.platform),
        event_kind = COALESCE(s.event_kind, src.source_kind)
    FROM platform_observation AS src
    WHERE s.source = 'platform_observation' AND s.unit = src.unit AND s.graph_id = src.graph_id
      AND (s.platform IS NULL OR s.event_kind IS NULL)
    """,
    """
    UPDATE graph_stimulus AS s
    SET platform = COALESCE(s.platform, src.platform),
        event_kind = COALESCE(s.event_kind, src.source_kind)
    FROM platform_object_state AS src
    WHERE s.source = 'platform_object_state' AND s.unit = src.unit AND s.graph_id = src.graph_id
      AND (s.platform IS NULL OR s.event_kind IS NULL)
    """,
    """
    UPDATE graph_stimulus AS s
    SET event_kind = COALESCE(s.event_kind, src.event)
    FROM presence_event AS src
    WHERE s.source = 'presence_event' AND s.unit = src.unit AND s.graph_id = src.graph_id
      AND s.event_kind IS NULL
    """,
    """
    UPDATE graph_stimulus AS s
    SET platform = COALESCE(s.platform, src.platform)
    FROM computer_events AS src
    WHERE s.source = 'computer_events' AND s.unit = src.unit AND s.graph_id = src.graph_id
      AND s.platform IS NULL
    """,
    """
    UPDATE graph_stimulus AS s
    SET platform = COALESCE(s.platform, m.platform)
    FROM media_item AS src
    JOIN messages AS m ON m.id = src.message_id AND m.unit = src.unit
    WHERE s.source = 'media_item' AND s.unit = src.unit AND s.graph_id = src.graph_id
      AND s.platform IS NULL
    """,
    """
    UPDATE graph_stimulus AS s
    SET platform = COALESCE(s.platform, m.platform)
    FROM message_edit AS src
    JOIN messages AS m ON m.id = src.message_id AND m.unit = src.unit
    WHERE s.source = 'message_edit' AND s.unit = src.unit AND s.graph_id = src.graph_id
      AND s.platform IS NULL
    """,
    """
    UPDATE graph_stimulus AS s
    SET platform = COALESCE(s.platform, m.platform)
    FROM message_reaction AS src
    JOIN messages AS m ON m.id = src.message_id AND m.unit = src.unit
    WHERE s.source = 'message_reaction' AND s.unit = src.unit AND s.graph_id = src.graph_id
      AND s.platform IS NULL
    """,
    """
    UPDATE graph_stimulus AS s
    SET platform = COALESCE(s.platform, m.platform)
    FROM message_delete AS src
    JOIN messages AS m ON m.id = src.message_id AND m.unit = src.unit
    WHERE s.source = 'message_delete' AND s.unit = src.unit AND s.graph_id = src.graph_id
      AND s.platform IS NULL
    """,
)


def upgrade() -> None:
    for name in ("platform", "event_kind"):
        op.add_column("graph_stimulus", sa.Column(name, sa.Text))
    for name in ("trigger_rule", "trigger_room"):
        op.add_column("graph_stimulus_claim", sa.Column(name, sa.Text))
    op.create_index(
        "idx_graph_stimulus_claim_trigger", "graph_stimulus_claim",
        ("unit", "trigger_rule", "settled"),
        postgresql_where=sa.text("trigger_rule IS NOT NULL AND state = 'closed'"),
    )
    for stmt in _BACKFILL_STATEMENTS:
        op.execute(sa.text(stmt))


def downgrade() -> None:
    op.drop_index("idx_graph_stimulus_claim_trigger", table_name="graph_stimulus_claim")
    for name in ("trigger_room", "trigger_rule"):
        op.drop_column("graph_stimulus_claim", name)
    for name in ("event_kind", "platform"):
        op.drop_column("graph_stimulus", name)
