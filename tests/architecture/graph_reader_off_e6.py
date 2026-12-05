"""Prove absence of an E6 binding for specific legacy store implementations."""

import ast
from collections import Counter
from collections.abc import Callable
from functools import cache
from importlib.util import resolve_name

from tests.architecture.graph_reader_composed_guards import node_fingerprint
from tests.architecture.graph_reader_scan import Site, _fingerprint, _scoped_nodes, _symbols
from tests.architecture.test_graph_restore_copy_boundary import _references, production_modules

_LEGACY_IMPLEMENTATIONS = {
    "nora.infra.sql.entries": "SqlEntryStore",
    "nora.infra.sql.notes": "SqlNoteStore",
    "nora.infra.sql.standing_ledger": "SqlStandingLedger",
}
_LEGACY_HELPERS = {
    "nora.infra.sql.entries": ("_citation_lineages",),
    "nora.infra.sql.notes": ("_revision_lineage", "_room_key_of"),
    "nora.infra.sql.standing_ledger": ("_evidence",),
}
_STANDING_LEDGER_PINS = {"5dabc217e93af14cfdd3", "982dedfa44a4f0160c3b", "eaff938e5d3c04b33b06"}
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


@cache
def _has_no_bound_reader(module: str) -> bool:
    implementation = _LEGACY_IMPLEMENTATIONS[module]
    origins = {module, "nora.infra.sql"}
    targets = {f"{origin}.{implementation}" for origin in origins}
    needles = (implementation, *_LEGACY_HELPERS[module], "import *", "getattr")
    for caller, package, tree in production_modules(needles):
        references = _references(caller, package, tree, targets)
        if any(not owner.startswith(f"{module}.{implementation}.") for _, owner in references):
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
            if caller == "nora.infra.sql" and module == "nora.infra.sql.entries":
                names[implementation] -= 1  # The package export never creates an instance.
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
            ("nora.app.cli", "cmd_assess_run_nightly", "530eb7fb32820127b2ba"),
            ("nora.app.cli", "add_subcommands", "ed22ea16a6f7326d7fa1"),
            ("nora.__main__", "build_parser", "a7d09872b1798a5a1b96"),
            ("nora.__main__", "main", "c1d51ef6b7963f2e171b"),
        )
    )


def _legacy_standing_read_only(load: Callable[[str], str | None]) -> bool:
    target = "nora.infra.sql.standing.SqlStandingStore"
    helper = "nora.infra.sql.standing._derived"
    # This exact caller constructs a local store, reads history, and never
    # exposes the instance or calls write, which is the only _derived path.
    return _reference_counts(frozenset({target, helper})) == {
        (target, "nora.infra.sql.snapshot.snapshot"): 1,
        (helper, "nora.infra.sql.standing.SqlStandingStore.write"): 2,
    } and node_fingerprint("nora.infra.sql.snapshot", "snapshot", load) == "be66ab04f2fc1f105219"


def is_uncomposed_legacy_reader(site: Site) -> bool:
    candidates = {
        Site("nora.infra.sql.entries", "_citation_lineages", "bdf4f13be46e2f325d9a"),
        Site("nora.infra.sql.notes", "_revision_lineage", "0302c76480f2b0f1ff4c"),
        Site("nora.infra.sql.notes", "_room_key_of", "4aed377bf2331c282e33"),
        *(Site("nora.infra.sql.standing_ledger", "_evidence", fp) for fp in _STANDING_LEDGER_PINS),
    }
    return site in candidates and _has_no_bound_reader(site.module)


@cache
def _tool_log_has_no_recent_caller(load: Callable[[str], str | None]) -> bool:
    # This port requires `since`. Treat an unpacked or captured call as a
    # possible caller unless the transcript assembler proves its exact filter.
    module = "nora.infra.sql.tool_call_log"
    if node_fingerprint(module, "SqlToolCallLogStore.recent", load) != "dea87150c2a4ce03d969":
        return False
    transcript = "nora.agent.toolkit.transcript"
    if node_fingerprint(transcript, "_read_window", load) != "d833f786e480dd870d31":
        return False
    for caller, _, tree in production_modules(("recent",)):
        calls = {node.func: node for node in ast.walk(tree) if isinstance(node, ast.Call)}
        activity_fields = set()
        if caller == "nora.infra.sql.audit":
            for owner, name in _symbols(tree):
                if (name == "SqlRecordStore.room_activity"
                        and _fingerprint(owner) == "a82795cf39cfd3019970"):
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
    if is_uncomposed_legacy_reader(site):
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
