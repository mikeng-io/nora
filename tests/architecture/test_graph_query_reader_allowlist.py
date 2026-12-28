"""Census static graph reads and forbid direct reflection on schema modules."""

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

from tests.architecture import graph_reader_backfill as backfill
from tests.architecture import test_graph_reader_physical_metrics as physical
from tests.architecture.graph_preparation_reads import PREPARATION_SITES, prove_preparation_columns
from tests.architecture.graph_reader_composed_guards import (
    CHECKPOINT_COMMENT,
    CHECKPOINT_COMMENT_PREDECESSOR,
    DROPPED_TABLES,
    JOURNEY_ROWS,
    _symbols_at,
    apply_composed_guards,
    node_fingerprint,
    room_kinds_split,
)
from tests.architecture.graph_reader_off_e6 import (
    SPIKE_SCOPE_REVIEW,
    is_off_e6,
    off_path_trace,
    prove_spike_scope_discovery,
    reachable_from_e6,
)
from tests.architecture.graph_reader_scan import (
    Site,
    _fingerprint,
    _scan,
    _scan_modules,
    _scoped_nodes,
    _statement_dependencies,
    _symbols,
)
from tests.architecture.graph_reader_sources import (
    GRAPH_SCHEMA,
    _scan_revision,
    _scan_tree,
    bootstrap_fallback,
    first_landing,
    is_ancestor,
    snapshot_launch_discoveries,
)
from tests.architecture.graph_reader_sql_owners import (
    ENGINE_SQL_OWNERS,
    UNCHANGED_SIBLING_SITES,
    WRITE_SQL_OWNERS,
)
from tests.architecture.graph_revocation_capture import CAPTURE_SITES, prove_revocation_capture
from tests.architecture.test_graph_blob_custody import (
    BLOB_CUSTODY_SITES,
    require_blob_custody_boundary,
)
from tests.architecture.test_graph_reader_structural_proofs import (
    DELIVERY_PROJECTIONS,
    HELD_BUILD_IMAGE,
    MOBILITY_COVERAGE,
    PORTAL_DELETE_SITES,
    computed_registration_writes,
    keyed_write_bases,
    reader_classification,
    relocated_readers,
    require_bound_structural_statement,
    require_held_build_key,
    require_write_base_statement,
    structural_columns_for,
    structural_dependencies,
)
from tests.architecture.test_graph_restore_copy_boundary import (
    HISTORY_SPLIT_SOURCE,
    IDENTITY_SITE,
    TRUSTED_COPY_SITES,
    require_trial_cut_proof,
    require_trusted_restore_copy_boundary,
    trial_cut_discoveries,
)

_ROOT = Path(__file__).resolve().parents[2]
_PINS = Path(__file__).with_name("graph_query_reader_allowlist.json")
_OPEN = _PINS.with_name("graph_query_reader_open.json")
_PINNED = tuple(str(path.relative_to(_ROOT)) for path in (_PINS, _OPEN))
_BOOTSTRAP = "1c484a3ae2cf3ec4d9fbd6a11a76ca0a3bb49d2c"
_CENSUS_BASE = "24f5cbd92431af6c5e76fed9c1759df613d70221"
_CENSUS_MERGE = "483f18ffc2f954240875c0a929290619e90bd394"
_METADATA_REVIEW = "7038aefb6c51c8ece018e3bc3f3dbbc652da8f84"
_EXCUSES = {
    "write-lock", "write-base", "unregistered-intake", "operational-metadata",
    "trusted-restore-copy", "trusted-trial-cut", "blob-custody", "revocation-capture-keys",
} | {backfill.BACKFILL_EXCUSE, backfill.WAKE_EXCUSE}
SUBJECT_ROOM_KINDS = Site(
    "nora.memory.adapters.subject_claims", "_is_dm_origin", "6cba305067df34541f08",
)
_SUBJECTS = "nora.memory.adapters.subject_claims"
SUBJECT_CLAIM_HEADS = Site(_SUBJECTS, "SqlSubjectClaims.read", "80b874ac4e8ed17fd075")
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
    Site("nora.infra.sql.record_store", "SqlRecordStore.stats", "08d00ade08e404c8b480"):
        {"conversation_id", "is_nora"},
    Site("nora.infra.sql.act_item_planes", "executor_item_planes", "0eb41d02214f817ed50c"):
        _STRUCTURAL_READ_COLUMNS | _PROVENANCE_COLUMNS | {"executor"},
    **DELIVERY_PROJECTIONS,
    Site("nora.memory.adapters.stored_aggregate_planes", "AggregatePlanes._platform_head",
         "2fbfbfa13d8482a32061"):
        _STRUCTURAL_READ_COLUMNS | {"object_ref", "exposure", "lineage"},
    # Wake history reads only the lifecycle of real claims.
    Site("nora.memory.adapters.wake_claims", "_history", "5d7855dac9388a64f989"):
        _STRUCTURAL_READ_COLUMNS,
    Site("nora.memory.adapters.wake_claims", "_history", "1ffec6753bfb75645ab4"):
        _STRUCTURAL_READ_COLUMNS,
    Site("nora.infra.sql.cognitive_graph_store", "dependent_claims", "b991555c70937067daa4"):
        _STRUCTURAL_READ_COLUMNS,
    # Whether a line names a digest: only the digests asked about ever leave this read.
    Site("nora.infra.sql.blob_refs", "held_elsewhere", "d5c6ca86f60765db76ba"):
        {"k", "media_json", "platform", "raw_json"},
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
    return (site.module, site.symbol) in ENGINE_SQL_OWNERS | WRITE_SQL_OWNERS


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


#: A module that got another name, by the one it had: its reads are the same reads.
_RENAMED = {"nora.infra.sql.audit": "nora.infra.sql.record_store"}


def _base_pins(ref: str, path: Path = _PINS) -> str:
    raw = _base_pins_as_named_then(ref, path)
    for before, now in _RENAMED.items():
        raw = raw.replace(f'"{before}"', f'"{now}"')
    return raw


@cache
def _base_pins_as_named_then(ref: str, path: Path) -> str:
    revision = _resolve_commit(ref)
    output = subprocess.run(  # noqa: S603 — the ref was resolved above.
        ["git", "show", f"{revision}:{path.relative_to(_ROOT)}"],
        cwd=_ROOT, capture_output=True, text=True, timeout=10,
    )
    if output.returncode == 0:
        return output.stdout
    if bootstrap_fallback(revision, _PINNED, _BOOTSTRAP, _ROOT):  # moved on, never pinned
        baseline = _bootstrap_pins()
        return baseline if path == _PINS else json.dumps(_open_entries(baseline))
    if first_landing(revision, (*_PINNED, GRAPH_SCHEMA), root=_ROOT):  # graph lands on it
        return path.read_text()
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

    def git(*args: str) -> str:
        return subprocess.run(  # noqa: S603 — the inputs select a Git object.
            ["git", *args], cwd=_ROOT, capture_output=True, text=True, timeout=30, check=True,
        ).stdout

    # CI fetches an old text when it is asked for: one that fails to arrive is not an absent file.
    if git("ls-tree", revision, "--", path):
        return git("show", f"{revision}:{path}")
    before = next((old for old, new in _RENAMED.items() if new == module), None)
    return _module_at(revision, before) if before else None


def _metadata_structural(columns: frozenset[str], allowed: set[str] = _STRUCTURAL_COLUMNS) -> bool:
    return bool(columns) and columns <= allowed


def _checked_metadata(site: Site, entry: dict) -> bool:
    if site == IDENTITY_SITE:
        require_trusted_restore_copy_boundary()
        assert entry["split_from"] == HISTORY_SPLIT_SOURCE.fingerprint, site
        return True
    if entry.get("replacement_reason"):
        old = site._replace(fingerprint=entry["replaces"])
        return _checked_narrowed_projection(old, site, _statement_dependencies(
            site, _current_module,
        )[1])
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
    rows, old = _by_site(current), _by_site(prior)

    def load(module: str) -> str | None:
        return _module_at(ref, module)

    spike = Counter({site: row["count"] for site, row in rows.items()
                     if row.get("scanner_discovery") == SPIKE_SCOPE_REVIEW and site not in old})
    if spike:
        prove_spike_scope_discovery(spike, load)
    scope = spike | snapshot_launch_discoveries(rows, old, load)
    scope |= trial_cut_discoveries(rows, old, _current_module)
    scope |= backfill.reviewed_discoveries(rows, old, _current_module)
    scope |= computed_registration_writes(rows, old, _current_module)
    scope |= keyed_write_bases(rows, old, _current_module)
    if any(row.get("scanner_discovery") == _METADATA_REVIEW for row in old.values()):
        return scope
    discovered = {site: row["count"] for site, row in rows.items()
                  if row.get("scanner_discovery") == _METADATA_REVIEW}
    if not discovered:
        return scope
    revision = _resolve_commit(ref)
    if revision != _METADATA_REVIEW and is_ancestor(_METADATA_REVIEW, revision, _ROOT):
        return scope
    reviewed = _scan_revision(_METADATA_REVIEW)
    assert all(count <= reviewed[site] for site, count in discovered.items()), discovered
    return Counter(discovered) | scope


@pytest.fixture(scope="module")
def reader_sites():
    guarded: Counter[Site] = Counter()
    scanned = _scan_tree(_ROOT, guarded=guarded)
    direct = Counter({site: count for site, count in scanned.items() if not _engine_site(site)})
    apply_composed_guards(direct, guarded, _current_module)
    return direct, guarded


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
        moved = _relocated_transcript_readers(pinned, prior, raw, base)
        moved += relocated_readers(pinned, prior, _by_site(base), _by_site(raw))
        moved += room_kinds_split(pinned, prior, guarded)
        _require_shrink(pinned - replacements - history_split - moved,
                        prior | _scanner_discoveries(raw, base, ref))
        _require_same_classifications(raw, base, _metadata_corrections(base))


def test_e6_direct_readers_apply_current_revocations(reader_sites):
    _, guarded = reader_sites
    raw = _PINS.read_text()
    capture = set()
    for entry in json.loads(raw):
        site = Site(entry["module"], entry["symbol"], entry["fingerprint"])
        classification = entry["guard"]
        backfill.require_entry(site, entry, _current_module)
        if proof := entry.get("reclassification"):
            _require_reclassification(site, entry, proof, guarded)
        if classification == "guarded":
            assert guarded[site] == entry["count"], site
            continue
        if classification == "excused":
            if entry.get("excuse") == "trusted-trial-cut":
                require_trial_cut_proof(site, entry, _current_module)
            assert entry["excuse"] in _EXCUSES and entry["proof"], site
            if exact := {"trusted-restore-copy": TRUSTED_COPY_SITES,
                         "blob-custody": BLOB_CUSTODY_SITES}.get(entry["excuse"]):
                assert proof and site in exact, site
            if entry["excuse"] == "operational-metadata" and not proof:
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


def test_no_e6_reader_is_open():
    open_entries = _open_entries(_PINS.read_text())
    assert not open_entries, [
        (entry["module"], entry["symbol"], entry["fingerprint"]) for entry in open_entries
    ]
    assert not _read_pins(_OPEN.read_text())


def _open_entries(raw: str) -> list[dict]:
    return [entry for entry in json.loads(raw)
            if entry["guard"] == "unguarded" and reachable_from_e6(entry)]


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


def _relocated_transcript_readers(
    current: Counter[Site], prior: Counter[Site], raw: str, base: str,
) -> Counter[Site]:
    before, after = _by_site(base), _by_site(raw)
    moved: Counter[Site] = Counter()
    for new in current - prior:
        if new.module != "nora.infra.sql.transcript_history":
            continue
        old = new._replace(module="nora.infra.sql.record_query",
                           symbol=new.symbol.replace("SqlTranscriptHistory", "SqlRecordQuery", 1))
        assert old not in current and prior[old] == current[new], (old, new)
        assert reader_classification(before[old]) == reader_classification(after[new]), (old, new)
        moved[new] = current[new]
    return moved


def _checked_narrowed_projection(old: Site, new: Site, columns: frozenset[str]) -> bool:
    if old == HELD_BUILD_IMAGE:
        require_held_build_key(new, _current_module)
        return True
    if physical.history_sizes_stay_totals(old, new, _current_module):
        return True
    return _metadata_structural(columns, _NARROWED_PROJECTIONS.get(old, _STRUCTURAL_COLUMNS))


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
        if new == CHECKPOINT_COMMENT:
            # The same database comment now targets the staged copy before publication.
            assert fingerprint == CHECKPOINT_COMMENT_PREDECESSOR
            assert count == 1 and old_guard == new_guard == "unguarded" and not guarded[new]
            assert not old_tables and not new_tables
            assert not reachable_from_e6(before[old]) and not reachable_from_e6(after[new])
            reason = after[new].get("replacement_reason")
            assert isinstance(reason, str) and reason.strip() and "\n" not in reason
            replaced[new] = count
            removed[old] -= count
            continue
        assert old_tables and "__dynamic_graph_table__" not in old_tables | new_tables, (old, new)
        if reason := after[new].get("replacement_reason"):
            assert isinstance(reason, str) and reason.strip() and "\n" not in reason, (new, reason)
            if new == JOURNEY_ROWS and old.fingerprint == "b6212987074d78b844b0":
                assert old_guard == new_guard == "guarded"
                assert old_tables == new_tables | {"debrief_obligation"}
            elif new == SUBJECT_ROOM_KINDS:
                # Room kinds are read for the unit, no longer joined to each claim.
                assert old_guard == new_guard == "guarded" and old_tables == new_tables | {"claim"}
            elif new == SUBJECT_CLAIM_HEADS:
                # A forget may take a claim only its actor's own live dispute hid.
                assert (old_guard, new_guard) == ("guarded", "guarded") and (
                    new_tables == old_tables | {"dispute", "registry"})
            else:
                assert old_tables == new_tables | DROPPED_TABLES.get(new, set()), (old, new)
            if new_guard == "excused":
                assert old_guard in {"unguarded", "excused"} and not guarded[new], (old, new)
                assert _checked_narrowed_projection(old, new, new_columns), (new, new_columns)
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


def _disposition(entry: dict) -> str:
    if entry["guard"] != "unguarded":
        return entry["guard"]
    return "open" if reachable_from_e6(entry) else "off-e6"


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


def _require_same_classifications(
    current: str, prior: str, corrections: Counter[Site] | None = None,
) -> None:
    before = _by_site(prior)
    removed_excuses = corrections or Counter()
    for site, entry in _by_site(current).items():
        previous = before.get(site)
        if previous is None or reader_classification(entry) == reader_classification(previous):
            continue
        if _rehashed_owner(site, entry, previous):
            continue
        if site in {
            Site("nora.infra.sql.graph_search_embed", "pick", "b719e64832d4f9c3f477"),
            Site("nora.subject.sandbox_index", "_source_visibility", "7cf8145d126419b5c6b3"),
            # The wake scheduler keeps the same structural owner reads.
            Site("nora.memory.adapters.wake_claims", "_history", "08be5c9fd2cb6563929c"),
            Site("nora.memory.adapters.wake_claims", "SqlWakeClaims.advance_to_admission",
                 "47d5efbe207bd8ad8647"),
            # The comment trims changed only these owners' and consumer's docstrings.
            Site("nora.infra.sql.observations", "_rx_union_stmt", "636ed50d3aeec66905a0"),
            Site("nora.infra.sql.observations", "_rx_union_stmt", "66b876c46e42aa7f3a1b"),
            Site("nora.infra.sql.snapshot_at", "seed", "db89bb79a4db1da9f0bc"),
            Site("nora.infra.sql.snapshot_at", "seed", "df74ea054ba4b3ebdd16"),
            # The head write names its full room; the re-read it owns is unchanged.
            Site("nora.infra.sql.observation_heads", "SqlObservationHeadWriter._head_values",
                 "f262f835a7679dcf000c"),
            *(Site(*entry) for entry in UNCHANGED_SIBLING_SITES), *backfill.REVIEWED_OWNER_CHANGES,
        }:
            proof, held = previous["reclassification"], entry["reclassification"]
            kept = {"owner": proof["owner"]} if "owner" in proof else {"consumer": {
                **held["consumer"], "fingerprint": proof["consumer"]["fingerprint"],
            }}
            unchanged = {**entry, "reclassification": {**held, **kept}}
            assert reader_classification(unchanged) == reader_classification(previous), site
            continue
        if change := entry.get("reclassification"):
            assert not previous.get("reclassification"), site
            origin = "off-e6" if site in PORTAL_DELETE_SITES else "open"
            assert change["from"] == _disposition(previous) == origin, site
            assert change["to"] == _disposition(entry) != "open", site
            continue
        old_guard, new_guard = previous["guard"], entry["guard"]
        if old_guard == "unguarded" and new_guard == "guarded":
            continue
        if (previous.get("excuse") == "operational-metadata" and new_guard == "unguarded"
                and removed_excuses[site] >= entry["count"]):
            continue
        if site in CAPTURE_SITES and entry.get("excuse") == "revocation-capture-keys":
            continue
        if (entry.get("scanner_proof") in {"structural-columns", "preparation-columns"}
                and entry.get("excuse") == "operational-metadata"
                and _checked_metadata(site, entry)):
            continue
        raise AssertionError((site, previous, entry))


def _rehashed_owner(site: Site, entry: dict, previous: dict) -> bool:
    """The base pinned this owner whole; only the docstring-free rehash of the same code differs."""
    # Remove once the base ref's pins carry the docstring-free owner fingerprint.
    held, proof = entry.get("reclassification") or {}, previous.get("reclassification") or {}
    node = _symbols_at(site.module, _current_module).get(site.symbol)
    if node is None or "owner" not in proof or _fingerprint(node) != proof["owner"]:
        return False
    if held.get("owner") != node_fingerprint(site.module, site.symbol, _current_module):
        return False
    rehashed = {**entry, "reclassification": {**held, "owner": proof["owner"]}}
    return reader_classification(rehashed) == reader_classification(previous)


def _require_reclassification(
    site: Site, entry: dict, proof: dict, guarded: Counter[Site],
) -> None:
    origin = "off-e6" if site in PORTAL_DELETE_SITES else "open"
    assert proof["from"] == origin and proof["to"] == _disposition(entry), site
    reason = proof["reason"]
    assert isinstance(reason, str) and reason.strip() and "\n" not in reason, site
    kind = proof["proof_kind"]
    if site in PORTAL_DELETE_SITES | {MOBILITY_COVERAGE}:
        assert kind == "structural-statement" and proof["to"] == "excused", site
    if proof["to"] == "guarded":
        assert kind == "shared-visibility" and guarded[site] == entry["count"], site
        return
    if kind == "trusted-restore-copy":
        assert proof["to"] == "excused" and entry["excuse"] == kind, site
        assert site in TRUSTED_COPY_SITES and entry["count"] == 1, site
        require_trusted_restore_copy_boundary()
        return
    if kind == "blob-custody":
        assert proof["to"] == "excused" and entry["excuse"] == kind, site
        assert site in BLOB_CUSTODY_SITES and entry["count"] == 1 and not guarded[site], site
        require_blob_custody_boundary()
        return
    if kind == "physical-size-aggregate":
        assert proof["to"] == "excused" and entry["excuse"] == "operational-metadata", site
        assert not guarded[site], site
        physical.require_physical_aggregate(site, _current_module, proof["consumer"])
        return
    if kind in {"structural-columns", "structural-statement", "write-lock", "write-base"}:
        assert proof["to"] == "excused" and not guarded[site], site
        assert entry["excuse"] == (kind if kind.startswith("write-") else "operational-metadata")
        assert node_fingerprint(site.module, site.symbol, _current_module) == proof["owner"], site
        if kind == "structural-statement":
            require_bound_structural_statement(site, _current_module)
        if kind == "write-base":
            require_write_base_statement(site, _current_module)
        if kind == "structural-columns":
            _, columns = structural_dependencies(site, _current_module)
            allowed = structural_columns_for(site, _STRUCTURAL_READ_COLUMNS)
            assert columns and columns <= allowed, (site, columns)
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
        assert proof["trace"] == off_path_trace(site), site
        return
    raise AssertionError((site, "unproved reclassification", proof))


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
