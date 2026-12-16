"""Install graph storage and migrate the registry-era rows in one transaction.

The companion contains the former upgrades in execution order, including the
history rewrites, data moves and readiness checks. There are no graph writers
before this revision. An interrupted upgrade can retry from the registry.
"""

from pathlib import Path

from alembic import op

revision = "0165_cognitive_graph_cutover"
down_revision = "0164_resource_registry"
branch_labels = None
depends_on = None

_SQL = Path(__file__).with_suffix(".sql")


def upgrade() -> None:
    config = op.get_context().config
    preparing = config is not None and config.attributes.get("prepare_search_room_key")
    op.execute("SET LOCAL nora.prepare_graph = 'on'" if preparing
               else "SET LOCAL nora.prepare_graph = 'off'")
    # The driver treats percent signs in PL/pgSQL format strings as placeholders.
    op.get_bind().exec_driver_sql(_SQL.read_text(encoding="utf-8").replace("%", "%%"))


def downgrade() -> None:
    raise RuntimeError("Graph cutover is irreversible. Restore the pre-cutover backup.")
