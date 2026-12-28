"""Name groups, servers, rooms and their ids by an id nobody chose. The six tables of the registry
are made anew, so this refuses while one of them holds a row. A person, an operation and a
statement get an id beside what names them now."""

from __future__ import annotations

from typing import cast

import sqlalchemy as sa
from alembic import op
from alembic.script import ScriptDirectory

revision = "0239_generated_ids"
down_revision = "0237_history_kept_from_processes"
branch_labels = None
depends_on = None

_TABLES = """
CREATE TABLE resource (
    id             uuid PRIMARY KEY DEFAULT uuidv7(),
    kind           text NOT NULL,
    slug           text,
    state          text NOT NULL DEFAULT 'active',
    waiting_since  timestamptz,
    waiting_for_id uuid
        CONSTRAINT resource_waiting_for_fkey REFERENCES managed_person (id),
    operation_id   uuid NOT NULL
        CONSTRAINT resource_operation_fkey REFERENCES managed_operation (id),
    CONSTRAINT resource_kind_slug_key UNIQUE (kind, slug),
    CONSTRAINT resource_id_kind_key UNIQUE (id, kind),
    CONSTRAINT ck_resource_kind CHECK (kind IN ('instance', 'unit', 'space', 'room')),
    CONSTRAINT ck_resource_slug CHECK (slug <> '' AND slug = btrim(slug)),
    CONSTRAINT ck_resource_has_slug
        CHECK (kind NOT IN ('instance', 'unit') OR slug IS NOT NULL),
    CONSTRAINT ck_resource_state CHECK (state IN ('active', 'waiting', 'retired', 'removed')),
    CONSTRAINT ck_resource_waiting CHECK (state <> 'waiting' OR kind IN ('space', 'room')),
    CONSTRAINT ck_resource_waits_for CHECK (
        (state = 'waiting') = (waiting_since IS NOT NULL)
        AND (state = 'waiting') = (waiting_for_id IS NOT NULL)),
    CONSTRAINT ck_resource_instance CHECK (kind <> 'instance' OR state = 'active')
);
CREATE UNIQUE INDEX resource_one_instance ON resource (kind) WHERE kind = 'instance';

CREATE TABLE unit (
    id         uuid PRIMARY KEY,
    kind       text NOT NULL GENERATED ALWAYS AS ('unit'::text) STORED,
    name       text CONSTRAINT ck_unit_name CHECK (btrim(name) <> ''),
    is_primary boolean NOT NULL DEFAULT false,
    CONSTRAINT unit_resource_fkey FOREIGN KEY (id, kind) REFERENCES resource (id, kind)
);
CREATE UNIQUE INDEX unit_one_primary ON unit (is_primary) WHERE is_primary;

CREATE TABLE space (
    id        uuid PRIMARY KEY,
    kind      text NOT NULL GENERATED ALWAYS AS ('space'::text) STORED,
    unit_id   uuid NOT NULL CONSTRAINT space_unit_fkey REFERENCES unit (id),
    platform  chat_platform NOT NULL,
    label     text CONSTRAINT ck_space_label CHECK (btrim(label) <> ''),
    name      text,
    takes_new_channels boolean NOT NULL DEFAULT false,
    location  boolean NOT NULL DEFAULT false,
    ambient   boolean NOT NULL DEFAULT false,
    listed_at timestamptz,
    CONSTRAINT space_resource_fkey FOREIGN KEY (id, kind) REFERENCES resource (id, kind),
    CONSTRAINT space_id_unit_platform_key UNIQUE (id, unit_id, platform),
    CONSTRAINT space_id_platform_key UNIQUE (id, platform)
);

CREATE TABLE room (
    id        uuid PRIMARY KEY,
    kind      text NOT NULL GENERATED ALWAYS AS ('room'::text) STORED,
    unit_id   uuid NOT NULL CONSTRAINT room_unit_fkey REFERENCES unit (id),
    space_id  uuid,
    platform  chat_platform NOT NULL,
    label     text CONSTRAINT ck_room_label CHECK (btrim(label) <> ''),
    location  boolean,
    ambient   boolean,
    proactive boolean NOT NULL DEFAULT false,
    is_home   boolean NOT NULL DEFAULT false,
    is_voice  boolean NOT NULL DEFAULT false,
    note      text CONSTRAINT ck_room_note CHECK (btrim(note) <> '' AND length(note) <= 200),
    CONSTRAINT room_resource_fkey FOREIGN KEY (id, kind) REFERENCES resource (id, kind),
    CONSTRAINT room_space_fkey FOREIGN KEY (space_id, unit_id, platform)
        REFERENCES space (id, unit_id, platform) ON UPDATE CASCADE,
    CONSTRAINT room_id_platform_key UNIQUE (id, platform),
    CONSTRAINT room_unit_label_key UNIQUE (unit_id, label),
    CONSTRAINT ck_room_switches
        CHECK (space_id IS NOT NULL OR (location IS NOT NULL AND ambient IS NOT NULL)),
    CONSTRAINT ck_room_voice CHECK (space_id IS NOT NULL OR NOT is_voice)
);
CREATE UNIQUE INDEX room_one_home ON room (unit_id) WHERE is_home;
CREATE UNIQUE INDEX room_one_voice ON room (space_id) WHERE is_voice;

CREATE TABLE platform_address (
    id        uuid PRIMARY KEY DEFAULT uuidv7(),
    platform  chat_platform NOT NULL,
    native_id text NOT NULL CONSTRAINT ck_platform_address_native_id
        CHECK (native_id <> '' AND native_id = btrim(native_id)),
    use       text NOT NULL,
    of_space  boolean NOT NULL GENERATED ALWAYS AS (use = 'space') STORED,
    room_id   uuid,
    is_main   boolean NOT NULL DEFAULT false,
    space_id  uuid,
    name      text,
    category  text,
    CONSTRAINT platform_address_native_id_key UNIQUE (platform, of_space, native_id),
    CONSTRAINT platform_address_room_fkey FOREIGN KEY (room_id, platform)
        REFERENCES room (id, platform),
    CONSTRAINT platform_address_space_fkey FOREIGN KEY (space_id, platform)
        REFERENCES space (id, platform),
    CONSTRAINT ck_platform_address_use CHECK (use IN ('space', 'room', 'music', 'excluded')),
    CONSTRAINT ck_platform_address_room CHECK ((use = 'room') = (room_id IS NOT NULL)),
    CONSTRAINT ck_platform_address_space CHECK ((use = 'room') <> (space_id IS NOT NULL)),
    CONSTRAINT ck_platform_address_main CHECK (use = 'room' OR NOT is_main)
);
CREATE UNIQUE INDEX address_one_main ON platform_address (room_id) WHERE is_main;
CREATE UNIQUE INDEX address_one_space ON platform_address (space_id) WHERE use = 'space';
CREATE UNIQUE INDEX address_one_music ON platform_address (space_id) WHERE use = 'music';

CREATE TABLE tool_permit (
    resource_id   uuid NOT NULL,
    resource_kind text NOT NULL,
    audience      text NOT NULL,
    tool_server   text NOT NULL,
    allowed       boolean NOT NULL,
    operation_id  uuid NOT NULL
        CONSTRAINT tool_permit_operation_fkey REFERENCES managed_operation (id),
    PRIMARY KEY (resource_id, audience, tool_server),
    CONSTRAINT tool_permit_resource_fkey FOREIGN KEY (resource_id, resource_kind)
        REFERENCES resource (id, kind),
    CONSTRAINT ck_tool_permit_audience CHECK (audience IN ('group', 'private')),
    CONSTRAINT ck_tool_permit_tool_server CHECK (btrim(tool_server) <> ''),
    CONSTRAINT ck_tool_permit_place CHECK (audience = 'private' AND resource_kind = 'unit'
        OR audience = 'group' AND resource_kind IN ('space', 'room'))
);

CREATE VIEW resource_tree AS
    SELECT 'unit' AS kind, u.id, 'instance' AS parent_kind, r.id AS parent_id
      FROM unit u JOIN resource r ON r.kind = 'instance'
    UNION ALL
    SELECT 'space', id, 'unit', unit_id FROM space
    UNION ALL
    SELECT 'room', id, CASE WHEN space_id IS NULL THEN 'unit' ELSE 'space' END,
           coalesce(space_id, unit_id) FROM room;
"""

#: Each table and the columns that name one of its rows (`HISTORY_TABLES`).
_KEYS = {
    "resource": ("id",),
    "unit": ("id",),
    "space": ("id",),
    "room": ("id",),
    "platform_address": ("id",),
    "tool_permit": ("resource_id", "audience", "tool_server"),
}

#: The tables that get an id, and what `row_history` names their rows by.
_NAMED_BY = {
    "managed_person": ("person_id",),
    "managed_operation": ("operation_id",),
    "access_statement": (
        "subject_id", "action", "resource_kind", "resource_key", "effect", "source"),
}


def _empty() -> None:
    """Refuse while a table to be made anew holds a row."""
    # A row written while this looks would be dropped unseen.
    op.execute(f"LOCK TABLE {', '.join(_KEYS)} IN ACCESS EXCLUSIVE MODE")
    held = [table for table in _KEYS if op.get_bind().scalar(
        sa.select(sa.exists().select_from(sa.table(table))))]
    if held:
        raise RuntimeError(f"{', '.join(held)}: it holds rows, and this makes it anew. "
                           "Nothing was changed.")


def _drop() -> None:
    """The history of the six goes with them: it names rows by keys the new tables lack."""
    op.execute("DROP VIEW resource_tree")
    for table in reversed(_KEYS):
        op.execute(f"DROP TABLE {table}")
        op.execute(f"DELETE FROM row_history WHERE table_name = '{table}'")  # noqa: S608 - a name above


def _with_history(keys: dict[str, tuple[str, ...]]) -> None:
    for table, columns in keys.items():
        named = ", ".join(f"'{column}'" for column in columns)
        op.execute(f"CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE ON {table} "
                   f"FOR EACH ROW EXECUTE FUNCTION nora_row_history({named})")
        op.execute(f"CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON {table} "
                   "FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate()")


def _same_ids_in_history() -> None:
    """Give the standing version of each row its id."""
    # Without it a copy of a later hour makes up another and loses what points at the row. Nothing
    # pointed at one before now, so older versions stay.
    for table, columns in _NAMED_BY.items():
        key = ", ".join(f"'{column}', t.{column}" for column in columns)
        op.execute(f"""
            UPDATE row_history h SET image = h.image || jsonb_build_object('id', t.id)
              FROM {table} t
             WHERE h.table_name = '{table}' AND h.superseded_at IS NULL
               AND h.row_key = jsonb_build_object({key})""")  # noqa: S608 - names above


def upgrade() -> None:
    _empty()
    _drop()
    for table in ("managed_person", "managed_operation"):
        op.execute(f"ALTER TABLE {table} ADD COLUMN id uuid NOT NULL DEFAULT uuidv7(), "
                   f"ADD CONSTRAINT {table}_id_key UNIQUE (id)")
    op.execute("ALTER TABLE access_statement ADD COLUMN id uuid PRIMARY KEY DEFAULT uuidv7()")
    _same_ids_in_history()
    op.execute(_TABLES)
    _with_history(_KEYS)


def downgrade() -> None:
    _empty()
    _drop()
    steps = cast(ScriptDirectory, op.get_context().script)
    made = steps.get_revision("0226_registry_tables").module
    # The domain stayed. What 0235 did to `resource` is done to it again.
    op.execute(made._TABLES[made._TABLES.index("CREATE TABLE resource"):])
    _with_history(made._KEYS)
    op.execute("""
        ALTER TABLE resource ADD COLUMN waiting_since timestamptz, ADD COLUMN waiting_for text;
        ALTER TABLE resource DROP CONSTRAINT ck_resource_state,
          ADD CONSTRAINT ck_resource_state
            CHECK (state IN ('active', 'waiting', 'retired', 'removed')),
          ADD CONSTRAINT ck_resource_waits_for CHECK (
            (state = 'waiting') = (waiting_since IS NOT NULL)
            AND (state = 'waiting') = (waiting_for IS NOT NULL))""")
    op.execute("ALTER TABLE access_statement DROP COLUMN id")
    op.execute("ALTER TABLE managed_operation DROP COLUMN id")
    op.execute("ALTER TABLE managed_person DROP COLUMN id")
    op.execute("UPDATE row_history SET image = image - 'id' WHERE table_name IN "
               "('managed_person', 'managed_operation', 'access_statement')")
