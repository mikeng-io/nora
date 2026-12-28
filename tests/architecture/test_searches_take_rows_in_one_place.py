"""Every search of the graph asks who may know a row in the one place that takes rows."""

import ast
from pathlib import Path

from nora.memory.adapters import query_engine_matches

#: They take no search's rows: one resolves citations of admitted messages, one reads a profile.
NOT_SEARCHES = {"exchange_rows", "claim_seeds"}


def _calls(function: ast.AsyncFunctionDef | ast.FunctionDef) -> set[str]:
    return {node.func.id for node in ast.walk(function)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}


def test_a_search_takes_its_rows_through_the_one_check_and_never_by_itself():
    tree = ast.parse(Path(query_engine_matches.__file__).read_text())
    calls = {node.name: _calls(node) for node in tree.body
             if isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef)}
    searches = {name for name in calls if name.endswith("_matches")}
    assert searches >= {"exact_matches", "ranked_matches", "time_matches"}
    assert {name for name in searches if "_told" not in calls[name]} == set()
    assert {name for name, called in calls.items()
            if "_admitted" in called} == {"_told", *NOT_SEARCHES}


def test_what_a_reader_searches_with_is_one_of_those_searches():
    store = Path(query_engine_matches.__file__).with_name("retrieval_store.py")
    [search] = [node for node in ast.walk(ast.parse(store.read_text()))
                if isinstance(node, ast.AsyncFunctionDef) and node.name == "search_matches"]
    awaited = {node.value.func.id for node in ast.walk(search)
               if isinstance(node, ast.Await) and isinstance(node.value, ast.Call)
               and isinstance(node.value.func, ast.Name)}
    assert awaited and all(name.endswith("_matches") for name in awaited)
