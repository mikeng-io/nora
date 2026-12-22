"""Name the full room of every message recorded with its bare conversation id.

Messages, their edits, reactions, deletions and media, and conversation exchanges are placed by
the platform their message was recorded on, and the search rows of media and exchanges follow.
Nothing else is rewritten. A row already full is left as it is, so a second run changes nothing.
"""

from alembic import op

revision = "0181_full_rooms"
down_revision = "0180_search_refresh_collation"
branch_labels = None
depends_on = None

_CHILDREN = ("message_edit", "message_reaction", "message_delete", "media_item")
_FROM_MESSAGE = """
    SET origin_room = m.platform || ':' || m.conversation_id FROM messages AS m
    WHERE t.message_id = m.id AND t.origin_room = m.conversation_id
"""


def upgrade() -> None:
    bind = op.get_bind()
    history = bind.exec_driver_sql("SELECT current_setting('nora.row_history', true)").scalar()
    timeout = bind.exec_driver_sql("SHOW lock_timeout").scalar_one()
    # The room is where the row already was: placing it is not a change to keep in history.
    # History off also stops the search sync, so the search rows are set here as well.
    bind.exec_driver_sql("SET LOCAL nora.row_history = 'off'")
    bind.exec_driver_sql("SET LOCAL lock_timeout = '750ms'")
    bind.exec_driver_sql("""
        UPDATE messages SET origin_room = platform || ':' || conversation_id
        WHERE origin_room = conversation_id
    """)
    for table in _CHILDREN:
        bind.exec_driver_sql(f"UPDATE {table} AS t {_FROM_MESSAGE}")
    bind.exec_driver_sql("""
        UPDATE graph_search AS s SET origin_room = m.platform || ':' || m.conversation_id
        FROM media_item AS i JOIN messages AS m ON m.id = i.message_id
        WHERE (s.graph_id, s.unit) = (i.graph_id, i.unit) AND s.origin_room = m.conversation_id
    """)
    bind.exec_driver_sql("""
        UPDATE graph_search AS s SET origin_room = x.platform || ':' || x.conversation_id
        FROM graph_exchange AS x
        WHERE (s.graph_id, s.unit) = (x.graph_id, x.unit) AND s.origin_room = x.conversation_id
    """)
    bind.exec_driver_sql("""
        UPDATE graph_exchange SET origin_room = platform || ':' || conversation_id
        WHERE origin_room = conversation_id
    """)
    bind.exec_driver_sql(
        "SELECT set_config('nora.row_history', %s, true), set_config('lock_timeout', %s, true)",
        (history or "", timeout),
    )


def downgrade() -> None:
    # Every earlier revision reads a room in either form, so the full one stays.
    pass
