"""The instance is the top of the resource tree, and two actions stand on it alone.

It takes the place of the workspaces. Nothing is moved, for that could give somebody a right or
lose a deny: what stands on one stops the migration before it changes anything.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0231_instance"
down_revision = "0230_model_usage"
branch_labels = None
depends_on = None

_ACTIONS = "'speak','view','direct','manage_members','manage_grants'"
_OWN_ACTIONS = "'manage_settings','manage_credentials'"
_SCOPED = ("managed_membership", "managed_observation", "managed_scoped_name")
_STATEMENTS = "SELECT resource_key FROM access_statement WHERE resource_kind = :top"
_MEMBERS = ("SELECT scope_id FROM managed_membership "
            "WHERE scope_kind = :top AND state = 'member'")
_NICKNAMES = "SELECT scope_id FROM managed_scoped_name WHERE scope_kind = :top"
_UNFINISHED = """
    SELECT place->>'id' FROM managed_operation, LATERAL (VALUES (snapshot->'target_scope'),
        (snapshot->'scope'), (snapshot->'profile_scope')) AS named(place)
    WHERE state <> 'complete' AND place->>'kind' = :top
"""


def _refuse_what_stands(top: str, asked: dict[str, str], why: str) -> None:
    found = [
        f"{count} {what} on {top} {key!r}"
        for what, sql in asked.items()
        for key, count in op.get_bind().execute(sa.text(
            f"SELECT key, count(*) FROM ({sql}) AS held(key) GROUP BY 1 ORDER BY 1"),  # noqa: S608
            {"top": top}).tuples()]
    if found:
        raise RuntimeError(f"{', '.join(found)}: {why}. Nothing was changed; see "
                           "docs/operations/backup-and-upgrade.md")


def _change_top(top: str, to: str, actions: str) -> None:
    """What is left on the old top says nothing: who has left, and how fresh a list was."""
    for table in _SCOPED:
        op.drop_constraint(f"ck_{table}_scope_kind", table, type_="check")
    for name in ("action", "resource_kind", "direct_resource"):
        op.drop_constraint(f"ck_access_statement_{name}", "access_statement", type_="check")
    op.execute(f"DELETE FROM managed_membership WHERE scope_kind = '{top}' AND state <> 'member'")  # noqa: S608
    for table in ("managed_membership_support", "managed_observation"):
        op.execute(f"DELETE FROM {table} WHERE scope_kind = '{top}'")  # noqa: S608
    for table in _SCOPED:
        op.create_check_constraint(
            f"ck_{table}_scope_kind", table, f"scope_kind IN ('{to}','unit','space','room')")
    op.create_check_constraint(
        "ck_access_statement_action", "access_statement", f"action IN ({actions},'delegate')")
    op.create_check_constraint(
        "ck_access_statement_resource_kind", "access_statement",
        f"resource_kind IN ('{to}','unit','space','group_room')")
    op.create_check_constraint(
        "ck_access_statement_direct_resource", "access_statement",
        "action <> 'direct' OR (effect = 'allow' AND resource_kind = 'unit') "
        f"OR (effect = 'deny' AND resource_kind IN ('unit','{to}'))")


def _call_the_instance(key: str) -> None:
    """The registry's rows, if there are any: nothing refers to the instance's own row."""
    op.execute(f"UPDATE resource SET key = '{key}' WHERE kind = 'instance' AND key <> '{key}'")  # noqa: S608


def upgrade() -> None:
    _refuse_what_stands("workspace", {
        "statement(s)": _STATEMENTS, "member(s)": _MEMBERS, "nickname(s)": _NICKNAMES,
        "unfinished change(s)": _UNFINISHED,
    }, "there are no workspaces any more, so give it on the units with the release before this one "
       "and take it back there")
    _change_top("workspace", "instance", f"{_ACTIONS},{_OWN_ACTIONS}")
    op.create_check_constraint(
        "ck_access_statement_instance_action", "access_statement",
        f"action NOT IN ({_OWN_ACTIONS}) OR resource_kind = 'instance'")
    _call_the_instance("instance")


def downgrade() -> None:
    """What is allowed on the instance goes, which lets nobody in; a deny there stops this. The
    guide names the one workspace of `policy.toml` as this names the registry's row."""
    _refuse_what_stands("instance", {
        "deny statement(s)": f"{_STATEMENTS} AND effect = 'deny'",
        "unfinished change(s)": _UNFINISHED,
    }, "the release before this one knows no instance, so with this one deny it on the units and "
       "take it back on the instance, or let the change finish")
    op.drop_constraint("ck_access_statement_instance_action", "access_statement", type_="check")
    op.execute("DELETE FROM access_statement WHERE resource_kind = 'instance' AND effect = 'allow'")
    op.execute("DELETE FROM managed_scoped_name WHERE scope_kind = 'instance'")
    op.execute("DELETE FROM managed_membership WHERE scope_kind = 'instance'")
    _change_top("instance", "workspace", _ACTIONS)
    _call_the_instance("default")
