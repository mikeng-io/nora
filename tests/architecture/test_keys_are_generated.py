"""A primary key is generated and a foreign key points at it. What stood before the rule is a list
that only gets shorter."""

from __future__ import annotations

import json
import re
from pathlib import Path

import sqlalchemy as sa

from nora.infra.sql.metadata import generated_id
from nora.infra.sql.schema import METADATA

_BEFORE_THE_RULE = Path(__file__).with_name("chosen_key_baseline.json")

_HASH = "The hash of what the row describes."
_DECLARED = "A word the code declares."
_NOT_BY_THE_RULE = {
    "media_objects": _HASH,
    "small_copy": _HASH,
    "revision_blob": _HASH,
    "video_readings": _HASH,
    "setting": _DECLARED,
    "work_hold": _DECLARED,
    "audit_log_target": "A part of its entry: the first thing it was done to, the second.",
    "audit_log_count": "A part of its entry: one number for each sort of thing.",
    "tool_permit": "A part of its place: one row for each audience and tool server.",
    "model_price": "The name a provider gave its model, from a day on.",
}

#: What names a thing that may be gone while the row stays, so that no foreign key can hold it.
_OUTLIVES_IT = {("audit_log", "pass_id"), ("audit_log_target", "object_id")}

#: A column with such a name says which one of Nora's own things a row belongs to.
_NAMES_A_THING = re.compile(
    r"(^|_)(unit|person|room|space|resource|operation|pass|scope(?=_))(_ids?|_keys?)?$")
_NO_NAME = (sa.Boolean, sa.Integer, sa.DateTime)
_POINTS = re.compile(r"_ids?$")


def _generated(column: sa.Column) -> bool:
    """Whether the database makes the value, here or where the column points."""
    if column.foreign_keys:
        return any(_generated(key.column) for key in column.foreign_keys)
    default = getattr(column.server_default, "arg", "")
    return column.table.autoincrement_column is column or (
        isinstance(column.type, sa.Uuid) and "uuid" in str(default))


def _names_a_thing(column: sa.Column) -> bool:
    if column.name.endswith("_slug"):
        return True
    if isinstance(column.type, (sa.Uuid, sa.Integer)) and _POINTS.search(column.name):
        return True
    return bool(_NAMES_A_THING.search(column.name)) and not isinstance(column.type, _NO_NAME)


def _chosen_keys(metadata: sa.MetaData) -> dict[str, list[str]]:
    """By table: a primary key somebody chose, and the columns that name a thing by a word."""
    found = {}
    for name, table in sorted(metadata.tables.items()):
        key = list(table.primary_key.columns)
        chosen = name not in _NOT_BY_THE_RULE and not (key and all(map(_generated, key)))
        columns = [column.name for column in table.columns
                   if _names_a_thing(column) and not _generated(column) and key != [column]
                   and (name, column.name) not in _OUTLIVES_IT]
        if chosen or columns:
            found[name] = ["PRIMARY KEY"] * chosen + columns
    return found


def test_no_new_key_is_chosen() -> None:
    before = json.loads(_BEFORE_THE_RULE.read_text(encoding="utf-8"))
    now = _chosen_keys(METADATA)
    new = {table: added for table, what in now.items()
           if (added := [one for one in what if one not in before.get(table, [])])}
    assert not new, (
        "a primary key is `id uuid DEFAULT uuidv7()`, and a column that names a unit, a person, "
        f"a room, an operation or a pass has a foreign key to such an id: {new}")
    gone = {table: left for table, what in before.items()
            if (left := [one for one in what if one not in now.get(table, [])])}
    assert not gone, f"these follow the rule now; take them out of {_BEFORE_THE_RULE.name}: {gone}"


def test_what_the_rule_refuses_and_what_it_lets_pass() -> None:
    metadata = sa.MetaData()

    def table(name: str, *columns: sa.Column) -> None:
        sa.Table(name, metadata, *columns)

    def own_id() -> sa.Column:
        return sa.Column("id", sa.Uuid, primary_key=True, server_default=generated_id())

    table("thing", own_id(), sa.Column("slug", sa.Text, unique=True))
    table("numbered", sa.Column("id", sa.BigInteger, primary_key=True))
    table("part", sa.Column("id", sa.ForeignKey("thing.id"), primary_key=True))
    table("joined", sa.Column("thing_id", sa.ForeignKey("thing.id"), primary_key=True),
          sa.Column("part_id", sa.ForeignKey("part.id"), primary_key=True))
    table("asked", own_id(), sa.Column("unit_id", sa.ForeignKey("part.id")),
          sa.Column("is_room", sa.Boolean), sa.Column("scope", sa.Text))
    assert _chosen_keys(metadata) == {}

    table("by_word", sa.Column("unit", sa.Text, primary_key=True))
    table("partly", sa.Column("thing_id", sa.ForeignKey("thing.id"), primary_key=True),
          sa.Column("day", sa.Date, primary_key=True))
    table("keyless", sa.Column("text", sa.Text))
    table("by_slug", own_id(), sa.Column("unit_key", sa.ForeignKey("thing.slug")),
          sa.Column("origin_room", sa.Text), sa.Column("scope_id", sa.Text),
          sa.Column("person_ids", sa.ARRAY(sa.Text)))
    table("unmade", sa.Column("id", sa.Uuid, primary_key=True))
    table("loose", own_id(), sa.Column("unit_id", sa.Uuid), sa.Column("song_id", sa.Uuid),
          sa.Column("message_id", sa.BigInteger), sa.Column("group_slug", sa.Text))
    assert _chosen_keys(metadata) == {
        "by_word": ["PRIMARY KEY"], "partly": ["PRIMARY KEY"], "keyless": ["PRIMARY KEY"],
        "by_slug": ["unit_key", "origin_room", "scope_id", "person_ids"],
        "unmade": ["PRIMARY KEY"],
        "loose": ["unit_id", "song_id", "message_id", "group_slug"]}
