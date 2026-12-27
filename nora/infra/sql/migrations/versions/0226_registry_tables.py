"""Add the resource registry as tables: `resource` and, for each kind, `unit`, `space` and `room`;
`platform_address`, `tool_permit` and the view `resource_tree`. They start empty and nothing reads
them. The foreign keys of statements, memberships and nicknames follow once the rows exist."""

from __future__ import annotations

from alembic import op

revision = "0226_registry_tables"
down_revision = "0225_credential_custody"
branch_labels = None
depends_on = None

_TABLES = """
CREATE DOMAIN chat_platform AS text
    CHECK (VALUE IN ('signal', 'discord', 'whatsapp', 'instagram', 'telegram'));

CREATE TABLE resource (
    kind         text NOT NULL,
    key          text NOT NULL,
    state        text NOT NULL DEFAULT 'active',
    operation_id text NOT NULL
        CONSTRAINT resource_operation_fkey REFERENCES managed_operation (operation_id),
    PRIMARY KEY (kind, key),
    CONSTRAINT ck_resource_kind CHECK (kind IN ('instance', 'unit', 'space', 'room')),
    CONSTRAINT ck_resource_key CHECK (key <> '' AND key = btrim(key)),
    CONSTRAINT ck_resource_state CHECK (state IN ('active', 'waiting', 'retired')),
    CONSTRAINT ck_resource_waiting CHECK (state <> 'waiting' OR kind IN ('space', 'room')),
    CONSTRAINT ck_resource_instance CHECK (kind <> 'instance' OR state = 'active')
);
CREATE UNIQUE INDEX resource_one_instance ON resource (kind) WHERE kind = 'instance';

CREATE TABLE unit (
    key        text PRIMARY KEY,
    kind       text NOT NULL GENERATED ALWAYS AS ('unit'::text) STORED,
    name       text CONSTRAINT ck_unit_name CHECK (btrim(name) <> ''),
    is_primary boolean NOT NULL DEFAULT false,
    CONSTRAINT unit_resource_fkey FOREIGN KEY (kind, key) REFERENCES resource (kind, key)
);
CREATE UNIQUE INDEX unit_one_primary ON unit (is_primary) WHERE is_primary;

CREATE TABLE space (
    key       text PRIMARY KEY,
    kind      text NOT NULL GENERATED ALWAYS AS ('space'::text) STORED,
    unit_key  text NOT NULL CONSTRAINT space_unit_fkey REFERENCES unit (key),
    platform  chat_platform NOT NULL,
    native_id text NOT NULL
        CONSTRAINT ck_space_native_id CHECK (native_id <> '' AND native_id = btrim(native_id)),
    label     text CONSTRAINT ck_space_label CHECK (btrim(label) <> ''),
    name      text,
    takes_new_channels boolean NOT NULL DEFAULT false,
    location  boolean NOT NULL DEFAULT false,
    ambient   boolean NOT NULL DEFAULT false,
    listed_at timestamptz,
    CONSTRAINT space_resource_fkey FOREIGN KEY (kind, key) REFERENCES resource (kind, key),
    CONSTRAINT space_native_id_key UNIQUE (platform, native_id),
    CONSTRAINT space_key_unit_platform_key UNIQUE (key, unit_key, platform),
    CONSTRAINT space_key_platform_key UNIQUE (key, platform)
);

CREATE TABLE room (
    key       text PRIMARY KEY,
    kind      text NOT NULL GENERATED ALWAYS AS ('room'::text) STORED,
    unit_key  text NOT NULL CONSTRAINT room_unit_fkey REFERENCES unit (key),
    space_key text,
    platform  chat_platform NOT NULL,
    label     text CONSTRAINT ck_room_label CHECK (btrim(label) <> ''),
    location  boolean,
    ambient   boolean,
    proactive boolean NOT NULL DEFAULT false,
    is_home   boolean NOT NULL DEFAULT false,
    is_voice  boolean NOT NULL DEFAULT false,
    note      text CONSTRAINT ck_room_note CHECK (btrim(note) <> '' AND length(note) <= 200),
    CONSTRAINT room_resource_fkey FOREIGN KEY (kind, key) REFERENCES resource (kind, key),
    CONSTRAINT room_space_fkey FOREIGN KEY (space_key, unit_key, platform)
        REFERENCES space (key, unit_key, platform) ON UPDATE CASCADE,
    CONSTRAINT room_key_platform_key UNIQUE (key, platform),
    CONSTRAINT room_unit_label_key UNIQUE (unit_key, label),
    CONSTRAINT ck_room_switches
        CHECK (space_key IS NOT NULL OR (location IS NOT NULL AND ambient IS NOT NULL)),
    CONSTRAINT ck_room_voice CHECK (space_key IS NOT NULL OR NOT is_voice)
);
CREATE UNIQUE INDEX room_one_home ON room (unit_key) WHERE is_home;
CREATE UNIQUE INDEX room_one_voice ON room (space_key) WHERE is_voice;

CREATE TABLE platform_address (
    platform  chat_platform NOT NULL,
    native_id text NOT NULL CONSTRAINT ck_platform_address_native_id
        CHECK (native_id <> '' AND native_id = btrim(native_id)),
    use       text NOT NULL,
    room_key  text,
    is_main   boolean NOT NULL DEFAULT false,
    space_key text,
    name      text,
    category  text,
    PRIMARY KEY (platform, native_id),
    CONSTRAINT platform_address_room_fkey FOREIGN KEY (room_key, platform)
        REFERENCES room (key, platform),
    CONSTRAINT platform_address_space_fkey FOREIGN KEY (space_key, platform)
        REFERENCES space (key, platform),
    CONSTRAINT ck_platform_address_use CHECK (use IN ('room', 'music', 'excluded')),
    CONSTRAINT ck_platform_address_room CHECK ((use = 'room') = (room_key IS NOT NULL)),
    CONSTRAINT ck_platform_address_space CHECK ((use = 'room') <> (space_key IS NOT NULL)),
    CONSTRAINT ck_platform_address_main CHECK (use = 'room' OR NOT is_main)
);
CREATE UNIQUE INDEX address_one_main ON platform_address (room_key) WHERE is_main;
CREATE UNIQUE INDEX address_one_music ON platform_address (space_key) WHERE use = 'music';

CREATE TABLE tool_permit (
    resource_kind text NOT NULL,
    resource_key  text NOT NULL,
    audience      text NOT NULL,
    tool_server   text NOT NULL,
    allowed       boolean NOT NULL,
    operation_id  text NOT NULL
        CONSTRAINT tool_permit_operation_fkey REFERENCES managed_operation (operation_id),
    PRIMARY KEY (resource_kind, resource_key, audience, tool_server),
    CONSTRAINT tool_permit_resource_fkey FOREIGN KEY (resource_kind, resource_key)
        REFERENCES resource (kind, key),
    CONSTRAINT ck_tool_permit_audience CHECK (audience IN ('group', 'private')),
    CONSTRAINT ck_tool_permit_tool_server CHECK (btrim(tool_server) <> ''),
    CONSTRAINT ck_tool_permit_place CHECK (audience = 'private' AND resource_kind = 'unit'
        OR audience = 'group' AND resource_kind IN ('space', 'room'))
);

CREATE VIEW resource_tree AS
    SELECT 'unit' AS kind, u.key, 'instance' AS parent_kind, r.key AS parent_key
      FROM unit u JOIN resource r ON r.kind = 'instance'
    UNION ALL
    SELECT 'space', key, 'unit', unit_key FROM space
    UNION ALL
    SELECT 'room', key, CASE WHEN space_key IS NULL THEN 'unit' ELSE 'space' END,
           coalesce(space_key, unit_key) FROM room;
"""

#: Each table and the columns that name one of its rows (`HISTORY_TABLES`).
_KEYS = {
    "resource": ("kind", "key"),
    "unit": ("key",),
    "space": ("key",),
    "room": ("key",),
    "platform_address": ("platform", "native_id"),
    "tool_permit": ("resource_kind", "resource_key", "audience", "tool_server"),
}


def upgrade() -> None:
    op.execute(_TABLES)
    for table, columns in _KEYS.items():
        named = ", ".join(f"'{column}'" for column in columns)
        op.execute(f"CREATE TRIGGER nora_row_history AFTER INSERT OR UPDATE OR DELETE ON {table} "
                   f"FOR EACH ROW EXECUTE FUNCTION nora_row_history({named})")
        op.execute(f"CREATE TRIGGER nora_row_history_truncate BEFORE TRUNCATE ON {table} "
                   "FOR EACH STATEMENT EXECUTE FUNCTION nora_row_history_refuse_truncate()")


def downgrade() -> None:
    op.execute("DROP VIEW resource_tree")
    for table in reversed(_KEYS):
        op.execute(f"DROP TABLE {table}")
        op.execute(f"DELETE FROM row_history WHERE table_name = '{table}'")  # noqa: S608 - a name above
    op.execute("DROP DOMAIN chat_platform")
