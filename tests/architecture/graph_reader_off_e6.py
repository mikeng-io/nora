"""Prove absence of an E6 binding for specific legacy store implementations."""

import ast
from collections import Counter
from collections.abc import Callable
from functools import cache
from importlib.util import resolve_name

from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.surface import ToolScope
from nora.memory.adapters.tools.wake import WAKE_TOOLS
from tests.architecture.graph_reader_composed_guards import node_fingerprint
from tests.architecture.graph_reader_scan import Site, _fingerprint, _scoped_nodes, _symbols
from tests.architecture.test_graph_restore_copy_boundary import _references, production_modules

_LEGACY_IMPLEMENTATIONS = {
    "nora.infra.sql.notes": "SqlNoteStore",
    "nora.infra.sql.memory_graph": "SqlMemoryGraph",
}
_LEGACY_HELPERS = {
    "nora.infra.sql.notes": ("_revision_lineage", "_room_key_of"),
    "nora.infra.sql.memory_graph": (),
}
_STATE = "scripts.cognition_loop.state"
_SNAPSHOT_READS = {
    "nora.infra.sql.notes": {
        "SqlNoteStore.standing": "f8f1952f03682596f1c3",
        "_row_to_note": "a667a916dbf6f353ef30",
    },
    "nora.infra.sql.standing": {
        "SqlStandingStore.read_head": "cffa6b6da1cf6f6d7447",
        "SqlStandingStore.read": "5c17020f04ee3aebd677",
        "_standing": "643a472d87ec604189e8",
    },
}
_SPIKE = "scripts.memory_graph_spike"
_SPIKE_SOURCE = "a3c897ae500a66ad9f87"
SPIKE_SCOPE_REVIEW = "70ac3e92bfe583af7d47203638d62f4f667204d5"
SPIKE_SITES = frozenset({
    Site(_SPIKE, "cypher", "7e14a0329ef8269e866d"),
    Site(_SPIKE, "acts", "25c6c239d2d610fd2de6"),
    Site(_SPIKE, "acts", "a170cdef81a265b9d74c"),
    Site(_SPIKE, "rows", "1513a403e1d2bd6e4d34"),
})
SPIKE_TRACE = "Autonomous wake census: real snapshot and freeze, zero legacy spike calls"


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


def prove_spike_scope_discovery(sites: Counter[Site], load: Callable[[str], str | None]) -> None:
    source = load(_SPIKE)
    assert sites == Counter(dict.fromkeys(SPIKE_SITES, 1))
    assert source and _fingerprint(ast.parse(source)) == _SPIKE_SOURCE
_ASSESS_CLI = {
    ("nora.app.assess_dq.happened_place_mismatch", "nora.app.assess_dq.run_deterministic_checks"),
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
    ("_healthy", "9fb7719dc11bc6d0abf1"),
    ("_platform_frontier", "539b081e3f14824016cf"),
    ("_platform_frontier", "923dcfdb650a3c001165"),
    ("_platform_frontier", "bcdcefc8a190ee4ebb57"),
    ("_platform_frontier", "f89cd6293e10406032a1"),
    ("_presence_frontier", "539b081e3f14824016cf"),
}
_SNAPSHOT_PLAN = Site("nora.infra.sql.snapshot_at", "plan", "5cbe381660bb6fad9ff9")
F2_CLI_SITES = frozenset(
    {Site(_FRONTIER, symbol, fingerprint) for symbol, fingerprint in _FRONTIER_SITES}
    | {_SNAPSHOT_PLAN}
)
F2_CLI_TRACE = "F2 real-entry cross-check, 19 passed, zero site hits"
LEGACY_WALK_TRACE = "C real-entry cross-check, 114 passed, zero site hits"
LEGACY_WALK_SITES = frozenset({
    Site("nora.infra.sql.memory_graph", "SqlMemoryGraph.walk", "1513a403e1d2bd6e4d34"),
})


def off_path_trace(site: Site) -> str:
    if site in SPIKE_SITES:
        return SPIKE_TRACE
    if site in F2_CLI_SITES:
        return F2_CLI_TRACE
    if site in LEGACY_WALK_SITES:
        return LEGACY_WALK_TRACE
    return "B4 real-entry cross-check, 113 passed, zero site hits"


@cache
def _snapshot_reads_only(module: str, load: Callable[[str], str | None]) -> bool:
    return (
        node_fingerprint(_STATE, "snapshot", load) == "ab397a8ff00c1ca05988"
        and all(node_fingerprint(module, owner, load) == fingerprint
                for owner, fingerprint in _SNAPSHOT_READS.get(module, {}).items())
        and module in _SNAPSHOT_READS
    )


@cache
def _legacy_reader_is_off_path(module: str, load: Callable[[str], str | None]) -> bool:
    implementation = _LEGACY_IMPLEMENTATIONS[module]
    origins = {module, "nora.infra.sql"}
    targets = {f"{origin}.{implementation}" for origin in origins}
    needles = (implementation, *_LEGACY_HELPERS[module], "import *", "getattr")
    for caller, package, tree in production_modules(needles):
        references = _references(caller, package, tree, targets)
        snapshot = (
            caller == _STATE and references == {
                (f"{module}.{implementation}", f"{_STATE}.snapshot"): 1,
            } and _snapshot_reads_only(module, load)
        )
        if not snapshot and any(
            not owner.startswith(f"{module}.{implementation}.") for _, owner in references
        ):
            return False
        if caller != module and _references(caller, package, tree, {
            f"{module}.{name}" for name in _LEGACY_HELPERS[module]
        }):
            return False
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            origin = resolve_name("." * node.level + (node.module or ""), package)
            if origin not in origins:
                continue
            names = Counter(alias.name for alias in node.names)
            if snapshot and origin == module:
                names[implementation] -= 1
            if names[implementation] > 0 or names["*"]:
                return False
    return True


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
            ("nora.app.cli", "add_subcommands", "40c17e2c5a61d2939427"),
            ("nora.__main__", "build_parser", "69cf8853b3577060d0b1"),
            ("nora.__main__", "main", "c1d51ef6b7963f2e171b"),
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
        ("_tick", "42d3db975ab00683faba"),
        ("_run_built", "b032be5c944ba2b47ccf"),
        ("_run", "524ab99efd9f3ed0cc62"),
        ("main", "3aa746f9ce007951e3ef"),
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
        ("nora.app.cli", "cmd_snapshot", "319e52a559599e2fde2e"),
        ("nora.app.cli", "add_subcommands", "40c17e2c5a61d2939427"),
        ("nora.__main__", "build_parser", "69cf8853b3577060d0b1"),
        ("nora.__main__", "main", "c1d51ef6b7963f2e171b"),
    ))


def _legacy_standing_read_only(load: Callable[[str], str | None]) -> bool:
    target = "nora.infra.sql.standing.SqlStandingStore"
    helper = "nora.infra.sql.standing._derived"
    # This exact caller constructs a local store, reads history, and never
    # exposes the instance or calls write, which is the only _derived path.
    return _reference_counts(frozenset({target, helper})) == {
        (target, "nora.infra.sql.snapshot.snapshot"): 1,
        (target, f"{_STATE}.snapshot"): 1,
        (helper, "nora.infra.sql.standing.SqlStandingStore.write"): 2,
    } and (
        node_fingerprint("nora.infra.sql.snapshot", "snapshot", load) == "575dda5b79968ee2b5a7"
        and _snapshot_reads_only("nora.infra.sql.standing", load)
    )


def is_uncomposed_legacy_reader(site: Site, load: Callable[[str], str | None]) -> bool:
    candidates = {
        Site("nora.infra.sql.notes", "_revision_lineage", "0302c76480f2b0f1ff4c"),
        Site("nora.infra.sql.notes", "_room_key_of", "4aed377bf2331c282e33"),
        *LEGACY_WALK_SITES,
    }
    return site in candidates and _legacy_reader_is_off_path(site.module, load)


@cache
def _spike_graph_reads_are_disconnected(load: Callable[[str], str | None]) -> bool:
    members = ("rows", "acts", "cypher", "sql_answer", "age_comparison")
    refs = _reference_counts(frozenset(f"{_SPIKE}.{member}" for member in members))
    # The two stratify references load the rows parameter.
    return refs == {
        (f"{_SPIKE}.cypher", f"{_SPIKE}.age_comparison"): 4,
        (f"{_SPIKE}.sql_answer", f"{_SPIKE}.age_comparison"): 3,
        (f"{_SPIKE}.rows", f"{_SPIKE}.stratify"): 2,
        (f"{_SPIKE}.rows", f"{_SPIKE}.acts"): 2,
        (f"{_SPIKE}.rows", f"{_SPIKE}.sql_answer"): 1,
        (f"{_SPIKE}.rows", f"{_SPIKE}.age_comparison"): 1,
    } and bool((source := load(_SPIKE)) and _fingerprint(ast.parse(source)) == _SPIKE_SOURCE)


@cache
def _tool_log_has_no_recent_caller(load: Callable[[str], str | None]) -> bool:
    # This port requires `since`. Treat an unpacked or captured call as a
    # possible caller unless the transcript assembler proves its exact filter.
    module = "nora.infra.sql.tool_call_log"
    if node_fingerprint(module, "SqlToolCallLogStore.recent", load) != "dea87150c2a4ce03d969":
        return False
    transcript = "nora.agent.toolkit.transcript"
    if node_fingerprint(transcript, "_read_window", load) != "1ae277da89b4a6da293e":
        return False
    for caller, _, tree in production_modules(("recent",)):
        calls = {node.func: node for node in ast.walk(tree) if isinstance(node, ast.Call)}
        activity_fields = set()
        if caller == "nora.infra.sql.audit":
            for owner, name in _symbols(tree):
                if (name == "SqlRecordStore.room_activity"
                        and _fingerprint(owner) == "f8b67126da6544ee3a01"):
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
    if site in SPIKE_SITES:
        return _spike_graph_reads_are_disconnected(load)
    if site in F2_CLI_SITES:
        return _snapshot_cli_only(load) if site == _SNAPSHOT_PLAN else _analytics_cli_only(load)
    if is_uncomposed_legacy_reader(site, load):
        return True
    if site in {
        Site("nora.app.assess_dq", "happened_place_mismatch", "17e730e7d3bc5bad68db"),
        Site("nora.app.assess_dq", "rollup_rebuild_divergence._select", "35dea6547ef5a568e0e4"),
    }:
        return _assess_cli_only(load)
    if site == Site("nora.infra.sql.standing", "_derived", "45663beb3b0c474a044c"):
        return _legacy_standing_read_only(load)
    if site == Site(
        "nora.infra.sql.tool_call_log", "SqlToolCallLogStore.recent", "f1677fde15acf9e7a482",
    ):
        return _tool_log_has_no_recent_caller(load)
    return False
