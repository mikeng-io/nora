"""Every connection to Nora's database is made by its owner, so none misses the server check."""

from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OWNER = "nora/infra/sql/engine.py"
#: Reads the disposable test server's own counters; it never holds Nora's address.
_TEST_SERVER_ONLY = {"scripts/pytest_cost.py"}
#: The bridges in other languages: one pool each, over the same address.
_OTHER_LANGUAGES = {"deploy/instagram-bridge/internal/bridge/actionstore.go",
                    "deploy/whatsapp-bridge/bridge.js"}
_DRIVERS = {"asyncpg", "psycopg", "psycopg2", "psycopg_pool"}
_CONSTRUCTORS = {"create_engine", "create_async_engine", "engine_from_config",
                 "async_engine_from_config", "create_mock_engine"}
_OTHER_POOL = re.compile(
    r"""\bpgxpool\.New|\bpgx\.Connect|\bsql\.Open\(|(?:from |require\()['"]pg['"]""")


def _tracked(*patterns: str) -> list[str]:
    listed = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "-z", *patterns],  # noqa: S603
                            cwd=ROOT, check=True, capture_output=True, text=True).stdout
    return [name for name in listed.split("\0") if name and (ROOT / name).is_file()]


def _makes_a_connection(tree: ast.AST) -> bool:
    """Whether a module can open one: it imports a driver or names an engine constructor."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            names = {(node.module or "").split(".")[0]} | {alias.name for alias in node.names}
        elif isinstance(node, ast.Attribute):
            names = {node.attr} & _CONSTRUCTORS
        else:
            continue
        if names & (_DRIVERS | _CONSTRUCTORS):
            return True
    return False


def test_only_the_owner_makes_a_database_connection():
    found = {name for name in _tracked("nora/*.py", "evals/*.py", "deploy/*.py", "scripts/*.py")
             if _makes_a_connection(ast.parse((ROOT / name).read_text(encoding="utf-8")))}
    assert found == {OWNER} | _TEST_SERVER_ONLY


def test_each_bridge_in_another_language_has_its_one_known_pool():
    found = {name for name in _tracked("deploy/*.go", "deploy/*.js", "deploy/*.mjs", "deploy/*.ts")
             if not re.search(r"_test\.go$|\.test\.m?js$|\.test\.ts$", name)
             and _OTHER_POOL.search((ROOT / name).read_text(encoding="utf-8"))}
    assert found == _OTHER_LANGUAGES
