"""`scripts/` is repository tooling (checks, CI, release, hooks): it imports no Nora code or
database driver, `nora/` imports no `scripts`, and `nora/` entry points are the pinned ones.
Imports are read from the syntax tree. The three pinned lists only shrink and a stale pin
fails; each rule has a positive control on a temporary tree."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

_FORBIDDEN_IN_SCRIPTS = ("nora", "evals", "sqlalchemy", "asyncpg", "psycopg")

_SCRIPTS_MAY_IMPORT: frozenset[str] = frozenset(
    {
        "backfill_mention_people.py",
        "check_ory_clients.py",
        "check_ory_policy.py",
        "cognition_loop/accounting.py",
        "cognition_loop/cases.py",
        "cognition_loop/draft.py",
        "cognition_loop/egress.py",
        "cognition_loop/html.py",
        "cognition_loop/judges.py",
        "cognition_loop/rejudge.py",
        "cognition_loop/state.py",
        "cognition_loop/trajectory.py",
        "doctrine_check_labelled.py",
        "gen_pg_baseline.py",
        "google_auth.py",
        "ingest_self_asset.py",
        "managed_identity_handoff.py",
        "managed_operator_bootstrap.py",
        "measure_voice_tool_calls.py",
        "memory_graph_facts.py",
        "memory_graph_spike.py",
        "migrate_computer_unit_scope.py",
        "migrate_media_to_rustfs.py",
        "pytest_cost.py",
        "rebuild_room_rosters.py",
        "replay_presence_corpus.py",
        "snapshot_block_equivalence.py",
    }
)

_EVALS_MAY_IMPORT_SCRIPTS: frozenset[str] = frozenset(
    {
        "judge_controls.py",
        "rebuilt/autonomous_journey.py",
        "rebuilt/grading.py",
        "rebuilt/journey_manifest.py",
        "rebuilt/journey_turns.py",
        "rebuilt/journey_wakes.py",
        "report_html.py",
        "source.py",
    }
)

_NORA_MAIN_MODULES: frozenset[str] = frozenset(
    {
        "__main__.py",
        "analytics/__main__.py",
        "app/call_host_process.py",
        "app/public_door_process.py",
        "app/telegram_receiver.py",
        "infra/external_files/parse.py",
        "infra/social/__main__.py",
        "infra/social/session_probe/__main__.py",
        "infra/social/write_bridge_server.py",
        "infra/sql/graph_query_prepare.py",
        "media/adapters/learning_process.py",  # Learning, in a child of the running process.
        "media/adapters/small_copy_process.py",  # Decoding, in a child that can be killed.
        "memory/adapters/cutover.py",
        "memory/adapters/exposure_repair.py",
        "memory/adapters/register_stored.py",
        "presence/__main__.py",
        "subject/backfill.py",
    }
)


def _py_files(tree: Path) -> list[Path]:
    return sorted(p for p in tree.rglob("*.py") if "__pycache__" not in p.parts)


def _imported_roots(path: Path) -> set[str]:
    # Top-level package of every absolute import anywhere in the file, plus a
    # literal `importlib.import_module("x.y")` call.
    roots: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            roots.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
        elif (
            isinstance(node, ast.Call)
            and (
                (isinstance(node.func, ast.Attribute) and node.func.attr == "import_module")
                or (isinstance(node.func, ast.Name) and node.func.id == "import_module")
            )
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            roots.add(node.args[0].value.split(".")[0])
    return roots


def _has_main_block(path: Path) -> bool:
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if (
            isinstance(node, ast.If)
            and isinstance(node.test, ast.Compare)
            and isinstance(node.test.left, ast.Name)
            and node.test.left.id == "__name__"
            and any(
                isinstance(c, ast.Constant) and c.value == "__main__" for c in node.test.comparators
            )
        ):
            return True
    return False


def _rel(tree: Path, files: list[Path]) -> set[str]:
    return {p.relative_to(tree).as_posix() for p in files}


def importers(tree: Path, roots: tuple[str, ...]) -> set[str]:
    """Files under `tree` (relative paths) importing any of `roots`."""
    return _rel(tree, [p for p in _py_files(tree) if _imported_roots(p) & set(roots)])


def main_modules(tree: Path) -> set[str]:
    return _rel(tree, [p for p in _py_files(tree) if _has_main_block(p)])


def unpinned(found: set[str], pinned: frozenset[str]) -> set[str]:
    return found - pinned


def stale(found: set[str], pinned: frozenset[str]) -> set[str]:
    """Pinned entries that no longer need to be: the file is gone or is now clean."""
    return set(pinned) - found


def test_scripts_import_no_nora_code_or_database_driver() -> None:
    new = unpinned(importers(ROOT / "scripts", _FORBIDDEN_IN_SCRIPTS), _SCRIPTS_MAY_IMPORT)
    assert not new, (
        f"scripts/ file(s) import Nora code or a database driver: {sorted(new)}. "
        "scripts/ is repository tooling; put the logic in the area that owns it "
        "(evals/, nora/app, deploy/). See docs/engineering/code-standards.md."
    )


def test_nora_imports_no_scripts() -> None:
    bad = importers(ROOT / "nora", ("scripts",))
    assert not bad, f"nora/ imports scripts: {sorted(bad)}"


def test_evals_import_scripts_only_where_pinned() -> None:
    new = unpinned(importers(ROOT / "evals", ("scripts",)), _EVALS_MAY_IMPORT_SCRIPTS)
    assert not new, f"evals/ file(s) import scripts: {sorted(new)}"


def test_nora_main_blocks_are_the_pinned_ones() -> None:
    new = unpinned(main_modules(ROOT / "nora"), _NORA_MAIN_MODULES)
    assert not new, (
        f"nora/ module(s) with an `if __name__ == '__main__'` block: {sorted(new)}. "
        "Entry points are the pinned ones; a command for when Nora is down goes in nora/app."
    )


def test_no_pin_is_stale() -> None:
    gone = (
        stale(importers(ROOT / "scripts", _FORBIDDEN_IN_SCRIPTS), _SCRIPTS_MAY_IMPORT)
        | stale(importers(ROOT / "evals", ("scripts",)), _EVALS_MAY_IMPORT_SCRIPTS)
        | stale(main_modules(ROOT / "nora"), _NORA_MAIN_MODULES)
    )
    assert not gone, (
        f"pinned entries that no longer need to be there (the lists only shrink): {sorted(gone)}"
    )


# --- positive controls, on temporary trees -------------------------------------


def _write(tree: Path, name: str, body: str) -> None:
    (tree / name).parent.mkdir(parents=True, exist_ok=True)
    (tree / name).write_text(body, encoding="utf-8")


def test_control_every_import_form_is_seen_at_any_level(tmp_path: Path) -> None:
    _write(tmp_path, "a.py", "import nora.x.y\n")
    _write(tmp_path, "b.py", "from sqlalchemy import text\n")
    _write(tmp_path, "c.py", "def f():\n    import asyncpg\n")
    _write(tmp_path, "d.py", "import importlib\nimportlib.import_module('psycopg.rows')\n")
    _write(tmp_path, "e.py", "from evals.x import y\n")
    _write(tmp_path, "ok.py", "import os\nfrom . import nora\n# import nora\nx = 'import nora'\n")
    assert importers(tmp_path, _FORBIDDEN_IN_SCRIPTS) == {"a.py", "b.py", "c.py", "d.py", "e.py"}


def test_control_a_new_import_of_scripts_is_flagged(tmp_path: Path) -> None:
    _write(tmp_path, "m.py", "from scripts.pytest_gate import run\n")
    assert unpinned(importers(tmp_path, ("scripts",)), frozenset()) == {"m.py"}


def test_control_a_main_block_is_flagged(tmp_path: Path) -> None:
    _write(tmp_path, "tool.py", "def main(): ...\nif __name__ == '__main__':\n    main()\n")
    _write(tmp_path, "lib.py", "def main(): ...\n")
    assert unpinned(main_modules(tmp_path), frozenset()) == {"tool.py"}


def test_control_a_stale_pin_is_flagged(tmp_path: Path) -> None:
    _write(tmp_path, "clean.py", "import os\n")
    found = importers(tmp_path, _FORBIDDEN_IN_SCRIPTS)
    assert stale(found, frozenset({"clean.py", "deleted.py"})) == {"clean.py", "deleted.py"}
