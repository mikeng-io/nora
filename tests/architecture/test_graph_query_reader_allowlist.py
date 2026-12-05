"""One graph access boundary, with individually pinned legacy read sites."""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
from collections import Counter
from collections.abc import Callable
from functools import cache
from pathlib import Path

import pytest

from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.surface import ToolScope
from nora.memory.adapters.tools.wake import WAKE_HISTORY_TOOLS, WAKE_TOOLS
from tests.architecture.graph_reader_composed_guards import composed_guard_sites, node_fingerprint
from tests.architecture.graph_reader_off_e6 import is_off_e6
from tests.architecture.graph_reader_scan import (
    Site,
    _fingerprint,
    _guarded_builders,
    _scan,
    _scan_modules,
    _scan_revision,
    _scan_tree,
    _scoped_nodes,
    _statement_dependencies,
    _summaries,
    _symbols,
)
from tests.architecture.test_graph_restore_copy_boundary import (
    HISTORY_SPLIT_SOURCE,
    IDENTITY_SITE,
    TRUSTED_COPY_SITES,
    require_trusted_restore_copy_boundary,
)

_ROOT = Path(__file__).resolve().parents[2]
_PINS = Path(__file__).with_name("graph_query_reader_allowlist.json")
_OPEN = _PINS.with_name("graph_query_reader_open.json")
_BOOTSTRAP = "1c484a3ae2cf3ec4d9fbd6a11a76ca0a3bb49d2c"
_CENSUS_BASE = "24f5cbd92431af6c5e76fed9c1759df613d70221"
_CENSUS_MERGE = "483f18ffc2f954240875c0a929290619e90bd394"
_EXCUSES = {
    "write-lock", "write-base", "unregistered-intake", "operational-metadata",
    "trusted-restore-copy",
}
_REVOCATION_TABLES = {
    "forget_request", "graph_restore_revocation", "graph_claim_revocation",
    "graph_aggregate_revocation",
}
_STRUCTURAL_COLUMNS = {
    "id", "graph_id", "unit", "build_id", "subject_id", "place_id", "circle_id", "person_id",
    "owner_id", "platform", "conversation_id", "kind", "state", "table_name", "replaces",
    "src_id", "dst_id", "recorded_at", "asserted_at", "superseded_at", "hidden_at",
}
_STRUCTURAL_READ_COLUMNS = _STRUCTURAL_COLUMNS | {
    "account_key", "act_kind", "asserted_at", "claimed", "claimed_at", "claimant",
    "delivery_status", "ended_at", "event", "idempotency_key", "identities", "is_nora",
    "item_id", "network", "observed_at", "occurrence", "ordinal", "outcome", "pass",
    "pass_id", "person", "platform_message_id", "room", "scope", "sequence", "settled",
    "source", "source_kind", "status", "thread", "trigger_id", "ts", "type", "verdict",
}
_PROVENANCE_COLUMNS = {
    "origin_room", "writer", "occasion", "trace", "model", "rev_code", "rev_instruction",
    "rev_skill", "rev_config", "rev_identity", "rev_policy",
}
_NARROWED_PROJECTIONS = {
    Site("nora.infra.sql.act_item_planes", "executor_item_planes", "0eb41d02214f817ed50c"):
        _STRUCTURAL_READ_COLUMNS | _PROVENANCE_COLUMNS | {"executor"},
    Site("nora.memory.adapters.act_store", "SqlActStore._find", "3795c83b9883b896ff69"):
        _STRUCTURAL_READ_COLUMNS | {
            "executor", "destination", "authority_identity", "authority_intention",
            "origin_room", "guarantee",
        },
    Site("nora.memory.adapters.stored_aggregate_planes", "AggregatePlanes._platform_head",
         "2fbfbfa13d8482a32061"):
        _STRUCTURAL_READ_COLUMNS | {"object_ref", "exposure", "lineage", "excluded_identities"},
}
_HEALTH_TRANSITION = Site(
    "nora.infra.sql.source_health", "SqlSourceHealthLog.transitions", "5e57d49137b24ef1ea0b",
)
_MOBILITY_COVERAGE = Site(
    "nora.infra.sql.mobility", "SqlMobilityStore.unavailable_windows", "c7644bff89cec323ef07",
)
_DEBRIEF = "nora.memory.adapters.debrief_store"
_TRANSCRIPT_PAYLOAD = {
    Site(_DEBRIEF, "SqlDebriefStore.room_messages", "8db0df5405291a54d4e1"),
    Site(_DEBRIEF, "_room_transcript", "7166dcfc7f89a6774f88"),
}
_REWRITTEN_SEAMS = {
    "claim-family-revocations": "e4f59b713c2fc38f95bda385cf656b16572cdd8f",
    "debrief-transcript-fusion": "621968e3e7bc73cc453983f875c13d9de839616c",
    "replay-stimulus-constant": "c33fa5e2b5b129c03f26efbc4a3a14ad65852c67",
    "held-rollup-coverage": "31f1ace5e6fe36b0eb75c3417235e7a570982c97",
    "web-cache-revocations": "570545a947f86a8201fd53ab1650c5e08f94654f",
    "eval-outing-coverage": "d1f4212642e22ff0c7ed90efe9f6a0b13301d5f5",
    "social-source-revocations": "4601b33750c2f2721158c0d3fc75ff1f0e150974",
    "computer-audit-revocations": "07e06d7f50ebe1ec6055f07f3b178ef1b28c8c67",
    "edit-target-revocations": "955d193dd9fa88221643ad3306ef43a6fc39ff0b",
    "condition-witness-revocations": "33627ee9e1adffc37288b53f2a1ff54766d0a1e5",
    "saved-place-unit-revocations": "a31de9b17aeed136bb716f247798159000fe1e67",
    "delivery-evidence-revocations": "fbc17f8f743334208c6e3b9f5d86ab45098c2a23",
    "lesson-eval-revocations": "f001a69aa290678087d747964e523bddf8f7a68b",
    "observation-and-journey-revocations": "6d9e41a3a55efa98d574b6b27cf1259df79d53fc",
    "delivery-arbitration-revocations": "f5e5a4e36d7a09931ad492cb23fa950ba85fe0ec",
    "inline-search-prefix-backfill": "543b23c131edb25178200e9b745e21bf9ae9f927",
}


def _read_pins(raw: str) -> Counter[Site]:
    pins: Counter[Site] = Counter()
    for entry in json.loads(raw):
        site = Site(entry["module"], entry["symbol"], entry["fingerprint"])
        count = entry["count"]
        assert site not in pins and type(count) is int and count > 0, entry
        assert re.fullmatch(r"[0-9a-f]{20}", site.fingerprint), entry
        pins[site] = count
    return pins


def _engine_site(site: Site) -> bool:
    return (site.module, site.symbol) in _ENGINE_SQL_OWNERS


_ENGINE_SQL_OWNERS = (
    {
        ("nora.memory.adapters.query_engine_rows", name)
        for name in (
            "_as_of",
            "read_routes",
            "_row_revoked",
            "_live_rows",
            "_entity_has_successor",
            "_history_rows",
            "_structure_at_route",
            "read_live_structure",
            "live_route_statement",
            "read_known_live_rows",
        )
    }
    | {
        ("nora.memory.adapters.query_engine_session", name)
        for name in (
            "SqlGraphRead.entity_keys",
            "SqlGraphRead.message_keys",
            "SqlGraphRead.anchor_keys",
            "SqlGraphRead._anchor_rows",
            "SqlGraphRead.edge_batch",
        )
    }
    | {("nora.memory.adapters.query_engine_edges", name)
       for name in ("adjacent_ids", "adjacent_structure", "successor_keys")}
    | {
        ("nora.memory.adapters.query_engine_search", name)
        for name in (
            "lexical_candidates",
            "lexical_ids",
            "vector_ids",
            "_exact_vector_scope",
            "_approximate_vector_ids",
            "rerank_vector_ids",
        )
    }
    | {
        ("nora.memory.adapters.query_engine_ranges", name)
        for name in (
            "_about_items",
            "about_items",
            "enrichment_keys",
            "occurrence_counts",
            "room_item_ids",
            "standing_candidates",
            "preceding_verdict_ids",
        )
    }
    | {
        ("nora.memory.adapters.query_engine_review", name)
        for name in (
            "due_guesses",
            "_due_lessons",
            "lesson_evidence_ids",
            "audience_guess_ids",
        )
    }
    | {
        ("nora.memory.adapters.query_engine_replay", name)
        for name in (
            "ready_page",
            "ready_page_statement",
            "unavailable_inputs",
        )
    }
)


@cache
def _base_pins(ref: str, path: Path = _PINS) -> str:
    revision = subprocess.run(  # noqa: S603 — Git receives a ref, not a shell command.
        ["git", "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"],
        cwd=_ROOT,
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    ).stdout.strip()
    relative = path.relative_to(_ROOT)
    output = subprocess.run(  # noqa: S603 — the ref was resolved above.
        ["git", "show", f"{revision}:{relative}"],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        timeout=10,
    )
    if output.returncode == 0:
        return output.stdout
    if revision == _BOOTSTRAP:
        baseline = _bootstrap_pins()
        return baseline if path == _PINS else json.dumps(_open_entries(baseline))
    raise AssertionError(f"{ref} has no approved graph query reader baseline")


@cache
def _bootstrap_pins() -> str:
    raw = _PINS.with_name("graph_query_reader_bootstrap.json").read_text()
    prior = _scan_revision(_BOOTSTRAP)
    for entry in json.loads(raw):
        site = Site(entry["module"], entry["symbol"], entry["fingerprint"])
        if entry.get("census_omission"):
            sources = [_source_at(revision, site) for revision in (
                _CENSUS_BASE, _CENSUS_MERGE, _BOOTSTRAP,
            )]
            assert sources[0] and sources[0] == sources[1] == sources[2], site
        seam = entry.get("approved_rewrite")
        if seam is None:
            assert entry["count"] <= prior[site], site
            continue
        assert seam in _REWRITTEN_SEAMS, (site, seam)
        revision = _REWRITTEN_SEAMS[seam]
        before = _statement_occurrences(f"{revision}^1", site)
        after = _statement_occurrences(revision, site)
        if before and after == before:
            before = _module_site_occurrences(f"{revision}^1", site)
            after = _module_site_occurrences(revision, site)
        assert entry["count"] <= after - before, (site, seam)
    return raw


def _statement_occurrences(revision: str, site: Site) -> int:
    node = _node_at(revision, site)
    if node is None:
        return 0
    return sum(isinstance(call, ast.Call) and _fingerprint(call) == site.fingerprint
               for call in _scoped_nodes(node))


def _module_site_occurrences(revision: str, site: Site) -> int:
    source = _module_at(revision, site.module)
    if source is None:
        return 0
    return _scan_modules({site.module: ast.parse(source)})[site]


def _source_at(revision: str, site: Site) -> str | None:
    source = _module_at(revision, site.module)
    if source is None:
        return None
    node = _symbol_node(ast.parse(source), site.symbol)
    return ast.get_source_segment(source, node) if node is not None else None


def _node_at(revision: str, site: Site) -> ast.AST | None:
    source = _module_at(revision, site.module)
    return _symbol_node(ast.parse(source), site.symbol) if source is not None else None


def _symbol_node(tree: ast.Module, symbol: str) -> ast.AST | None:
    if symbol == "<module>":
        return tree
    return next((node for node, name in _symbols(tree) if name == symbol), None)


@cache
def _module_at(revision: str, module: str) -> str | None:
    path = module.replace(".", "/") + ".py"
    result = subprocess.run(  # noqa: S603 — the inputs select a Git object.
        ["git", "show", f"{revision}:{path}"],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        timeout=10,
    )
    return result.stdout if result.returncode == 0 else None


@pytest.fixture(scope="module")
def reader_sites():
    guarded: Counter[Site] = Counter()
    scanned = _scan_tree(_ROOT, guarded=guarded)
    direct = Counter({site: count for site, count in scanned.items() if not _engine_site(site)})
    if _fused_transcript_has_guarded_payload():
        for site in _TRANSCRIPT_PAYLOAD:
            guarded[site] = direct[site]
    for site in composed_guard_sites(_current_module):
        assert direct[site] == 1, site
        guarded[site] = 1
    return direct, guarded


def _fused_transcript_has_guarded_payload() -> bool:
    # The scanner follows an entirely guarded input. The fused floor also
    # joins two structural inputs, pinned independently as metadata.
    source = _ROOT / _DEBRIEF.replace(".", "/")
    floor = _symbol_node(ast.parse(source.with_suffix(".py").read_text()), "_room_transcript")
    if floor is None or not any(
        isinstance(node, ast.Assign) and _fingerprint(node.value) == "a735f6a5b8c1342d4962"
        for node in _scoped_nodes(floor)
    ):
        return False
    audit = "nora.infra.sql.audit"
    audit_source = ast.parse((_ROOT / "nora/infra/sql/audit.py").read_text())
    readers = _summaries(audit, audit_source, set())
    return {f"{audit}.transcript_select", f"{audit}._latest_edit"} <= _guarded_builders(
        audit, audit_source, readers,
    )


def test_graph_query_engine_is_only_new_reader(reader_sites):
    scanned, guarded = reader_sites
    raw = _PINS.read_text()
    pinned = _read_pins(raw)
    _require_equal(scanned, pinned)
    if ref := os.environ.get("NORA_GRAPH_QUERY_BASE_REF"):
        base = _base_pins(ref)
        prior = _read_pins(base)
        replacements = _guarded_replacements(
            raw, base, guarded, lambda site, base_tree: _statement_dependencies(
                site, (lambda module: _module_at(ref, module)) if base_tree else _current_module,
            ),
        )
        history_split = _history_identity_split(raw, base)
        _require_shrink(pinned - replacements - history_split, prior)
        _require_same_classifications(raw, base)


def test_e6_direct_readers_apply_current_revocations(reader_sites):
    _, guarded = reader_sites
    raw = _PINS.read_text()
    for entry in json.loads(raw):
        site = Site(entry["module"], entry["symbol"], entry["fingerprint"])
        classification = entry["guard"]
        if proof := entry.get("reclassification"):
            _require_reclassification(site, entry, proof, guarded)
        if classification == "guarded":
            assert guarded[site] == entry["count"], site
            continue
        if classification == "excused":
            assert entry["excuse"] in _EXCUSES and entry["proof"], site
            if entry["excuse"] == "trusted-restore-copy":
                assert proof and site in TRUSTED_COPY_SITES, site
            continue
        assert classification == "unguarded" and not guarded[site], site
    open_sites = _read_pins(_OPEN.read_text())
    _require_equal(_read_pins(json.dumps(_open_entries(raw))), open_sites)
    if ref := os.environ.get("NORA_GRAPH_QUERY_BASE_REF"):
        _require_shrink(open_sites, _read_pins(_base_pins(ref, _OPEN)))


def test_no_e6_reader_is_open():
    open_entries = _open_entries(_PINS.read_text())
    assert not open_entries, [
        (entry["module"], entry["symbol"], entry["fingerprint"]) for entry in open_entries
    ]
    assert not _read_pins(_OPEN.read_text())


def _open_entries(raw: str) -> list[dict]:
    return [entry for entry in json.loads(raw)
            if entry["guard"] == "unguarded" and _reachable_from_e6(entry)]


def _reachable_from_e6(entry: dict) -> bool:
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
            if tool in WAKE_TOOLS | WAKE_HISTORY_TOOLS:
                return True
        else:
            assert path in {"pass", "debrief", "replay", "review", "eval-evidence"}, path
            return True
    return False


def _require_equal(scanned: Counter[Site], pinned: Counter[Site]) -> None:
    assert scanned == pinned, {"new": scanned - pinned, "stale": pinned - scanned}


def _require_shrink(current: Counter[Site], prior: Counter[Site]) -> None:
    assert not current - prior, current - prior


def _current_module(module: str) -> str | None:
    path = _ROOT / (module.replace(".", "/") + ".py")
    return path.read_text() if path.is_file() else None


def _by_site(raw: str) -> dict[Site, dict]:
    return {
        Site(entry["module"], entry["symbol"], entry["fingerprint"]): entry
        for entry in json.loads(raw)
    }


def _guarded_replacements(
    current: str, prior: str, guarded: Counter[Site],
    sources: Callable[[Site, bool], tuple[frozenset[str], frozenset[str]]],
) -> Counter[Site]:
    before, after = _by_site(prior), _by_site(current)
    counts, previous = _read_pins(current), _read_pins(prior)
    removed = previous - counts
    replaced: Counter[Site] = Counter()
    for new, count in (counts - previous).items():
        fingerprint = after[new].get("replaces")
        if fingerprint is None:
            continue  # The shrink check rejects an unpaired new site.
        old = Site(new.module, new.symbol, fingerprint)
        assert removed[old] >= count, (old, new, "replacement increases the read count")
        old_guard, new_guard = before[old]["guard"], after[new]["guard"]
        old_tables, _ = sources(old, True)
        new_tables, new_columns = sources(new, False)
        assert old_tables and "__dynamic_graph_table__" not in old_tables | new_tables, (old, new)
        if reason := after[new].get("replacement_reason"):
            assert isinstance(reason, str) and reason.strip() and "\n" not in reason, (new, reason)
            assert old_tables == new_tables, (old, new, old_tables, new_tables)
            if new_guard == "excused":
                assert old_guard in {"unguarded", "excused"} and not guarded[new], (old, new)
                if old == _HEALTH_TRANSITION:
                    _require_typed_health_projection(new, _current_module)
                else:
                    allowed = _NARROWED_PROJECTIONS.get(old, _STRUCTURAL_COLUMNS)
                    assert new_columns and new_columns <= allowed, (new, new_columns)
            else:
                assert new_guard == "guarded" and guarded[new] == counts[new], new
        else:
            assert old_guard == "unguarded", (old, "a new guard must replace an unguarded pin")
            assert new_guard == "guarded" and guarded[new] == counts[new], new
            assert old_tables <= new_tables and new_tables - old_tables <= _REVOCATION_TABLES, (
                old, new, old_tables, new_tables,
            )
        replaced[new] = count
        removed[old] -= count
    return replaced


def _classification(entry: dict) -> tuple:
    fields = ("guard", "excuse", "reachable_from", "proof", "reclassification")
    return tuple(entry.get(name) for name in fields)


def _disposition(entry: dict) -> str:
    if entry["guard"] != "unguarded":
        return entry["guard"]
    return "open" if _reachable_from_e6(entry) else "off-e6"


def _history_identity_split(current: str, prior: str) -> Counter[Site]:
    after, before = _by_site(current), _by_site(prior)
    split, = [site for site, entry in after.items() if "split_from" in entry]
    assert split == IDENTITY_SITE
    source = after.get(HISTORY_SPLIT_SOURCE)
    identity = after[split]
    assert source and source["count"] == 1 and source["excuse"] == "trusted-restore-copy"
    assert identity["split_from"] == HISTORY_SPLIT_SOURCE.fingerprint
    assert identity["guard"] == "excused" and identity["excuse"] == "operational-metadata"
    assert identity["count"] == 1
    old_tables, _ = _statement_dependencies(HISTORY_SPLIT_SOURCE, _current_module)
    new_tables, _ = _statement_dependencies(split, _current_module)
    assert old_tables == new_tables == {"row_history"}
    assert HISTORY_SPLIT_SOURCE in before
    return Counter({IDENTITY_SITE: 1}) if split not in before else Counter()


def _require_same_classifications(current: str, prior: str) -> None:
    before = _by_site(prior)
    for site, entry in _by_site(current).items():
        previous = before.get(site)
        if previous is None or _classification(entry) == _classification(previous):
            continue
        change = entry.get("reclassification")
        assert change and not previous.get("reclassification"), site
        assert change["from"] == _disposition(previous) == "open", site
        assert change["to"] == _disposition(entry) != "open", site


def _require_reclassification(
    site: Site, entry: dict, proof: dict, guarded: Counter[Site],
) -> None:
    assert proof["from"] == "open" and proof["to"] == _disposition(entry), site
    reason = proof["reason"]
    assert isinstance(reason, str) and reason.strip() and "\n" not in reason, site
    kind = proof["proof_kind"]
    if proof["to"] == "guarded":
        assert kind == "shared-visibility" and guarded[site] == entry["count"], site
        return
    if kind == "trusted-restore-copy":
        assert proof["to"] == "excused" and entry["excuse"] == kind, site
        assert site in TRUSTED_COPY_SITES and entry["count"] == 1, site
        require_trusted_restore_copy_boundary()
        return
    if kind in {"structural-columns", "structural-statement", "write-lock", "write-base"}:
        assert proof["to"] == "excused" and not guarded[site], site
        assert entry["excuse"] == (kind if kind.startswith("write-") else "operational-metadata")
        assert node_fingerprint(site.module, site.symbol, _current_module) == proof["owner"], site
        if site == _MOBILITY_COVERAGE:
            assert kind == "structural-statement", site
            _require_mobility_overlap_proof()
        if kind == "structural-columns":
            _, columns = _statement_dependencies(site, _current_module)
            assert columns and columns <= _STRUCTURAL_READ_COLUMNS, (site, columns)
        if kind == "write-lock":
            tree = ast.parse(_current_module(site.module) or "")
            owner = _symbol_node(tree, site.symbol)
            assert owner is not None, site
            assert any(
                isinstance(call, ast.Call) and _fingerprint(call) == site.fingerprint
                and isinstance(call.func, ast.Attribute) and call.func.attr == "with_for_update"
                and not call.args and not call.keywords and any(
                    isinstance(part, ast.Attribute) and part.attr == "where"
                    for part in ast.walk(call)
                ) for call in _scoped_nodes(owner)
            ), site
        return
    if kind == "off-e6-static":
        assert proof["to"] == "off-e6" and not guarded[site] and entry["reachable_from"] == [], site
        assert is_off_e6(site, _current_module), site
        assert proof["trace"] == "B4 real-entry cross-check, 113 passed, zero site hits", site
        return
    raise AssertionError((site, "unproved reclassification", proof))


def _require_mobility_overlap_proof() -> None:
    # The SQL only returns an overlap bit. Both real tool serializers use the
    # requested bounds, and the scoped placement probe remains part of the read.
    for module, symbol, fingerprint in (
        ("nora.infra.sql.aggregate_revocations", "held_mobility_overlap", "78164d12341301dced9e"),
        ("nora.infra.sql.mobility", "SqlMobilityStore._build_scope", "bc22a4514f9fddb5d987"),
        ("nora.location.adapters.tools.been", "_where_been__been_through._been_through",
         "70debe81c58ae04c3d22"),
        ("nora.location.adapters.tools.routine_read", "_routine_read__withhold_unavailable",
         "984444a00a5fb0779f52"),
    ):
        assert node_fingerprint(module, symbol, _current_module) == fingerprint, (module, symbol)


def _require_typed_health_projection(site: Site, load: Callable[[str], str | None]) -> None:
    tree = ast.parse(load(site.module) or "")
    owner = _symbol_node(tree, site.symbol)
    assert owner is not None, site
    nodes = _scoped_nodes(owner)
    assignments = {name.id: node.value for node in nodes if isinstance(node, ast.Assign)
                   for name in node.targets if isinstance(name, ast.Name)}
    expected = {
        "marker": 'sa.case((h.c.detail == "session", "session"), '
                  '(h.c.detail == "clean_probe", "clean_probe"))',
        "backoff": r'sa.case((h.c.outcome == "backed_off", sa.cast('
                   r'sa.func.substring(h.c.detail, r"(?:^| )([0-9]+)s\Z"), sa.BigInteger)))',
    }
    for name, source in expected.items():
        assert _fingerprint(assignments[name]) == _fingerprint(ast.parse(source, mode="eval").body)
    extracted = {child for name in expected for child in ast.walk(assignments[name])}
    assert all(node in extracted for node in nodes
               if isinstance(node, ast.Attribute) and node.attr == "detail"), site
    select, = [node for node in nodes if isinstance(node, ast.Call)
               and isinstance(node.func, ast.Attribute) and node.func.attr == "select"]
    fields = 'sa.select(h.c.scope, h.c.outcome, h.c.at_ms, marker.label("marker"), '
    fields += 'backoff.label("backoff_seconds"))'
    assert _fingerprint(select) == _fingerprint(ast.parse(fields, mode="eval").body), site


def test_typed_health_transition_declines_raw_detail():
    source = _current_module(_HEALTH_TRANSITION.module)
    assert source is not None
    _require_typed_health_projection(_HEALTH_TRANSITION, lambda _: source)
    raw = source.replace('marker.label("marker")', 'h.c.detail')
    assert raw != source
    with pytest.raises(AssertionError):
        _require_typed_health_projection(_HEALTH_TRANSITION, lambda _: raw)


def test_graph_reader_controls_refuse_a_visibility_excuse_rewrite():
    keyed = {"module": "sample", "symbol": "read", "fingerprint": "a" * 20, "count": 1}
    base = json.dumps([{**keyed, "guard": "unguarded", "reachable_from": ["tool:example"]}])
    changed = json.dumps([{**keyed, "guard": "excused", "excuse": "operational-metadata"}])
    with pytest.raises(AssertionError):
        _require_same_classifications(changed, base)


@pytest.mark.parametrize(("change", "allowed"), [
    ("guard", True), ("new_table", False), ("no_guard", False), ("extra_read", False),
])
def test_graph_reader_controls_allow_only_paired_guarded_replacements(change, allowed):
    old_source = """
import sqlalchemy as sa
from nora.infra.sql.cognitive_graph_schema import CLAIM as ENTRY, EDGE
from nora.infra.sql.graph_revocations import graph_visible

def read():
    return sa.select(ENTRY.c.id)
"""
    query = {
        "guard": "return sa.select(ENTRY.c.id).where(graph_visible(ENTRY))",
        "new_table": "return sa.select(ENTRY.c.id, EDGE.c.id).where(graph_visible(ENTRY))",
        "no_guard": "return sa.select(ENTRY.c.id).where(ENTRY.c.id != '')",
        "extra_read": "sa.select(ENTRY.c.id)\n    "
                      "return sa.select(ENTRY.c.id).where(graph_visible(ENTRY))",
    }[change]
    new_source = old_source.replace("return sa.select(ENTRY.c.id)", query)
    module = "tests.replacement_control"
    before = _scan(module, ast.parse(old_source), set())
    guarded: Counter[Site] = Counter()
    after = _scan(module, ast.parse(new_source), set(), guarded=guarded)
    original, = before
    prior = json.dumps([dict(original._asdict(), count=1, guard="unguarded")])
    current = json.dumps([
        dict(site._asdict(), count=count, guard="guarded", replaces=original.fingerprint)
        if site != original else dict(site._asdict(), count=count, guard="unguarded")
        for site, count in after.items()
    ])

    def apply() -> None:
        replaced = _guarded_replacements(current, prior, guarded, lambda site, base_tree:
                                         _statement_dependencies(site, lambda name: (
                                             old_source if base_tree else new_source
                                         ) if name == module else None))
        _require_shrink(after - replaced, before)

    if allowed:
        apply()
    else:
        with pytest.raises(AssertionError):
            apply()


@pytest.mark.parametrize(("change", "allowed"), [
    ("placement", True), ("new_table", False), ("payload", False), ("weaker", False),
    ("extra_read", False),
])
def test_graph_reader_controls_allow_only_paired_structural_narrowing(change, allowed):
    prior_source = """
import sqlalchemy as sa
from nora.infra.sql.schema import PRESENCE_TRIPS

def placement(unit, table: sa.Table):
    copy = table.alias("placement")
    return sa.select(copy.c.unit)
"""
    same_source = "return sa.select(copy.c.unit).where(copy.c.unit == unit)"
    query = {
        "placement": same_source,
        "new_table": same_source + ".where(PRESENCE_TRIPS.c.unit == unit)",
        "payload": same_source.replace(
            "select(copy.c.unit)", "select(copy.c.unit, copy.c.latitude)",
        ),
        "weaker": same_source,
        "extra_read": "sa.select(copy.c.unit)\n    " + same_source,
    }[change]
    current_source = prior_source.replace("return sa.select(copy.c.unit)", query)
    module = "tests.narrowing_control"
    before = _scan(module, ast.parse(prior_source), set())
    after = _scan(module, ast.parse(current_source), set())
    original, = before
    prior = json.dumps([dict(original._asdict(), count=1, guard="excused")])
    current = json.dumps([
        dict(site._asdict(), count=count, guard="unguarded" if change == "weaker" else "excused",
             replaces=original.fingerprint, replacement_reason="Bound to the requesting unit.")
        for site, count in after.items()
    ])

    def apply() -> None:
        replaced = _guarded_replacements(current, prior, Counter(), lambda site, base_tree:
                                         _statement_dependencies(site, lambda name: (
                                             prior_source if base_tree else current_source
                                         ) if name == module else None))
        _require_shrink(after - replaced, before)

    if allowed:
        apply()
    else:
        with pytest.raises(AssertionError):
            apply()


def test_graph_reader_controls():
    source = """
from nora.infra.sql.schema import MESSAGES as ITEM
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE
import sqlalchemy as sa

def direct():
    return sa.select(CLAIM.c.id)

def joined():
    c = CLAIM.alias("candidate")
    return sa.select(c.c.id).join(EDGE, c.c.id == EDGE.c.src_id)

def strings():
    query = "SELECT id " + "FROM messages"
    return sa.text(query)

def dynamic(table):
    return sa.text(f"SELECT id FROM {table}")

def quoted_dynamic(table):
    return sa.text(f'SELECT id FROM "{table}"')

def unpacked():
    head, edge = CLAIM, EDGE
    return sa.select(head.c.id).join(edge, head.c.id == edge.c.src_id)

def helper():
    candidate = direct().subquery()
    return sa.select(candidate.c.id)

def routed(name):
    table = METADATA.tables[name]
    return sa.select(table.c.unit, table.c.graph_id)

def mixed_legacy():
    return sa.select(METADATA.tables.get("claim").c.id)

def allowed_non_graph():
    return sa.select(sa.func.pg_backend_pid())

def lock_intention(conn, unit, key):
    return conn.execute(sa.update(INTENTION).where(INTENTION.c.unit == unit,
       INTENTION.c.id == key).values(state="ended"))
"""
    tree = ast.parse(source)
    detected = _scan("test.control", tree, _summaries("test.control", tree, set()))
    assert {site.symbol for site in detected} == {
        "direct",
        "joined",
        "strings",
        "dynamic",
        "quoted_dynamic",
        "unpacked",
        "helper",
        "routed",
        "mixed_legacy",
    }

    repeated = source.replace(
        "return sa.select(CLAIM.c.id)",
        "sa.select(CLAIM.c.content)\n    return sa.select(CLAIM.c.id)",
    )
    tree = ast.parse(repeated)
    added = _scan("test.control", tree, _summaries("test.control", tree, set()))
    assert sum((added - detected).values()) == 1
    with pytest.raises(AssertionError):
        _require_equal(added, detected)
    with pytest.raises(AssertionError):
        _require_equal(detected, added)
    with pytest.raises(AssertionError):
        _require_shrink(added, detected)


def test_graph_reader_controls_follow_an_exported_builder():
    provider = ast.parse("""
from nora.infra.sql.schema import MESSAGES
from sqlalchemy import select

def guarded_messages():
    return select(MESSAGES).where(graph_visible(MESSAGES))

def guarded_pair():
    first = select(MESSAGES).where(graph_visible(MESSAGES))
    return first, first.where(MESSAGES.c.is_nora == 0)
""")
    consumer = ast.parse("""
from test.provider import guarded_messages as transcript, guarded_pair
from nora.infra.sql.schema import MESSAGES as RAW_MESSAGES

async def wrapped(conn):
    return await conn.execute(transcript())

async def bound(conn):
    statement = transcript()
    return await conn.execute(statement)

async def unpacked(conn):
    select, second = guarded_pair()
    return await conn.execute(select.limit(1)), await conn.execute(second)

async def rebound(conn, alternative):
    statement = transcript()
    if alternative:
        statement = alternative
    return await conn.execute(statement)

async def literal_read(conn):
    return await conn.execute("sElEcT id FrOm mEsSaGeS")

def routed(table: sa.Table):
    clauses = [graph_visible(table)]
    return sa.select(table).where(*clauses)

def derived():
    visible = transcript().cte()
    return sa.select(visible.c.id)

def mixed():
    visible = transcript().cte()
    return sa.select(visible.c.id, RAW_MESSAGES.c.id)

""")
    resolved = _summaries("test.provider", provider, set())
    guarded: Counter[Site] = Counter()
    resolved |= _summaries("test.provider", provider, resolved)
    builders = _guarded_builders("test.provider", provider, resolved)
    sites = _scan("test.consumer", consumer, resolved, guarded=guarded, guarded_builders=builders)
    assert {site.symbol for site in sites} == {
        "bound", "derived", "literal_read", "mixed", "rebound", "routed", "unpacked", "wrapped",
    }
    assert {site.symbol for site in guarded} == {
        "bound", "derived", "routed", "unpacked", "wrapped",
    }
