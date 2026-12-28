"""Where a test of an older migration starts: just before the tables of old are dropped for good."""

from alembic import command
from alembic.script import ScriptDirectory

from nora.infra.sql.migrations_runner import alembic_config, sync_url_for

#: The revision under the drop. There is no way back over the drop itself.
BEFORE = str(ScriptDirectory.from_config(alembic_config("postgresql://")).get_revision(
    "0242_before_the_graph").down_revision)


def up_to_the_drop(url: str) -> None:
    """Migrate as far as a later downgrade can still leave from."""
    command.upgrade(alembic_config(sync_url_for(url)), BEFORE)
