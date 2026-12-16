"""Record source, fixture and selector provenance in graph query receipts."""

import json
import os
import subprocess
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from hashlib import file_digest, sha256
from pathlib import Path

import pytest

from nora.infra.sql.migrations_runner import head_revision

_ROOT = Path(__file__).resolve().parents[2]
_TEMPLATES: ContextVar[dict[str, str] | None] = ContextVar("graph_receipt_templates", default=None)


def used_graph_template(name: str, digest: str) -> None:
    templates = _TEMPLATES.get()
    if templates is not None:
        templates[name] = digest


def _git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args], cwd=_ROOT, timeout=20)  # noqa: S603


def _tree() -> dict[str, str | bool | None]:
    commit = _git("rev-parse", "HEAD").decode().strip()
    status = _git("status", "--porcelain", "-z", "--untracked-files=all")
    if not status:
        return {"commit_sha": commit, "tree_clean": True, "diff_sha256": None}
    dirty = sha256(_git("diff", "--binary", "HEAD") + b"\0" + status)
    for name in _git("ls-files", "--others", "--exclude-standard", "-z").split(b"\0"):
        if name:
            path = _ROOT / os.fsdecode(name)
            dirty.update(name + b"\0")
            if path.is_symlink():
                dirty.update(os.fsencode(os.readlink(path)))
            elif path.is_file():
                with path.open("rb") as file:
                    dirty.update(file_digest(file, "sha256").digest())
    return {"commit_sha": commit, "tree_clean": False, "diff_sha256": dirty.hexdigest()}


@pytest.fixture
def graph_query_provenance(request, record_property, pg_template):
    from tests.fixtures.graph_query_templates import fixture_digest

    started = datetime.now(UTC).isoformat()
    tree = _tree()
    templates: dict[str, str] = {}
    token = _TEMPLATES.set(templates)
    try:
        yield
    finally:
        _TEMPLATES.reset(token)
        end = _tree()
        if not templates:
            templates[pg_template] = fixture_digest("session-postgres", head_revision())
        properties = tree | {
            "tree_clean": bool(tree["tree_clean"]) and tree == end,
            "diff_sha256": tree["diff_sha256"] or end["diff_sha256"],
            "tree_after": end,
            "utc_started": started,
            "gate_argv": json.loads(os.environ.get("NORA_PYTEST_GATE_ARGV", "null")),
            "executed_argv": sys.orig_argv,
            "selector": request.node.nodeid,
            "templates": templates,
        }
        for name, value in properties.items():
            record_property(name, json.dumps(value, sort_keys=True))
