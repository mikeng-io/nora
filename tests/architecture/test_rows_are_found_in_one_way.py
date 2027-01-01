"""No reader of the graph writes who may read a row, or cuts candidates before they are admitted."""

import ast
from pathlib import Path

from nora.memory.adapters import query_engine
from tests.infra.nothing_lost import NOTHING_CLOSED

_HERE = Path(query_engine.__file__).parent
#: The two owners; and what a row is at all, which admission asks of every one.
OWNERS = {"query_engine_find", "query_engine_readable",
          "query_engine_rows", "query_engine_classes", "query_engine_clock", "query_engine_held"}
READERS = [
    *sorted({path.stem for path in _HERE.glob("query_engine*.py")} - OWNERS),
    "retrieval_store", "pass_anchors", "review_anchors", "learned_skills", "matters",
    "wake_questions", "subject_claims"]
RULES = {"graph_visible", "visible_to_reads", "aggregate_unavailable", "nora_graph_revoked",
         "nora_media_revoked", "visible_message_parent", "permits", "current_build_id"}
PLANES = {"origin_room", "lineage_room", "exposure", "hidden_at"}

WALK, TALK, MAP, OPENS, COUNT, WORK, INDEX, SAME = (
    "a walk along links, with a bound for each row",
    "what was said next in a talk, also where a line is gone; what is told of it is opened by id",
    "the map of past days, no row of the graph",
    "opens, looks up or asks about what was admitted or is named, and selects nothing",
    "a count: it tells of no row, and looks on until it has enough",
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
    COUNT: "query_engine_ranges.count_since",
    SAME: "query_engine_matches._messages query_engine_matches.exact_matches",
    WORK: """
        matters._open matters.matters_like query_engine_items._presence
        query_engine_items.item_keys query_engine_replay.ready_page_statement
        query_engine_review._due_lessons query_engine_review._guess_pages
        query_engine_review._lesson_pages query_engine_review.due_guesses
    """,
    INDEX: """
        query_engine_ranges.preceding_gatherings query_engine_search._approximate_vector_ids
        query_engine_search._exact_vector_scope query_engine_search._lexical_key_count
        query_engine_search._merge_room_keys query_engine_search._newest
        query_engine_search._ordered_vector_keys query_engine_search._talks
        query_engine_search._window_candidates query_engine_words._looked_up
    """,
}.items() for name in names.split()}


def _rule(node: ast.AST) -> bool:
    if isinstance(node, ast.Call):
        called = node.func
        name = called.attr if isinstance(called, ast.Attribute) else getattr(called, "id", "")
        column = called.value if isinstance(called, ast.Attribute) else None
        if name == "limit":  # Where `find` itself says how many, nothing is cut before the check.
            return not (isinstance(node.args[0], ast.Name) and node.args[0].id in ("TAKEN", "SIZE"))
        return name in RULES or (
            name in ("in_", "is_") and isinstance(column, ast.Attribute) and column.attr in PLANES)
    return isinstance(node, ast.Compare) and any(
        isinstance(side, ast.Attribute) and side.attr in PLANES
        and isinstance(side.value, ast.Name) and len(side.value.id) <= 4 and side.value.id != "row"
        for side in (node.left, *node.comparators))


def _writers(module: str) -> set[str]:
    found = set()
    for top in ast.parse((_HERE / f"{module}.py").read_text()).body:
        parts = top.body if isinstance(top, ast.ClassDef) else [top]
        found |= {f"{module}.{part.name}" for part in parts
                  if isinstance(part, ast.FunctionDef | ast.AsyncFunctionDef)
                  and any(map(_rule, ast.walk(part)))}
    return found


def test_only_the_two_owners_say_who_may_read_and_cut():
    assert set().union(*map(_writers, READERS)) == set(LEFT)


def _parts(text: str) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    return [part for top in ast.parse(text).body
            for part in (top.body if isinstance(top, ast.ClassDef) else [top])
            if isinstance(part, ast.FunctionDef | ast.AsyncFunctionDef)]


def _called(part: ast.AST, name: str) -> list[ast.Call]:
    return [node for node in ast.walk(part) if isinstance(node, ast.Call)
            and name == (getattr(node.func, "id", None) or getattr(node.func, "attr", None))]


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
