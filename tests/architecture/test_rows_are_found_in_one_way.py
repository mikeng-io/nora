"""No reader of the graph writes who may read a row, or cuts candidates before they are admitted."""

import ast
from pathlib import Path

import pytest

from nora.memory.adapters import query_engine
from tests.infra.nothing_lost import NOTHING_CLOSED

_HERE = Path(query_engine.__file__).parent
#: The two owners; and what a row is at all, which admission asks of every one.
OWNERS = {"query_engine_find", "query_engine_readable",
          "query_engine_rows", "query_engine_classes", "query_engine_clock", "query_engine_held"}
#: Whoever has to do with the engine reads the graph, whatever its module is called.
READERS = sorted(path.stem for path in _HERE.glob("*.py") if path.stem not in OWNERS and (
    path.stem.startswith("query_engine") or "adapters.query_engine" in path.read_text()))
RULES = {"graph_visible", "visible_to_reads", "aggregate_unavailable", "nora_graph_revoked",
         "nora_media_revoked", "visible_message_parent", "permits", "current_build_id",
         # A place that is given before anybody asks who may see the row that takes it.
         "row_number", "rank", "dense_rank", "ntile"}
PLANES = {"origin_room", "lineage_room", "exposure", "hidden_at"}
ASKED = {"in_", "not_in", "is_", "is_not", "is_distinct_from", "is_not_distinct_from", "any_"}

WALK, TALK, MAP, OPENS, UNDER, WORK, INDEX, SAME = (
    "a walk along links, with a bound for each row",
    "what was said next in a talk, also where a line is gone; what is told of it is opened by id",
    "the map of past days, no row of the graph",
    "opens, looks up or asks about what was admitted or is named, and selects nothing",
    "whether the matter that one hangs under goes on: of what these readers may perhaps see",
    "code's own work, shown to nobody",
    "an index path: its bound is said, or a looser one than the places",
    "holds an edit against its message, or asks that there is a build, and nobody's leave")
#: What is left, each with its reason. It may only become shorter.
LEFT = {name: why for why, names in {
    WALK: """
        query_engine_edges._newest_links query_engine_edges.adjacent_ids
        query_engine_edges.adjacent_structure query_engine_edges.successor_keys
        query_engine_holdings._leaving
    """,
    TALK: "query_engine_ranges.own_words query_engine_ranges.said_next",
    MAP: """
        query_engine_days._computed query_engine_days._episodes query_engine_days._folds
        query_engine_days._lines query_engine_days._place query_engine_days._polls
        query_engine_days._seen query_engine_days._seen_elsewhere
        query_engine_days._trip
    """,
    OPENS: """
        query_engine_load._deed_details query_engine_load._document_entries
        query_engine_member._cleared
        query_engine_ranges.change_askers query_engine_ranges.delivery_keys
        query_engine_ranges.occurrence_counts query_engine_ranges.private_line_said
        query_engine_session._permits query_engine_session.anchor_keys
        query_engine_session.message_keys query_engine_skills.any_live_skill
        query_engine_standing._known query_engine_standing._standing
        query_engine_told._newest query_engine_told._stands
        subject_claims._disputed subject_claims.actionable_claims
    """,
    UNDER: "matters._goes_on",
    SAME: "query_engine_matches._messages query_engine_matches.exact_matches",
    WORK: """
        admission_rows._batch admission_rows._select condition_matcher._act
        condition_matcher._identity_event condition_matcher._revision_time
        condition_matcher._series_pending condition_matcher.named_answer
        delivery_arbitration._acts delivery_arbitration.check_deliveries
        delivery_arbitration.read matters.matters_like matters.standing_alone
        query_engine_items._presence
        query_engine_items.item_keys query_engine_replay.ready_page_statement
        query_engine_review._due_lessons query_engine_review._guess_pages
        query_engine_review._lesson_pages query_engine_review.due_guesses
    """,
    INDEX: """
        query_engine_search._approximate_vector_ids
        query_engine_search._exact_vector_scope query_engine_search._lexical_key_count
        query_engine_search._merge_room_keys query_engine_search._newest
        query_engine_search._ordered_vector_keys
        query_engine_search._window_candidates query_engine_words._looked_up
        query_engine_words._weighed
    """,
}.items() for name in names.split()}


#: What lets a closed row through, for each is asked about again when `find` opens it.
PERHAPS = {"perhaps_readable", "in_open_rooms", "readable_by_room", "item_lines",
           "_search_scope", "_indexed", "_reachable", "_here"}
#: What is computed from rows that nobody opens, and so from those that are open for certain.
SURELY = {"query_engine_search._talks"}
COMPUTED = {"count", "sum", "avg", "min", "max", "bool_or", "bool_and", "first_value",
            "lag", "lead", "row_number", "rank", "dense_rank", "ntile"}
#: Where an index is asked for so many rows before they are opened, and more than a bound says is
#: told as a bound: what a closed row that SQL cannot tell may still do there.
BOUNDS = {
    "query_engine_search._newest_lexical_scope": "takes one of the newest 13,000 that words search",
    "query_engine_search._reachable": "the same, as the index by room and time can tell",
    "query_engine_search.lexical_ranks": "none: each that is found is opened",
    "query_engine_search._window_candidates": "takes one of 32 that are looked at outside the time",
    "query_engine_search.vector_ids": "takes one of the places that the index for meaning gives",
    "query_engine_search._ordered_vector_keys": "takes one of 9,100 whose meaning is compared",
    "query_engine_search._note_lexical_only": "is counted in what an eval alone is told",
    "query_engine_search._search_scope": "none: it is the form itself",
}


def _columns(part: ast.AST) -> set[str]:
    """The names that stand for the columns of a table, as in `claim = CLAIM.c`."""
    found = set()
    for node in ast.walk(part):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                names = target.elts if isinstance(target, ast.Tuple) else [target]
                values = node.value.elts if isinstance(node.value, ast.Tuple) and isinstance(
                    target, ast.Tuple) else [node.value] * len(names)
                found |= {name.id for name, value in zip(names, values, strict=False)
                          if isinstance(name, ast.Name) and any(
                              isinstance(one, ast.Attribute) and one.attr == "c"
                              for one in ast.walk(value))}
    return found


def _plane(node: ast.AST, columns: set[str]) -> bool:
    """Whether it is a column that says who may be shown a row, and not that of a row in hand."""
    if not (isinstance(node, ast.Attribute) and node.attr in PLANES):
        return False
    of = node.value
    return (isinstance(of, ast.Attribute) and of.attr == "c") or (isinstance(of, ast.Name) and (
        of.id in columns or (len(of.id) <= 4 and of.id != "row")))


def _rule(node: ast.AST, columns: set[str] = frozenset()) -> bool:
    if isinstance(node, ast.Call):
        called = node.func
        name = called.attr if isinstance(called, ast.Attribute) else getattr(called, "id", "")
        if name in ("limit", "fetch"):  # Where `find` itself says how many, nothing is cut early.
            return not (isinstance(node.args[0], ast.Name) and node.args[0].id in ("TAKEN", "SIZE"))
        return name in RULES or (name in ASKED and isinstance(called, ast.Attribute)
                                 and _plane(called.value, columns))
    return isinstance(node, ast.Compare) and any(
        _plane(side, columns) for side in (node.left, *node.comparators))


def _writers(module: str) -> set[str]:
    tree = ast.parse((_HERE / f"{module}.py").read_text())
    known, found = _columns(ast.Module([one for one in tree.body if isinstance(one, ast.Assign)],
                                       [])), set()
    for part in _parts(tree):
        columns = known | _columns(part)
        if any(_rule(node, columns) for node in ast.walk(part)):
            found.add(f"{module}.{part.name}")
    return found


def test_only_the_two_owners_say_who_may_read_and_cut():
    assert set().union(*map(_writers, READERS)) == set(LEFT)


def _parts(text: str | ast.Module) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    return [part for top in (ast.parse(text) if isinstance(text, str) else text).body
            for part in (top.body if isinstance(top, ast.ClassDef) else [top])
            if isinstance(part, ast.FunctionDef | ast.AsyncFunctionDef)]


def _called(part: ast.AST, name: str) -> list[ast.Call]:
    return [node for node in ast.walk(part) if isinstance(node, ast.Call)
            and name == (getattr(node.func, "id", None) or getattr(node.func, "attr", None))]


def _named(part: ast.AST) -> set[str]:
    return {name for node in ast.walk(part) if isinstance(node, ast.Call)
            if (name := getattr(node.func, "id", None) or getattr(node.func, "attr", None))}


def _readers() -> dict[str, ast.AST]:
    return {f"{module}.{part.name}": part for module in READERS
            for part in _parts((_HERE / f"{module}.py").read_text())}


@pytest.mark.parametrize("written", [
    "CLAIM.c.origin_room == room", "claim.origin_room == room", 'CLAIM.c.exposure != "operator"',
    "c.origin_room.is_not(None)", 'c.exposure.not_in(("operator",))', "c.lineage_room.in_(rooms)",
    "sa.func.row_number().over(partition_by=c.part)", "rows.limit(each)", "graph_visible(CLAIM)"])
def test_each_way_to_write_it_by_hand_is_known(written):
    assert any(_rule(node, {"claim"}) for node in ast.walk(ast.parse(written)))


def test_what_is_computed_from_rows_is_computed_from_those_open_for_certain():
    """SQL that may let a closed row through is for what is opened one by one, and for nothing that
    a closed row would change: no weight, no count, no turn."""
    used = {name: _named(part) for name, part in _readers().items()}
    assert {name for name, calls in used.items() if "surely_readable" in calls} == SURELY
    loose = {name for name, calls in used.items() if calls & PERHAPS}
    assert {name for name in loose if name.startswith("query_engine_search.")} == BOUNDS.keys()
    assert not {name: sorted(wrong) for name in loose - BOUNDS.keys() if (wrong := {
        node.attr for node in ast.walk(_readers()[name]) if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Attribute) and node.value.attr == "func"} & COMPUTED)}


def test_no_reader_drops_what_could_not_be_read():
    """What `find` gives has no way to its rows that does not say it; what is opened by id says it
    beside the rows, and whoever takes them has to look."""
    opens = {"open_rows", "resolve_rows", "edge_batch", "edges", "later_items"}
    looks = {"status", "cause", "whole", "reasons", "rows_withheld", "carrying", "stop"}
    helpers = {"_opened", "_records", "_live", "_reasons", "_structure", "_touched_intentions",
               "unless_unavailable", "take"}
    dropped = []
    for name, part in _readers().items():
        seen = {node.attr for node in ast.walk(part) if isinstance(node, ast.Attribute)}
        assert "_ended" not in seen, f"{name} goes round what `Found` has to say"
        takes = [node for node in ast.walk(part)
                 if isinstance(node, ast.Attribute) and node.attr == "values"]
        if _named(part) & opens and takes and not (seen & looks or _named(part) & helpers):
            dropped.append(name)
    assert not dropped


def test_every_reader_is_asked_beside_rows_that_are_kept_back():
    readers = {f"{path.stem}.{part.name}" for path in _HERE.rglob("*.py")
               if "query_engine_find import" in (text := path.read_text())
               for part in _parts(text) if any(
                   isinstance(call.func, ast.Name) for call in _called(part, "find"))}
    asked = {name.value for path in Path(__file__).parents[1].rglob("test_*.py")
             if path != Path(__file__) and "beside_closed_rows" in (text := path.read_text())
             for part in _parts(text) for mark in part.decorator_list
             for call in _called(mark, "beside_closed_rows") for name in call.args}
    assert asked == readers, "each reader has one test with the mark `beside_closed_rows`"
    assert NOTHING_CLOSED.keys() <= readers
