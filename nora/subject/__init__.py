"""Obtain the production dependency graph for every evaluation. Callers specify external conditions
only because injecting collaborators lets suites drift. This layer sits above the application so
the application cannot depend on its measurement."""

from __future__ import annotations

from nora.memory import decode_time_trigger

from .knowledge import (
    Knowledge,
    Message,
    Spawned,
    Written,
    deliver,
    heard,
    know,
    last_row_id,
    settle,
    silent_failures,
    watch,
)
from .model_gateway import ModelGateway
from .obtain import (
    DEFAULT_ROOM,
    UNRESOLVED,
    Subject,
    SubjectSpec,
    config_default,
    config_member_of_runtime_map,
    obtain,
)
from .run_id import new_run_id
from .sandbox import (
    Sandboxed,
    SharedDatabaseMutatedError,
    SharedDatabaseVersions,
    SourceRevisionMismatchError,
    as_knowledge,
    assert_shared_databases_unchanged,
    close_private_blank_templates,
    refuse_if_source_diverges_from_head,
    restored_room,
    sandbox_as_of,
    sandbox_database,
    sandbox_from_snapshot,
    seed_documents,
    shared_database_versions,
    sweep_stale_private_blank_templates,
)
from .sandbox_index import (
    COVERAGE_FLOOR,
    EMBEDDER_FROM_HOST,
    Coverage,
    GraphIndexRefusedError,
    IndexCache,
    SandboxIndex,
    check_served_model,
    index_sandbox,
    source_coverage,
)

__all__ = [
    "COVERAGE_FLOOR",
    "DEFAULT_ROOM",
    "EMBEDDER_FROM_HOST",
    "UNRESOLVED",
    "Coverage",
    "GraphIndexRefusedError",
    "IndexCache",
    "Knowledge",
    "Message",
    "ModelGateway",
    "SandboxIndex",
    "Sandboxed",
    "SharedDatabaseMutatedError",
    "SharedDatabaseVersions",
    "SourceRevisionMismatchError",
    "Spawned",
    "Subject",
    "SubjectSpec",
    "Written",
    "as_knowledge",
    "assert_shared_databases_unchanged",
    "check_served_model",
    "close_private_blank_templates",
    "config_default",
    "config_member_of_runtime_map",
    "decode_time_trigger",
    "deliver",
    "heard",
    "index_sandbox",
    "know",
    "last_row_id",
    "new_run_id",
    "obtain",
    "refuse_if_source_diverges_from_head",
    "restored_room",
    "sandbox_as_of",
    "sandbox_database",
    "sandbox_from_snapshot",
    "seed_documents",
    "settle",
    "shared_database_versions",
    "silent_failures",
    "source_coverage",
    "sweep_stale_private_blank_templates",
    "watch",
]
