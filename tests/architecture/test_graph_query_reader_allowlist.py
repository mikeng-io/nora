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
from tests.architecture.graph_preparation_reads import PREPARATION_SITES, prove_preparation_columns
from tests.architecture.graph_reader_scan import (
    Site,
    _fingerprint,
    _guarded_builders,
    _scan,
    _scan_modules,
    _scoped_nodes,
    _statement_dependencies,
    _summaries,
    _symbols,
)
from tests.architecture.graph_reader_sources import _scan_revision, _scan_tree
from tests.architecture.graph_revocation_capture import (
    CAPTURE_SITES,
    prove_revocation_capture,
)

_ROOT = Path(__file__).resolve().parents[2]
_PINS = Path(__file__).with_name("graph_query_reader_allowlist.json")
_OPEN = _PINS.with_name("graph_query_reader_open.json")
_BOOTSTRAP = "1c484a3ae2cf3ec4d9fbd6a11a76ca0a3bb49d2c"
_CENSUS_BASE = "24f5cbd92431af6c5e76fed9c1759df613d70221"
_CENSUS_MERGE = "483f18ffc2f954240875c0a929290619e90bd394"
_METADATA_REVIEW = "7038aefb6c51c8ece018e3bc3f3dbbc652da8f84"
_EXCUSES = {
    "write-lock", "write-base", "unregistered-intake", "operational-metadata",
    "revocation-capture-keys",
}
_REVOCATION_TABLES = {
    "forget_request", "graph_restore_revocation", "graph_claim_revocation",
    "graph_aggregate_revocation",
}
_REVIEWED_STRUCTURAL_COLUMNS = {
    "id", "graph_id", "unit", "build_id", "subject_id", "place_id", "circle_id", "person_id",
    "owner_id", "platform", "conversation_id", "kind", "state", "table_name", "replaces",
    "src_id", "dst_id", "recorded_at", "asserted_at", "superseded_at", "hidden_at",
}
_STRUCTURAL_COLUMNS = _REVIEWED_STRUCTURAL_COLUMNS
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
            "read_versions",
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
        )
    }
    | {("nora.memory.adapters.query_engine_edges", name)
       for name in ("adjacent_ids", "adjacent_structure", "read_edges", "successor_keys")}
    | {
        ("nora.memory.adapters.query_engine_search", name)
        for name in (
            "lexical_candidates",
            "lexical_ids",
            "_lexical_key_count",
            "_lexical_range",
            "_newest_lexical_scope",
            "_merge_room_keys",
            "_window_candidates",
            "vector_ids",
            "_exact_vector_scope",
            "_ordered_vector_keys",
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
def _resolve_commit(ref: str) -> str:
    return subprocess.run(  # noqa: S603 — Git receives a ref, not a shell command.
        ["git", "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"],
        cwd=_ROOT,
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    ).stdout.strip()


def _is_ancestor(ancestor: str, revision: str) -> bool:
    command = ["git", "merge-base", "--is-ancestor", ancestor, revision]
    result = subprocess.run(command, cwd=_ROOT, capture_output=True, timeout=10)  # noqa: S603
    assert result.returncode in {0, 1}, result.stderr
    return result.returncode == 0


@cache
def _base_pins(ref: str, path: Path = _PINS) -> str:
    revision = _resolve_commit(ref)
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
    if _is_ancestor(_BOOTSTRAP, revision):  # a base moved on without the pins file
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


def _metadata_structural(columns: frozenset[str], allowed: set[str] = _STRUCTURAL_COLUMNS) -> bool:
    return bool(columns) and columns <= allowed


def _checked_metadata(site: Site, entry: dict) -> bool:
    if entry.get("scanner_proof") == "preparation-columns":
        assert site in PREPARATION_SITES, site
        prove_preparation_columns(site, _current_module)
        return True
    tables, columns = _statement_dependencies(site, _current_module)
    allowed = _STRUCTURAL_COLUMNS.copy()
    if "forget_request" in tables:
        allowed.add("targets")
    if "graph_restore_revocation" in tables:
        allowed.update(("key_kind", "key_value"))
    return _metadata_structural(columns, allowed)


@cache
def _reviewed_metadata_corrections() -> Counter[Site]:
    """Allow the one-time removal of unsupported excuses from the reviewed tree."""
    raw = subprocess.run(  # noqa: S603 — the revision and path are fixed.
        ["git", "show", f"{_METADATA_REVIEW}:{_PINS.relative_to(_ROOT)}"],
        cwd=_ROOT, check=True, capture_output=True, text=True, timeout=10,
    ).stdout
    return Counter({
        site: entry["count"]
        for site, entry in _by_site(raw).items()
        if entry.get("excuse") == "operational-metadata"
        and not _metadata_structural(_statement_dependencies(
            site, lambda module: _module_at(_METADATA_REVIEW, module), resolve_aliases=False,
        )[1], _REVIEWED_STRUCTURAL_COLUMNS)
    })


def _metadata_corrections(prior: str) -> Counter[Site]:
    old_excuses = Counter({site: entry["count"] for site, entry in _by_site(prior).items()
                           if entry.get("excuse") == "operational-metadata"})
    return old_excuses & _reviewed_metadata_corrections()


def _scanner_discoveries(current: str, prior: str, ref: str) -> Counter[Site]:
    if any("scanner_discovery" in row for row in _by_site(prior).values()):
        return Counter()
    discovered = {site: row["count"] for site, row in _by_site(current).items()
                  if row.get("scanner_discovery") == _METADATA_REVIEW}
    if not discovered:
        return Counter()
    revision = _resolve_commit(ref)
    if revision != _METADATA_REVIEW and _is_ancestor(_METADATA_REVIEW, revision):
        return Counter()
    reviewed = _scan_revision(_METADATA_REVIEW)
    assert all(count <= reviewed[site] for site, count in discovered.items()), discovered
    return Counter(discovered)


@pytest.fixture(scope="module")
def reader_sites():
    guarded: Counter[Site] = Counter()
    scanned = _scan_tree(_ROOT, guarded=guarded)
    direct = Counter({site: count for site, count in scanned.items() if not _engine_site(site)})
    if _fused_transcript_has_guarded_payload():
        for site in _TRANSCRIPT_PAYLOAD:
            guarded[site] = direct[site]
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
        _require_shrink(pinned - replacements, prior | _scanner_discoveries(raw, base, ref))
        _require_same_classifications(raw, base, _metadata_corrections(base))


def test_e6_direct_readers_apply_current_revocations(reader_sites):
    _, guarded = reader_sites
    raw = _PINS.read_text()
    capture = set()
    for entry in json.loads(raw):
        site = Site(entry["module"], entry["symbol"], entry["fingerprint"])
        classification = entry["guard"]
        if classification == "guarded":
            assert guarded[site] == entry["count"], site
            continue
        if classification == "excused":
            assert entry["excuse"] in _EXCUSES and entry["proof"], site
            if entry["excuse"] == "operational-metadata":
                assert _checked_metadata(site, entry), site
            if entry["excuse"] == "revocation-capture-keys":
                capture.add(site)
            continue
        assert classification == "unguarded" and not guarded[site], site
    assert capture == CAPTURE_SITES
    prove_revocation_capture(_ROOT)
    open_sites = _read_pins(_OPEN.read_text())
    _require_equal(_read_pins(json.dumps(_open_entries(raw))), open_sites)
    if ref := os.environ.get("NORA_GRAPH_QUERY_BASE_REF"):
        previous = _read_pins(_base_pins(ref, _OPEN))
        _require_shrink(open_sites, (previous + _metadata_corrections(_base_pins(ref)))
                        | _scanner_discoveries(raw, _base_pins(ref), ref))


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
                assert new_columns and new_columns <= _STRUCTURAL_COLUMNS, (new, new_columns)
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


def _require_same_classifications(
    current: str, prior: str, corrections: Counter[Site] | None = None,
) -> None:
    def by_site(raw: str) -> dict[Site, dict]:
        fields = ("guard", "excuse", "reachable_from", "proof")
        return {site: {name: entry.get(name) for name in fields}
                for site, entry in _by_site(raw).items()}

    before = by_site(prior)
    after = by_site(current)
    entries = _by_site(current)
    counts = _read_pins(current)
    removed_excuses = corrections or Counter()
    changes = {
        site: classification for site, classification in after.items()
        if site in before and before[site] != classification
        and not (before[site]["guard"] == "unguarded" and classification["guard"] == "guarded")
        and not (before[site]["excuse"] == "operational-metadata"
                 and classification["guard"] == "unguarded"
                 and removed_excuses[site] >= counts[site])
        and not (site in CAPTURE_SITES and classification["excuse"] == "revocation-capture-keys")
        and not (entries[site].get("scanner_proof") in {"structural-columns", "preparation-columns"}
                 and classification["excuse"] == "operational-metadata"
                 and _checked_metadata(site, entries[site]))
    }
    assert not changes, changes


def test_graph_reader_controls_refuse_a_visibility_excuse_rewrite():
    keyed = {"module": "sample", "symbol": "read", "fingerprint": "a" * 20, "count": 1}
    base = json.dumps([{**keyed, "guard": "unguarded", "reachable_from": ["tool:example"]}])
    changed = json.dumps([{**keyed, "guard": "excused", "excuse": "operational-metadata"}])
    with pytest.raises(AssertionError):
        _require_same_classifications(changed, base)


@pytest.mark.parametrize(("query", "expected"), [
    ("sa.select(CLAIM.c.id).where(CLAIM.c.unit == 'u')", True),
    ("sa.select(CLAIM.c.content).where(CLAIM.c.unit == 'u')", False),
    ("sa.select(CLAIM.c.id).where(CLAIM.c.content.is_not(None))", False),
])
def test_graph_operational_metadata_excuses_require_structural_sql(query, expected):
    module = "nora.metadata_control"
    source = (
        "import sqlalchemy as sa\n"
        "from nora.infra.sql.cognitive_graph_schema import CLAIM\n"
        f"def read(): return {query}\n"
    )
    site, = _scan(module, ast.parse(source), set())
    _, columns = _statement_dependencies(site, lambda name: source if name == module else None)
    assert _metadata_structural(columns) is expected


def test_revocation_capture_rejects_payload_and_audience_callers():
    source = _current_module("nora.infra.sql.graph_revocations")
    assert source is not None
    payload = source.replace("id AS key_value FROM revoked", "id AS key_value, body FROM revoked")
    assert payload != source
    with pytest.raises(AssertionError):
        prove_revocation_capture(_ROOT, {"nora.infra.sql.graph_revocations": payload})
    with pytest.raises(AssertionError):
        prove_revocation_capture(_ROOT, {"nora.memory.adapters.leak": """
from nora.infra.sql.graph_revocations import _graph_keys as inspect
async def audience(conn):
    return await inspect(conn, indexed=True)
"""})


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
