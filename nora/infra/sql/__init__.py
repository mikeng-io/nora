"""Expose the PostgreSQL schema, engine, record store and migration operations through the
package root.
"""

# Registers the tables of the Cognitive Graph and of the modules named here on METADATA;
# the import is the wiring.
from nora.infra.sql import cognitive_graph_schema as cognitive_graph_schema
from nora.infra.sql import features as features
from nora.infra.sql import relinks as relinks
from nora.infra.sql import room_names as room_names
from nora.infra.sql import room_roster as room_roster
from nora.infra.sql import schema_credentials as schema_credentials
from nora.infra.sql.engine import (
    DatabaseRefusedError,
    create_readonly_sql_engine,
    create_sql_engine,
)
from nora.infra.sql.migrations_runner import (
    SourceRevisionMismatchError,
    current_revision,
    head_revision,
    revision_is_known,
    run_migrations,
    stamp_head,
    start_database,
)
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import MESSAGES, METADATA

# Export stamp_head for operator use even without an application caller.
__all__ = [
    "MESSAGES",
    "METADATA",
    "DatabaseRefusedError",
    "SourceRevisionMismatchError",
    "SqlRecordStore",
    "create_readonly_sql_engine",
    "create_sql_engine",
    "current_revision",
    "head_revision",
    "revision_is_known",
    "run_migrations",
    "stamp_head",
    "start_database",
]
