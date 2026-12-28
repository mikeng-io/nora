"""Mechanically prove structural graph reads at their payload boundaries."""

import ast
from collections import Counter
from collections.abc import Callable
from functools import cache
from pathlib import Path

import pytest

from tests.architecture.graph_reader_composed_guards import (
    node_fingerprint,
)
from tests.architecture.graph_reader_scan import (
    Site,
    _fingerprint,
    _scoped_nodes,
    _statement_dependencies,
    _symbols,
)
from tests.architecture.test_graph_restore_copy_boundary import (
    require_trusted_restore_copy_boundary,
)

_REPLY_COLUMNS = {"id", "unit", "pass", "act_id", "act_kind", "verdict", "fulfils"}
DELIVERY_PROJECTIONS = {
    Site("nora.memory.adapters.proactive_claims", "_reply_recorded", key): _REPLY_COLUMNS
    for key in ("b0a8f0f9306decc1daa2", "af434516e1acc4f41902")
} | {
    Site("nora.memory.adapters.delivery_arbitration", "_acts", "005dcf0eecfca9beb270"): {
        "id", "unit", "act_id", "act_kind", "verdict", "authority_intention", "destination",
        "asserted_at", "fulfils",
    },
    # The time and the id only order the acts of one destination.
    Site("nora.memory.adapters.act_store", "SqlActStore._find", "840451e1aab048a0644e"): {
        "id", "asserted_at", "executor", "destination", "authority_identity",
        "authority_intention", "trigger_id", "origin_room", "guarantee", "unit", "act_kind",
        "ordinal", "idempotency_key", "fulfils",
    },
    # The about-link reads only pointer keys and the planes it inherits.
    Site("nora.memory.adapters.write_engine", "_computed_about", "98356b8fe82e6d0b1735"): {
        "id", "unit", "state", "exposure", "lineage", "pointer_kind", "pointer_ref",
    },
    # The head read keeps its join on the fixed observation keys and drops one plane.
    Site("nora.memory.adapters.stored_aggregate_inputs", "AggregateInputs.heads",
         "d7980f7c9d92dff36443"): {
        "<dynamic column>", "<raw projection>", "exposure", "high", "id", "identities",
        "lineage", "slot", "state", "unit",
    },
}

HELD_BUILD_IMAGE = Site("nora.subject.evidence", "_current_build", "7ada7aea428178ac338f")

_GRADE_EXISTS = Site("nora.memory.adapters.review_grades", "check_grade", "9d829b6a1a03017a859f")
_REACTION_PLACEMENT = Site("nora.infra.sql.record_store", "SqlRecordStore.append_reaction",
                           "14b9f39d2eedb2f26096")
_EMPTY_RESTORE = Site("nora.infra.sql.snapshot_at", "_refuse_a_target_that_holds_rows",
                      "798207f21d08cd0ccbdf")
_SUBJECT_CLAIMS = "nora.memory.adapters.subject_claims"
PORTAL_DELETE_SITES = frozenset({
    Site(_SUBJECT_CLAIMS, "_citations", "67e15503e945928b027f"),
    Site(_SUBJECT_CLAIMS, "_citations", "d3f2217b8272e422445f"),
})
MOBILITY_COVERAGE = Site(
    "nora.infra.sql.mobility", "SqlMobilityStore.unavailable_windows", "c7644bff89cec323ef07",
)
_SEARCH = "nora.memory.adapters.graph_search"
_SNAPSHOT = "nora.infra.sql.snapshot_at"
_SEARCH_REFRESH = frozenset({
    Site(_SEARCH, "rebuild_graph_search", "203ae58c8435af79c735"),
    Site(_SEARCH, "rebuild_graph_search", "9d6b8095e2307e3346a3"),
})
_RESTORE_INSERT = frozenset({
    Site(_SNAPSHOT, "seed", "db89bb79a4db1da9f0bc"),
    Site(_SNAPSHOT, "seed", "df74ea054ba4b3ebdd16"),
})
_REFRESH_SQL = [
    "SELECT nora_graph_search_refresh(:unit, graph_id, table_name) FROM ({}) keys "
    "WHERE graph_id IS NOT NULL ORDER BY graph_id, table_name",
    "SELECT s.graph_id, coalesce(s.table_name, r.table_name) FROM graph_search s "
    "JOIN registry r ON (s.graph_id, s.unit) = (r.id, r.unit) WHERE s.unit = :unit",
    "SELECT {} AS graph_id, '{}' AS table_name FROM {} WHERE unit = :unit",
]
_RESTORE_SQL = (
    'INSERT INTO "{}" ({}) SELECT {} FROM {}, '
    'jsonb_populate_record(NULL::"{}", j.image) AS r{}'
)
_PARENT_EXISTS = '(({}) OR EXISTS (SELECT 1 FROM "{}" p WHERE {}))'

_SCOPED_COLUMNS = {
    ("nora.infra.sql.record_store", "SqlRecordStore.append_edit"): {"sender_id"},
    ("nora.infra.sql.record_store", "SqlRecordStore.find_edited"): {"message_id"},
    ("nora.infra.sql.item_retention", "expired_between"): {"from", "to"},
    ("nora.infra.sql.observations", "_resolve_target_row"): {
        "message_id", "platform_message_ids_json", "sender_id",
    },
    ("nora.infra.sql.observations", "relink_arriving_targets"): {"target_key", "target_message_id"},
    ("nora.infra.sql.snapshot_at", "plan"): {"op"},
    ("nora.infra.sql.social_stream", "SqlSocialStreamStore._readable"): {"source_state"},
    ("nora.memory.adapters.condition_matcher", "SqlIntentionBatch._has_expired_inputs"): {
        "from", "identity", "to",
    },
    ("nora.memory.adapters.condition_matcher", "SqlIntentionBatch._identity_event"): {
        "from", "identity", "to",
    },
    ("nora.memory.adapters.condition_matcher", "SqlIntentionBatch._revision_time"): {
        "op", "row_key",
    },
    ("nora.memory.adapters.delivery_arbitration", "_acts"): {
        "act_id", "authority_intention", "destination", "fulfils",
    },
    ("nora.memory.adapters.delivery_arbitration", "_heads"): {
        "child", "edge_id", "parent", "pointer_kind", "target",
    },
    ("nora.memory.adapters.delivery_arbitration", "_identities"): {
        "child", "edge_id", "parent", "pointer_kind", "target",
    },
    ("nora.memory.adapters.delivery_arbitration", "_include_authorities"): {"owed_to"},
    ("nora.memory.adapters.intention_lineage", "intention_lineages"): {"head"},
    ("nora.memory.adapters.proactive_claims", "_reply_sent"): {"act_id", "fulfils"},
    ("nora.memory.adapters.proactive_claims", "_silence"): {"output_kind", "silence_reason"},
    ("nora.memory.adapters.verify", "_Batch.window"): {"head"},
}


def structural_columns_for(site: Site, columns: set[str]) -> set[str]:
    return columns | _SCOPED_COLUMNS.get((site.module, site.symbol), set())


class _ExplicitTupleBindings(ast.NodeTransformer):
    def visit_Assign(self, node: ast.Assign) -> ast.Assign | list[ast.Assign]:
        if (len(node.targets) == 1 and isinstance(node.targets[0], ast.Tuple)
                and isinstance(node.value, ast.Tuple)
                and len(node.targets[0].elts) == len(node.value.elts)
                and all(isinstance(target, ast.Name) for target in node.targets[0].elts)
                and all(isinstance(value, ast.Attribute) and value.attr == "c"
                        and isinstance(value.value, ast.Name) and value.value.id.isupper()
                        for value in node.value.elts)):
            return [ast.copy_location(ast.Assign(targets=[target], value=value), node)
                    for target, value in zip(node.targets[0].elts, node.value.elts, strict=True)]
        return node


@cache
def _explicit_bindings(source: str | None) -> str | None:
    return ast.unparse(_ExplicitTupleBindings().visit(ast.parse(source))) if source else source


def structural_dependencies(
    site: Site, load: Callable[[str], str | None],
) -> tuple[frozenset[str], frozenset[str]]:
    # Keep the actual query fingerprint and make tuple column aliases visible.
    return _statement_dependencies(site, lambda module: _explicit_bindings(load(module)))


def test_structural_dependencies_follow_unpacked_column_aliases():
    source = (
        "def check():\n"
        "    act, outcome = NORA_ACT.c, NORA_ACT_OUTCOME.c\n"
        "    return sa.select(act.id, outcome.verdict).where(outcome.act_id == act.id)\n"
    )

    def columns(text: str) -> frozenset[str]:
        owner = ast.parse(text).body[0]
        assert isinstance(owner, ast.FunctionDef) and isinstance(owner.body[-1], ast.Return)
        query = owner.body[-1].value
        assert query is not None
        site = Site("nora.example", "check", _fingerprint(query))
        tables, found = structural_dependencies(site, lambda _: text)
        assert tables == {"nora_act", "nora_act_outcome"}
        return found

    assert columns(source) == {"id", "verdict", "act_id"}
    widened = source.replace("outcome.verdict", "outcome.result")
    assert columns(widened) == {"id", "result", "act_id"}


def _literal(node: ast.AST) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(str(part.value) if isinstance(part, ast.Constant) else "{}"
                       for part in node.values)
    return ""


def _owned(module: str, symbol: str, load: Callable[[str], str | None]):
    tree = ast.parse(load(module) or "")
    owner, = (node for node, name in _symbols(tree) if name == symbol)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    texts = [_literal(node) for node in _scoped_nodes(owner)
             if isinstance(node, (ast.Constant, ast.JoinedStr))
             and not isinstance(parents.get(node), (ast.JoinedStr, ast.Expr))]
    return tree, owner, parents, [text for text in texts if "SELECT" in text]


def _search_refresh_returns_nothing(load: Callable[[str], str | None]) -> None:
    # Key-only paths feed the refresh, which deletes a revoked row's search text.
    _, owner, parents, statements = _owned(_SEARCH, "rebuild_graph_search", load)
    assert sorted(statements) == _REFRESH_SQL, statements
    executions = [node for node in _scoped_nodes(owner) if isinstance(node, ast.Call)
                  and isinstance(node.func, ast.Attribute) and node.func.attr == "execute"]
    assert len(executions) == 1, executions
    awaited = parents[executions[0]]
    assert isinstance(awaited, ast.Await) and isinstance(parents[awaited], ast.Expr)


def _restore_insert_returns_a_count(load: Callable[[str], str | None]) -> None:
    # Rows come from trusted-copy images; graph tables are probed only for a parent.
    tree, seed, parents, _ = _owned(_SNAPSHOT, "seed", load)
    built, = (node for node in _scoped_nodes(seed) if isinstance(node, ast.Assign)
              and ast.unparse(node.value) == "sa.text(_insert_sql(table, columns))")
    assert [ast.unparse(target) for target in built.targets] == ["sql"]
    used, = (node for node in _scoped_nodes(seed) if isinstance(node, ast.Name)
             and node.id == "sql" and isinstance(node.ctx, ast.Load))
    execute, awaited = parents[used], parents[parents[used]]
    assert isinstance(execute, ast.Call) and execute.args[0] is used
    assignment = parents[awaited]
    assert isinstance(awaited, ast.Await) and isinstance(assignment, ast.Assign)
    assert [ast.unparse(target) for target in assignment.targets] == ["result"]
    counted = [parents[node] for node in _scoped_nodes(seed) if isinstance(node, ast.Name)
               and node.id == "result" and isinstance(node.ctx, ast.Load)]
    assert counted and all(isinstance(read, ast.Attribute) and read.attr == "rowcount"
                           for read in counted)
    _, insert, _, statements = _owned(_SNAPSHOT, "_insert_sql", load)
    defaults = {arg.arg: _literal(value)
                for arg, value in zip(insert.args.kwonlyargs, insert.args.kw_defaults, strict=True)}
    assert defaults == {"images": "jsonb_array_elements(CAST(:rows AS jsonb)) AS j(image)"}
    assert sorted(statements) == sorted([_RESTORE_SQL, _PARENT_EXISTS]), statements
    defaults = [node.value for node in tree.body if isinstance(node, ast.AnnAssign)
                and node.value is not None and ast.unparse(node.target) == "BACKFILLED"]
    assert len(defaults) == 1 and "SELECT" not in ast.unparse(defaults[0]).upper()


_REGISTRATION_WRITES = {
    Site("nora.infra.sql.cognitive_graph_store", "_insert_computed_query_in",
         "c3c1f8899fb28f859a1b"): "write-base",
    Site("nora.infra.sql.cognitive_graph_store", "_insert_computed_query_in",
         "fe7c4ac1940b19ef351b"): "write-base",
    Site("nora.memory.adapters.stored_aggregate_inputs", "AggregateInputs._load",
         "e20f888886d28e25b07a"): None,
    Site("nora.memory.adapters.stored_aggregate_inputs", "AggregateInputs.heads",
         "c2cc70477426d8ec1de0"): "write-base",
    Site("nora.memory.adapters.stored_aggregate_inputs", "AggregateInputs.rollups",
         "1744af153d80f04c58a8"): None,
    Site("nora.memory.adapters.stored_aggregate_inputs", "AggregateInputs.spans",
         "8415e896b7be1758442d"): None,
    Site("nora.memory.adapters.stored_item_planes", "item_page",
         "1d17afd038335573d361"): "unregistered-intake",
    Site("nora.memory.adapters.stored_item_planes", "item_page",
         "3430d1a00c795dd4a213"): "unregistered-intake",
    Site("nora.memory.adapters.stored_item_planes", "_placed",
         "4b5743314186cc489c05"): "unregistered-intake",
    Site("nora.memory.adapters.stored_item_planes", "_placed",
         "e0a3a132f411f57e3b8a"): "unregistered-intake",
    Site("nora.memory.adapters.stored_item_planes", "_write_page",
         "33c2db45495e4d1092a1"): "write-base",
    Site("nora.memory.adapters.stored_item_planes", "_write_page",
         "3b3071029ee091f1ebae"): "write-base",
    Site("nora.memory.adapters.stored_item_planes", "_write_page",
         "a880e746debad92b341c"): "write-base",
    Site("nora.memory.adapters.stored_item_planes", "_write_page",
         "95f94d7c627e0aa5e514"): "write-base",
    Site("nora.memory.adapters.stored_item_planes", "_signature",
         "a912cc41ffbfd83af0ca"): "unregistered-intake",
    Site("nora.memory.adapters.stored_item_planes", "_signature",
         "b3b367ffc058ca8e8393"): "unregistered-intake",
    Site("nora.memory.adapters.stored_item_planes", "ItemPlanes.register",
         "c0b089d0cf5eb0210d2d"): "write-base",
    Site("nora.memory.adapters.register_stored", "_rebuild_graph_projection",
         "e8e5c29ef6fc51498750"): "write-base",
    Site("nora.memory.adapters.stored_row_registration", "_register_keys",
         "be333752c932522e7543"): "write-base",
    Site("nora.memory.adapters.stored_row_registration", "_insert_copies",
         "957d4a9e9501571e5943"): "write-base",
}


def reader_classification(entry: dict) -> tuple:
    fields = ("guard", "excuse", "reachable_from", "proof")
    proof = entry.get("reclassification")
    # The reader gate verifies this revision's owner and the projected columns.
    if proof and proof.get("proof_kind") == "structural-columns":
        proof = {**proof, "owner": None}
    return (*[entry.get(name) for name in fields], proof)


def computed_registration_writes(
    rows: dict[Site, dict], old: dict[Site, dict], load: Callable[[str], str | None],
) -> Counter[Site]:
    # The exact page projections stay inside registration. Scope is resolved before the
    # inserts and only page metadata, write payloads and inherited planes cross SQL.
    found: Counter[Site] = Counter()
    for site in _REGISTRATION_WRITES.keys() & rows.keys() - old.keys():
        entry = rows[site]
        excuse = _REGISTRATION_WRITES[site]
        assert entry["guard"] == ("excused" if excuse else "guarded"), site
        assert entry.get("excuse") == excuse and entry.get("reachable_from") is None, site
        assert entry["count"] == 1, site
        assert node_fingerprint(site.module, site.symbol, load) == entry["owner"], site
        if site.symbol in {"_insert_computed_query_in", "ItemPlanes.register"}:
            _, writer, _, _ = _owned(site.module, site.symbol, load)
            returns = {ast.unparse(node.value) for node in _scoped_nodes(writer)
                       if isinstance(node, ast.Return) and node.value is not None}
            expected = {"(0, batch.size)", "(count, batch.size - originals)"}
            assert returns == (expected if site.symbol == "ItemPlanes.register" else set()), site
        found[site] = 1
    return found


# Reads moved to another symbol of their own module: the new site and the old one.
#: A module that is gone; one read of it was kept elsewhere.
_RECONSTRUCTION = "nora.infra.sql.snapshot"
_RELOCATED_READERS = {
    # The same visible receipt, now the only kind of row the effects still read.
    Site("nora.subject.effects", "_visible_receipt", "bf9e9b439bff268571cb"):
        Site("nora.subject.effects", "_visible_effect_source", "bf9e9b439bff268571cb"),
    # A trial's transcript at an instant, all that was kept of the old reconstruction.
    Site("nora.subject.sandbox", "_transcript_at", "43d11fa0f89f771fd8b0"):
        Site(_RECONSTRUCTION, "_transcript", "43d11fa0f89f771fd8b0"),
    # The dispute's locked claim read, now shared with the intake operation path, which
    # narrows it to a row the shared claim rule still allows.
    Site("nora.memory.adapters.memory_intake", "_lock_claim", "6002ba50f96c6cb64e51"):
        Site("nora.memory.adapters.memory_intake", "SqlMemoryIntake.dispute",
             "5d997496165324bc0dac"),
    # The clock's locked read of what falls due, also used to settle a unit that was off.
    Site("nora.memory.adapters.graph_clock", "scheduled_intentions", "6a822bee0d818509b0cb"):
        Site("nora.memory.adapters.graph_clock", "SqlDueSchedules._intentions",
             "6a822bee0d818509b0cb"),
} | {
    # Whether a pass sent its reply, which a changed series also asks about its earlier days.
    Site("nora.memory.adapters.proactive_claims", "_reply_sent", key):
        Site("nora.memory.adapters.proactive_claims", "_reply_recorded", key)
    for key in ("02d6b6cc562fb64892f3", "2b24c221650410f29233", "b4c97e6d70ba2056ba43")
} | {
    # The write half of the admission store, now the write engine's; each read is as it was.
    Site("nora.memory.adapters.write_engine", *read):
        Site("nora.memory.adapters.admission_store", *read)
    for read in (("_computed_about", "0093e2e285c3bd93ae30"),
                 ("_lesson_inventory", "fa52d8593194094ce2b6"))
}


def relocated_readers(
    current: Counter[Site], prior: Counter[Site], before: dict[Site, dict],
    after: dict[Site, dict],
) -> Counter[Site]:
    """A relocated read keeps its classification and never grows, and keeps its module or else its
    symbol and statement; each pair is named."""
    moved: Counter[Site] = Counter()
    for new in current - prior:
        if (old := _RELOCATED_READERS.get(new)) is None:
            continue
        if old.module == _RECONSTRUCTION:
            gone = Path(__file__).parents[2] / f"{old.module.replace('.', '/')}.py"
            assert not gone.exists(), (old, new)
        else:
            assert old.module == new.module or old == new._replace(module=old.module), (old, new)
        assert old not in current and prior[old] >= current[new], (old, new)
        assert reader_classification(before[old]) == reader_classification(after[new]), (old, new)
        moved[new] = current[new]
    return moved


# Keyed lookups that only steer one write: the exact projection and the write it feeds.
_KEYED_WRITE_BASES = {
    # A stay copy already live for this build and unit is reused, not inserted again.
    Site("nora.infra.sql.aggregate_writes", "AggregateWrites.store_presence",
         "e90937020ddbee1d4077"): ("sa.select(table.c.id)", "sa.insert(table)"),
    # The live rows of older builds that the new build no longer has are only retired.
    Site("nora.infra.sql.aggregate_writes", "AggregateWrites.retire_missing_build",
         "fabd0cfffb208a9890d6"): ("sa.select(table)", "self.retire(conn, table, left.values())"),
    # The withdrawn message's unit and key pick the claim-unit lock and the revocation.
    Site("nora.infra.sql.item_retention", "hide_message_in",
         "fb00ba826c04f677d5e6"): ("sa.select(c.unit, c.graph_id)", "sa.update(MESSAGES)"),
}


def keyed_write_bases(
    rows: dict[Site, dict], old: dict[Site, dict], load: Callable[[str], str | None],
) -> Counter[Site]:
    found: Counter[Site] = Counter()
    for site in _KEYED_WRITE_BASES.keys() & rows.keys() - old.keys():
        entry = rows[site]
        assert entry["guard"] == "excused" and entry.get("excuse") == "write-base", site
        assert entry["count"] == 1 and entry.get("reachable_from") is None, site
        assert node_fingerprint(site.module, site.symbol, load) == entry["owner"], site
        require_write_base_statement(site, load)
        found[site] = 1
    return found


def require_write_base_statement(site: Site, load: Callable[[str], str | None]) -> None:
    if site in _SEARCH_REFRESH:
        _search_refresh_returns_nothing(load)
    elif site in _RESTORE_INSERT:
        _restore_insert_returns_a_count(load)
    elif site in _KEYED_WRITE_BASES:
        projection, write = _KEYED_WRITE_BASES[site]
        _, owner, _, _ = _owned(site.module, site.symbol, load)
        calls = [node for node in _scoped_nodes(owner) if isinstance(node, ast.Call)]
        read, = (node for node in calls if _fingerprint(node) == site.fingerprint)
        selects = [ast.unparse(node) for node in ast.walk(read) if isinstance(node, ast.Call)
                   and ast.unparse(node.func) == "sa.select"]
        assert selects == [projection], (site, selects)
        assert any(ast.unparse(node) == write for node in calls), site


def require_bound_structural_statement(site: Site, load: Callable[[str], str | None]) -> None:
    if site in PORTAL_DELETE_SITES:
        _require_portal_delete_boundary(load(site.module) or "")
        return
    if site == MOBILITY_COVERAGE:
        require_mobility_overlap_proof(load)
        return
    if site == _REACTION_PLACEMENT:
        owner, = (node for node, name in _symbols(ast.parse(load(site.module) or ""))
                  if name == site.symbol)
        query, = (node for node in _scoped_nodes(owner) if _fingerprint(node) == site.fingerprint)
        predicates, = [node for node in ast.walk(query) if isinstance(node, ast.comprehension)]
        assert ast.literal_eval(predicates.iter) == (
            "platform", "account_key", "conversation_id", "thread", "object_ref",
        ), site
        return
    if site == _EMPTY_RESTORE:
        require_trusted_restore_copy_boundary()
        assert node_fingerprint(site.module, "copied_tables", load) == "411af0c46ab8a52fc857"
        return
    if site == _GRADE_EXISTS:
        grade = node_fingerprint(site.module, "current_grade", load)
        assert grade == "c6ff7a04fcb7b1254d60", site


def _require_portal_delete_boundary(source: str) -> None:
    tree = ast.parse(source)
    owner, = (node for node, name in _symbols(tree) if name == "_citations")
    expected = ast.parse(
        "~sa.exists(sa.select(MESSAGE_DELETE.c.id).where(MESSAGE_DELETE.c.message_id == msg.id))",
        mode="eval",
    ).body
    assert any(
        isinstance(node, ast.Assign) and ast.unparse(node) == "edge, msg = (EDGE.c, MESSAGES.c)"
        for node in _scoped_nodes(owner)
    ), "The delete test must bind the native parent message"
    predicates = [
        arg for node in _scoped_nodes(owner)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr == "where"
        for arg in node.args if ast.dump(arg) == ast.dump(expected)
    ]
    assert len(predicates) == 1, "Only structural existence decides if the parent was deleted"

    def delete_references(node: ast.AST) -> set[ast.Name]:
        return {part for part in ast.walk(node)
                if isinstance(part, ast.Name) and part.id == "MESSAGE_DELETE"}

    assert delete_references(owner) == delete_references(predicates[0])


@pytest.mark.parametrize("after", [
    "sa.select(MESSAGE_DELETE.c.raw_json)",
    "sa.select(MESSAGE_DELETE.c.id, MESSAGE_DELETE.c.raw_json)",
])
def test_portal_delete_probe_cannot_read_marker_payload(after):
    root = Path(__file__).resolve().parents[2]
    source = (root / "nora/memory/adapters/subject_claims.py").read_text()
    _require_portal_delete_boundary(source)
    widened = source.replace("sa.select(MESSAGE_DELETE.c.id)", after)
    assert widened != source
    with pytest.raises(AssertionError):
        _require_portal_delete_boundary(widened)


def _held_build_query(source: str) -> ast.Call:
    owner, = (node for node, symbol in _symbols(ast.parse(source)) if symbol == "_current_build")
    statement, = (node for node in _scoped_nodes(owner) if isinstance(node, ast.Call)
                  and isinstance(node.func, ast.Attribute) and node.func.attr == "text")
    return statement


def require_held_build_key(site: Site, load: Callable[[str], str | None]) -> None:
    assert (site.module, site.symbol) == (HELD_BUILD_IMAGE.module, HELD_BUILD_IMAGE.symbol), site
    statement = _held_build_query(load(site.module) or "")
    assert _fingerprint(statement) == site.fingerprint, site
    sql = ast.literal_eval(statement.args[0])
    projection, _, filters = " ".join(sql.split()).partition(" FROM row_history ")
    assert projection == "SELECT (row_key->>'id')::bigint AS build_id", site
    assert filters == (
        "WHERE table_name = 'rollup_build' AND recorded_at <= :at "
        "AND (superseded_at IS NULL OR superseded_at > :at) AND op <> 'delete' "
        "AND image->>'status' = 'current'"
    ), site


def test_held_build_projection_declines_a_build_image():
    root = Path(__file__).resolve().parents[2]
    source = (root / "nora/subject/evidence.py").read_text()

    def check(text: str) -> None:
        require_held_build_key(
            HELD_BUILD_IMAGE._replace(fingerprint=_fingerprint(_held_build_query(text))),
            lambda _: text,
        )

    check(source)
    widened = source.replace("(row_key->>'id')::bigint AS build_id", "image")
    assert widened != source
    with pytest.raises(AssertionError):
        check(widened)


def require_mobility_overlap_proof(load: Callable[[str], str | None]) -> None:
    # The SQL only returns an overlap bit. Both real tool serializers use the
    # requested bounds, and the scoped placement probe remains part of the read.
    for module, symbol, fingerprint in (
        ("nora.infra.sql.aggregate_revocations", "held_mobility_overlap", "78164d12341301dced9e"),
        ("nora.infra.sql.mobility", "SqlMobilityStore._build_scope", "8f91ad9975a8ff079078"),
        ("nora.location.adapters.tools.been", "_location_query__been_through._been_through",
         "670cc52e25c8ef362054"),
        ("nora.location.adapters.tools.routine_read", "_routine_read__withhold_unavailable",
         "97e47e5cdb27d6353514"),
    ):
        assert node_fingerprint(module, symbol, load) == fingerprint, (module, symbol)


def require_typed_health_projection(site: Site, load: Callable[[str], str | None]) -> None:
    tree = ast.parse(load(site.module) or "")
    owner = next((node for node, symbol in _symbols(tree) if symbol == site.symbol), None)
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
    root = Path(__file__).resolve().parents[2]
    source = (root / "nora/infra/sql/source_health.py").read_text()
    site = Site(
        "nora.infra.sql.source_health", "SqlSourceHealthLog.transitions", "1889ab9a0b520dc8e7b5",
    )
    require_typed_health_projection(site, lambda _: source)
    raw = source.replace('marker.label("marker")', 'h.c.detail')
    assert raw != source
    with pytest.raises(AssertionError):
        require_typed_health_projection(site, lambda _: raw)


@pytest.mark.parametrize(("module", "before", "after"), [
    (_SEARCH, 'await conn.execute(statement, {"unit": unit})',
     'return await conn.execute(statement, {"unit": unit})'),
    (_SEARCH, '"SELECT s.graph_id, coalesce', '"SELECT s.text, coalesce'),
    (_SNAPSHOT, "int(result.rowcount or 0)", "len(result.all())"),
    (_SNAPSHOT, "AS r{where}'", "AS r{where} RETURNING *'"),
])
def test_write_base_proofs_refuse_a_returned_read(module, before, after):
    root = Path(__file__).resolve().parents[2]

    def load(name: str) -> str:
        source = (root / (name.replace(".", "/") + ".py")).read_text()
        return source.replace(before, after) if name == module else source

    original = (root / (module.replace(".", "/") + ".py")).read_text()
    assert load(module) != original
    for site in _SEARCH_REFRESH | _RESTORE_INSERT:
        require_write_base_statement(site, lambda name: (root / (
            name.replace(".", "/") + ".py")).read_text())
        if site.module == module:
            with pytest.raises(AssertionError):
                require_write_base_statement(site, load)
