"""Every connection to Nora's database is made by its owner, so none misses the server check."""

from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
OWNER = "nora/infra/sql/engine.py"
#: Reads the disposable test server's own counters; it never holds Nora's address.
_TEST_SERVER_ONLY = {"scripts/pytest_cost.py"}
#: The bridges in other languages, and how many times each opens the same address.
_OTHER_LANGUAGES = {"deploy/instagram-bridge/internal/bridge/actionstore.go": 1,
                    "deploy/whatsapp-bridge/bridge.js": 1}
_DRIVERS = {"asyncpg", "psycopg", "psycopg2", "psycopg_pool"}
_CONSTRUCTORS = {"create_engine", "create_async_engine", "engine_from_config",
                 "async_engine_from_config", "create_mock_engine"}
_GO_OPENS = re.compile(r"\bpgxpool\.New|\bpgx\.Connect|\bsql\.Open\(")
_NODE_DRIVER = re.compile(r"""(?:from|import|require\(|import\()\s*['"]pg(?:-pool)?['"]""")
_NODE_OPENS = re.compile(r"\bnew\s+(?:[\w.]+\.)?(?:Pool|Client)\b")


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


def _opens(name: str, text: str) -> int:
    """How often a Go or Node file opens a database; a Node file that only loads the driver, 1."""
    if name.endswith(".go"):
        return len(_GO_OPENS.findall(text))
    return max(1, len(_NODE_OPENS.findall(text))) if _NODE_DRIVER.search(text) else 0


def test_only_the_owner_makes_a_database_connection():
    names = _tracked("nora/*.py", "plugins/*.py", "evals/*.py", "deploy/*.py", "scripts/*.py")
    assert any(name.startswith("plugins/") for name in names)
    found = {name for name in names
             if _makes_a_connection(ast.parse((ROOT / name).read_text(encoding="utf-8")))}
    assert found == {OWNER} | _TEST_SERVER_ONLY


def test_each_bridge_in_another_language_has_its_one_known_pool():
    found = {name: count
             for name in _tracked("deploy/*.go", "deploy/*.js", "deploy/*.mjs", "deploy/*.ts")
             if not re.search(r"_test\.go$|\.test\.m?js$|\.test\.ts$", name)
             and (count := _opens(name, (ROOT / name).read_text(encoding="utf-8")))}
    assert found == _OTHER_LANGUAGES


@pytest.mark.parametrize(("name", "text", "count"), [
    ("a.js", "const { Pool } = await import(\"pg\"); new Pool({})", 1),
    ("a.js", "import pg from 'pg'; new pg.Pool({}); new pg.Client({})", 2),
    ("a.js", "import 'pg'", 1),
    ("a.js", "import { Client } from 'discord.js'; new Client({})", 0),
    ("a.go", "pgxpool.New(ctx, a); pgxpool.NewWithConfig(ctx, b)", 2),
])
def test_each_way_to_open_a_database_in_another_language_is_counted(name, text, count):
    assert _opens(name, text) == count
