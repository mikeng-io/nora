"""The resource registry as tables (`docs/design/identity/resources.md`): one row in `resource` for
everything a reference can name, and a table for each kind that carries settings."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.infra.sql.metadata import METADATA

CHAT_PLATFORM = pg.DOMAIN(
    "chat_platform", sa.Text,
    check="VALUE IN ('signal', 'discord', 'whatsapp', 'instagram', 'telegram')",
)


def _kind(kind: str) -> sa.Column[str]:
    """The other half of the key in `resource`, so a unit can never stand on a room's row."""
    return sa.Column("kind", sa.Text, sa.Computed(f"'{kind}'::text", persisted=True),
                     nullable=False)


def _texts(name: str, **more: object) -> sa.Column[list[str]]:
    return sa.Column(name, pg.ARRAY(sa.Text), nullable=False, **more)  # type: ignore[arg-type]


def _is_resource(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["kind", "key"], ["resource.kind", "resource.key"], name=f"{table}_resource_fkey")


def _operation(table: str) -> sa.Column[str]:
    return sa.Column(
        "operation_id", sa.Text,
        sa.ForeignKey("managed_operation.operation_id", name=f"{table}_operation_fkey"),
        nullable=False)


RESOURCE = sa.Table(
    "resource", METADATA,
    sa.Column("kind", sa.Text, primary_key=True),
    sa.Column("key", sa.Text, primary_key=True),
    # waiting: added from outside, with no sign from inside yet. It counts as not registered.
    # retired: its server's listing no longer shows the channel. removed: somebody took it away,
    # and no listing brings it back.
    sa.Column("state", sa.Text, nullable=False, server_default="active"),
    sa.Column("waiting_since", sa.DateTime(timezone=True)),
    # Whoever added it: their account on its member list is a sign from inside.
    sa.Column("waiting_for", sa.Text),
    # The last change of the resource or of anything that hangs on it.
    _operation("resource"),
    sa.CheckConstraint("kind IN ('instance', 'unit', 'space', 'room')", name="ck_resource_kind"),
    sa.CheckConstraint("key <> '' AND key = btrim(key)", name="ck_resource_key"),
    sa.CheckConstraint("state IN ('active', 'waiting', 'retired', 'removed')",
                       name="ck_resource_state"),
    sa.CheckConstraint("state <> 'waiting' OR kind IN ('space', 'room')",
                       name="ck_resource_waiting"),
    sa.CheckConstraint(
        "(state = 'waiting') = (waiting_since IS NOT NULL) "
        "AND (state = 'waiting') = (waiting_for IS NOT NULL)", name="ck_resource_waits_for"),
    # The rows are read as having an instance or none, so no other state of it would be seen.
    sa.CheckConstraint("kind <> 'instance' OR state = 'active'", name="ck_resource_instance"),
    sa.Index("resource_one_instance", "kind", unique=True,
             postgresql_where=sa.text("kind = 'instance'")),
)

UNIT = sa.Table(
    "unit", METADATA,
    sa.Column("key", sa.Text, primary_key=True),
    _kind("unit"),
    sa.Column("name", sa.Text),
    sa.Column("is_primary", sa.Boolean, nullable=False, server_default=sa.false()),
    _is_resource("unit"),
    sa.CheckConstraint("btrim(name) <> ''", name="ck_unit_name"),
    sa.Index("unit_one_primary", "is_primary", unique=True, postgresql_where=sa.text("is_primary")),
)

SPACE = sa.Table(
    "space", METADATA,
    sa.Column("key", sa.Text, primary_key=True),
    _kind("space"),
    sa.Column("unit_key", sa.Text, sa.ForeignKey("unit.key", name="space_unit_fkey"),
              nullable=False),
    sa.Column("platform", CHAT_PLATFORM, nullable=False),
    sa.Column("native_id", sa.Text, nullable=False),
    # What Nora calls it; empty means as the platform does.
    sa.Column("label", sa.Text),
    # What the platform calls it, as last seen.
    sa.Column("name", sa.Text),
    sa.Column("takes_new_channels", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("location", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("ambient", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("listed_at", sa.DateTime(timezone=True)),
    _is_resource("space"),
    sa.UniqueConstraint("platform", "native_id", name="space_native_id_key"),
    # What a room's and an address's foreign keys point at, so neither names another's unit
    # or platform.
    sa.UniqueConstraint("key", "unit_key", "platform", name="space_key_unit_platform_key"),
    sa.UniqueConstraint("key", "platform", name="space_key_platform_key"),
    sa.CheckConstraint("btrim(label) <> ''", name="ck_space_label"),
    sa.CheckConstraint("native_id <> '' AND native_id = btrim(native_id)",
                       name="ck_space_native_id"),
)

ROOM = sa.Table(
    "room", METADATA,
    sa.Column("key", sa.Text, primary_key=True),
    _kind("room"),
    sa.Column("unit_key", sa.Text, sa.ForeignKey("unit.key", name="room_unit_fkey"),
              nullable=False),
    sa.Column("space_key", sa.Text),
    sa.Column("platform", CHAT_PLATFORM, nullable=False),
    sa.Column("label", sa.Text),
    # In a space, an empty switch means: as the space has it.
    sa.Column("location", sa.Boolean),
    sa.Column("ambient", sa.Boolean),
    sa.Column("proactive", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("is_home", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("is_voice", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("note", sa.Text),
    _is_resource("room"),
    # A server takes its rooms with it into another unit.
    sa.ForeignKeyConstraint(
        ["space_key", "unit_key", "platform"], ["space.key", "space.unit_key", "space.platform"],
        name="room_space_fkey", onupdate="CASCADE"),
    sa.UniqueConstraint("key", "platform", name="room_key_platform_key"),
    sa.UniqueConstraint("unit_key", "label", name="room_unit_label_key"),
    sa.CheckConstraint("btrim(label) <> ''", name="ck_room_label"),
    sa.CheckConstraint("btrim(note) <> '' AND length(note) <= 200", name="ck_room_note"),
    sa.CheckConstraint(
        "space_key IS NOT NULL OR (location IS NOT NULL AND ambient IS NOT NULL)",
        name="ck_room_switches"),
    sa.CheckConstraint("space_key IS NOT NULL OR NOT is_voice", name="ck_room_voice"),
    sa.Index("room_one_home", "unit_key", unique=True, postgresql_where=sa.text("is_home")),
    sa.Index("room_one_voice", "space_key", unique=True, postgresql_where=sa.text("is_voice")),
)

# What one id of a platform means: a room, or a channel that is never one.
PLATFORM_ADDRESS = sa.Table(
    "platform_address", METADATA,
    sa.Column("platform", CHAT_PLATFORM, primary_key=True),
    sa.Column("native_id", sa.Text, primary_key=True),
    sa.Column("use", sa.Text, nullable=False),
    sa.Column("room_key", sa.Text),
    sa.Column("is_main", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("space_key", sa.Text),
    # What the platform calls it, as last seen, and the category it stands in: '' for none,
    # empty when that is not known.
    sa.Column("name", sa.Text),
    sa.Column("category", sa.Text),
    sa.ForeignKeyConstraint(["room_key", "platform"], ["room.key", "room.platform"],
                            name="platform_address_room_fkey"),
    sa.ForeignKeyConstraint(["space_key", "platform"], ["space.key", "space.platform"],
                            name="platform_address_space_fkey"),
    sa.CheckConstraint("native_id <> '' AND native_id = btrim(native_id)",
                       name="ck_platform_address_native_id"),
    sa.CheckConstraint("use IN ('room', 'music', 'excluded')", name="ck_platform_address_use"),
    sa.CheckConstraint("(use = 'room') = (room_key IS NOT NULL)", name="ck_platform_address_room"),
    sa.CheckConstraint("(use = 'room') <> (space_key IS NOT NULL)",
                       name="ck_platform_address_space"),
    sa.CheckConstraint("use = 'room' OR NOT is_main", name="ck_platform_address_main"),
    sa.Index("address_one_main", "room_key", unique=True, postgresql_where=sa.text("is_main")),
    sa.Index("address_one_music", "space_key", unique=True,
             postgresql_where=sa.text("use = 'music'")),
)

# Which tool servers may be used where. A room's row wins over its space's; no row means no.
TOOL_PERMIT = sa.Table(
    "tool_permit", METADATA,
    sa.Column("resource_kind", sa.Text, primary_key=True),
    sa.Column("resource_key", sa.Text, primary_key=True),
    sa.Column("audience", sa.Text, primary_key=True),
    sa.Column("tool_server", sa.Text, primary_key=True),
    sa.Column("allowed", sa.Boolean, nullable=False),
    _operation("tool_permit"),
    sa.ForeignKeyConstraint(["resource_kind", "resource_key"], ["resource.kind", "resource.key"],
                            name="tool_permit_resource_fkey"),
    sa.CheckConstraint("audience IN ('group', 'private')", name="ck_tool_permit_audience"),
    sa.CheckConstraint("btrim(tool_server) <> ''", name="ck_tool_permit_tool_server"),
    sa.CheckConstraint(
        "audience = 'private' AND resource_kind = 'unit' "
        "OR audience = 'group' AND resource_kind IN ('space', 'room')",
        name="ck_tool_permit_place"),
)

# The erasing of a unit that is under way: empty before one begins and after it is done.
# What names the unit is read once and kept here, because the rows it was read from go too. The
# triggers of the append-only tables let a row go only while its unit stands here.
UNIT_ERASURE = sa.Table(
    "unit_erasure", METADATA,
    sa.Column("unit", sa.Text, primary_key=True),
    _texts("names"),
    _texts("rooms"),
    _texts("chats"),
    _texts("guilds"),
    # The registry's own keys, and what operations call them.
    _texts("keys"),
    _texts("handles"),
    # Of places that another unit had too: who had each from when until when, what each is called,
    # and the ids that a room of another platform has as well.
    sa.Column("stretches", pg.JSONB, nullable=False),
    sa.Column("spelled", pg.JSONB, nullable=False),
    _texts("doubled"),
    # How many rows of other units may repeat something, by their table.
    sa.Column("echoes", pg.JSONB, nullable=False),
    # Of all bytes its rows named, whoever else may name them too.
    _texts("hashes", server_default="{}"),
    sa.Column("erased", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("begun_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.now()),
)
