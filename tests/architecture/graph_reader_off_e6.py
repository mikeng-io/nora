"""Prove that a pinned read has no E6 binding."""

import ast
from collections import Counter
from collections.abc import Callable
from functools import cache

from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.surface import ToolScope
from nora.memory.adapters.tools.wake import WAKE_TOOLS
from tests.architecture.graph_reader_composed_guards import node_fingerprint
from tests.architecture.graph_reader_scan import Site, _fingerprint, _scoped_nodes, _symbols
from tests.architecture.test_graph_restore_copy_boundary import _references, production_modules


def reachable_from_e6(entry: dict) -> bool:
    reach = entry.get("reachable_from")
    if reach is None:
        return True
    if not reach:
        assert entry["proof"], entry
        return False
    for path in reach:
        occasion, _, tool = path.partition(":")
        if occasion == "tool":
            assert tool in NATIVE_TOOLS, (path, entry)
            if any(ToolScope(platform=platform).admits(tool) for platform in ("signal", "discord")):
                return True
        elif occasion == "wake-tool":
            assert tool in NATIVE_TOOLS, (path, entry)
            if tool in WAKE_TOOLS:
                return True
        else:
            assert path in {"pass", "replay", "review", "eval-evidence"}, path
            return True
    return False


_ASSESS_CLI = {
    ("nora.app.assess_dq.rollup_rebuild_divergence", "nora.app.assess_dq.run_deterministic_checks"),
    ("nora.app.assess_dq.run_deterministic_checks", "nora.app.assess_run.run_nightly"),
    ("nora.app.assess_run.run_nightly", "nora.app.cli.cmd_assess_run_nightly"),
    ("nora.app.cli.cmd_assess_run_nightly", "nora.app.cli.add_subcommands"),
    ("nora.app.cli.add_subcommands", "nora.__main__.build_parser"),
    ("nora.__main__.build_parser", "nora.__main__.main"),
    ("nora.__main__.main", "nora.__main__.<module>"),
}
_FRONTIER = "nora.infra.sql.projection_time"
_ANALYTICS = "nora.analytics.__main__"
_FRONTIER_SITES = {
    ("_platform_frontier", "539b081e3f14824016cf"),
    ("_platform_frontier", "923dcfdb650a3c001165"),
    ("_platform_frontier", "bcdcefc8a190ee4ebb57"),
    ("_platform_frontier", "f89cd6293e10406032a1"),
}
_SNAPSHOT_PLAN = Site("nora.infra.sql.snapshot_at", "plan", "5cbe381660bb6fad9ff9")
F2_CLI_SITES = frozenset(
    {Site(_FRONTIER, symbol, fingerprint) for symbol, fingerprint in _FRONTIER_SITES}
    | {_SNAPSHOT_PLAN}
)
F2_CLI_TRACE = "F2 real-entry cross-check, 19 passed, zero site hits"


def off_path_trace(site: Site) -> str:
    if site in F2_CLI_SITES:
        return F2_CLI_TRACE
    return "B4 real-entry cross-check, 113 passed, zero site hits"


@cache
def _reference_counts(targets: frozenset[str]) -> Counter[tuple[str, str]]:
    references: Counter[tuple[str, str]] = Counter()
    names = (*{target.rsplit(".", 1)[-1] for target in targets}, "getattr")
    for module, package, tree in production_modules(tuple(sorted(names))):
        references.update(_references(module, package, tree, set(targets)))
    return references


def _assess_cli_only(load: Callable[[str], str | None]) -> bool:
    targets = frozenset(target for target, _ in _ASSESS_CLI)
    return _reference_counts(targets) == Counter(dict.fromkeys(_ASSESS_CLI, 1)) and all(
        node_fingerprint(module, symbol, load) == proof for module, symbol, proof in (
            ("nora.app.cli", "cmd_assess_run_nightly", "c4a3fc4ea3d5c5ae8e68"),
            ("nora.app.cli", "add_subcommands", "1d8d7eae28e88b9fd473"),
            ("nora.__main__", "build_parser", "d46dc0e56581f0ca10c8"),
            ("nora.__main__", "main", "b0abfdb6560eeceee2d5"),
        )
    )


@cache
def _analytics_cli_only(load: Callable[[str], str | None]) -> bool:
    names = ("projection_time", "read_projection_frontier")
    ports: Counter[tuple[str, str, str]] = Counter()
    for module, _, tree in production_modules((*names, "getattr")):
        for owner, symbol in [(tree, "<module>"), *_symbols(tree)]:
            for node in _scoped_nodes(owner):
                if isinstance(node, ast.Attribute) and node.attr in names:
                    ports[module, symbol, node.attr] += 1
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                        and node.func.id == "getattr" and len(node.args) > 1
                        and isinstance(node.args[1], ast.Constant)
                        and node.args[1].value in names):
                    return False
    if ports != {
        (_ANALYTICS, "_tick", "projection_time"): 1,
        (_ANALYTICS, "_run_built", "projection_time"): 1,
        ("nora.analytics.runner", "RollupRunner.projection_time", "projection_time"): 1,
        ("nora.analytics.units", "UnitRollups.projection_time", "read_projection_frontier"): 1,
    }:
        return False
    links = {
        (f"{_ANALYTICS}.main", f"{_ANALYTICS}.<module>"),
        (f"{_ANALYTICS}._run", f"{_ANALYTICS}.main"),
        (f"{_ANALYTICS}._run_built", f"{_ANALYTICS}._run"),
        (f"{_ANALYTICS}._tick", f"{_ANALYTICS}._run_built"),
        (f"{_FRONTIER}.projection_time",
         "nora.infra.sql.rollups.SqlRollupStore.read_projection_frontier"),
        (f"{_FRONTIER}._healthy", f"{_FRONTIER}._presence_frontier"),
        (f"{_FRONTIER}._healthy", f"{_FRONTIER}._platform_frontier"),
        (f"{_FRONTIER}._platform_frontier", f"{_FRONTIER}.projection_time"),
        (f"{_FRONTIER}._presence_frontier", f"{_FRONTIER}.projection_time"),
    }
    references = _reference_counts(frozenset(target for target, _ in links))
    if references != Counter(dict.fromkeys(links, 1)):
        return False
    return all(node_fingerprint(_ANALYTICS, name, load) == digest for name, digest in (
        ("_tick", "d2d0a798715606b298a7"),
        ("_run_built", "cd4c398f7419b7b92746"),
        ("_run", "103ed855b4bfd74e6d78"),
        ("main", "3f38bb1b4f5be36a76b9"),
    ))


def _snapshot_cli_only(load: Callable[[str], str | None]) -> bool:
    links = {
        ("nora.infra.sql.snapshot_at.plan", "nora.app.cli.cmd_snapshot"),
        ("nora.app.cli.cmd_snapshot", "nora.app.cli.add_subcommands"),
        ("nora.app.cli.add_subcommands", "nora.__main__.build_parser"),
        ("nora.__main__.build_parser", "nora.__main__.main"),
        ("nora.__main__.main", "nora.__main__.<module>"),
    }
    return _reference_counts(frozenset(target for target, _ in links)) == Counter(
        dict.fromkeys(links, 1),
    ) and all(node_fingerprint(module, symbol, load) == proof for module, symbol, proof in (
        ("nora.app.cli", "cmd_snapshot", "d4ccb7d76a2cfbc0f559"),
        ("nora.app.cli", "add_subcommands", "1d8d7eae28e88b9fd473"),
        ("nora.__main__", "build_parser", "d46dc0e56581f0ca10c8"),
        ("nora.__main__", "main", "b0abfdb6560eeceee2d5"),
    ))


@cache
def _tool_log_has_no_recent_caller(load: Callable[[str], str | None]) -> bool:
    # This port requires `since`. Treat an unpacked or captured call as a
    # possible caller unless the transcript assembler proves its exact filter.
    module = "nora.infra.sql.tool_call_log"
    if node_fingerprint(module, "SqlToolCallLogStore.recent", load) != "dea87150c2a4ce03d969":
        return False
    transcript = "nora.agent.toolkit.transcript"
    if node_fingerprint(transcript, "_read_window", load) != "61e131a48b868f52f737":
        return False
    for caller, _, tree in production_modules(("recent",)):
        calls = {node.func: node for node in ast.walk(tree) if isinstance(node, ast.Call)}
        activity_fields = set()
        if caller == "nora.infra.sql.record_store":
            for owner, name in _symbols(tree):
                if (name == "SqlRecordStore.room_activity"
                        and _fingerprint(owner) == "b0052690dbe400c67a92"):
                    activity_fields.update(_scoped_nodes(owner))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "recent":
                if node in activity_fields and _fingerprint(node) == "dde560b267b0daf718f2":
                    continue  # An integer selected as `recent`, not a method reference.
                call = calls.get(node)
                could_supply_since = call is None or any(
                    keyword.arg in (None, "since") for keyword in call.keywords
                )
                transcript_filter = (caller == transcript and call is not None
                                     and _fingerprint(call) == "d380561aa9ca0500b270")
                if could_supply_since and not transcript_filter:
                    return False
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "getattr" and len(node.args) > 1
                    and isinstance(node.args[1], ast.Constant) and node.args[1].value == "recent"):
                return False
    return True


def is_off_e6(site: Site, load: Callable[[str], str | None]) -> bool:
    if site in F2_CLI_SITES:
        return _snapshot_cli_only(load) if site == _SNAPSHOT_PLAN else _analytics_cli_only(load)
    if site == Site(
        "nora.app.assess_dq", "rollup_rebuild_divergence._select", "35dea6547ef5a568e0e4",
    ):
        return _assess_cli_only(load)
    if site == Site(
        "nora.infra.sql.tool_call_log", "SqlToolCallLogStore.recent", "f1677fde15acf9e7a482",
    ):
        return _tool_log_has_no_recent_caller(load)
    return False
