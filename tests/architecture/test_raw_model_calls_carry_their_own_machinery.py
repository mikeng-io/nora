"""Every raw `chat.completions.create` carries what the SDK path gets for free.

The lesson check and vision read call the model without Strands (a tools-less adaptor needs no loop),
so each must carry `RetryPolicy`, bounded turns and tokens, a `MaxTokensReachedException` on cut-off
and `gen_ai.*` usage: without them a 429 is a silent `no_go`, a truncated body reaches a JSON parser
(an ERROR reported as a PASS) and cost is invisible. Call sites are DISCOVERED, then required or exempted with a reason.
"""

from __future__ import annotations

import ast
import copy
from collections.abc import Callable
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

#: What the SDK path provides and a raw call must therefore provide itself.
#: Each is checked on the ENCLOSING FUNCTION of the call, not on the module:
#: a module-level grep would pass on a file where some OTHER function has a
#: timeout, which is the proxy-for-identity failure this repo keeps hitting.
#:
#: `retry` is NOT here, and the reason is a gap rather than a decision. It is
#: a property of the client object rather than of the call site, so it would
#: have to be read off whoever builds the client — and nothing does: no test
#: reads it, and `nora/agent/factory.py::create_client` passes no
#: `max_retries`, so every raw caller inherits the OpenAI SDK's default of 2.
#: It is an unchosen setting, named here rather than implied by a facet list
#: that reads as exhaustive.
FACETS = ("timeout", "finish_reason", "usage")


def _enclosing_functions_with_raw_calls(
    root: Path | None = None,
) -> dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]]:
    """Every function under `nora/` containing a `*.completions.create(...)`.

    Matched on the attribute chain rather than on a variable name, because the
    receiver is spelled `self._client`, `client` and `self._openai` across the
    four and a name-based scan would miss the fifth spelling.
    """
    base = root if root is not None else ROOT
    found: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]] = {}
    for path in sorted((base / "nora").rglob("*.py")):
        rel = path.relative_to(base).as_posix()
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:                                # pragma: no cover
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for sub in ast.walk(node):
                if (
                    isinstance(sub, ast.Call)
                    and isinstance(sub.func, ast.Attribute)
                    and sub.func.attr == "create"
                    and isinstance(sub.func.value, ast.Attribute)
                    and sub.func.value.attr == "completions"
                ):
                    found.setdefault(rel, []).append(node)
                    break
    return found


#: The raw call sites, each with the facets it is REQUIRED to carry.
#:
#: A facet is listed as required unless there is a reason it cannot apply, and
#: the reason is written next to it — never omitted to make the gate green.
#: Reducing a requirement here is a design change and reads as one in review.
REQUIRED: dict[str, tuple[str, ...]] = {
    # A timeout, truncation check and token usage are required for the lesson check.
    "nora/app/raw_clients.py": ("timeout", "finish_reason", "usage"),
    "nora/agent/web_browse.py": ("timeout", "finish_reason", "usage"),
    # NOT `usage`, and the reason is structural rather than an oversight:
    # `nora.infra` may not import `nora.obs` (the layered-architecture
    # contract, enforced by `lint-imports`), so a raw client in this layer
    # cannot annotate a span at all.
    #
    # The live gap: a vision read exports as a generation costing zero tokens.
    # Closing it means carrying the counts out of `nora.infra` to a caller
    # that CAN annotate — `MediaDescription.provenance` already travels that
    # way for `media_caveat` — and that is a port-shape decision, weighed
    # against this file's own rule that usage belongs on the span and never in
    # a return type. Left for the operator to call rather than settled here.
    "nora/infra/vision/client.py": ("timeout", "finish_reason"),
}

#: Call sites that are NOT production raw clients, each with the reason.
EXEMPT: dict[str, str] = {
}


def test_every_raw_model_call_is_classified() -> None:
    """**The gate that catches the NEXT one.**

    Every raw client must carry the machinery. A new raw client is a red test
    rather than a silent different subset."""
    discovered = set(_enclosing_functions_with_raw_calls())
    classified = set(REQUIRED) | set(EXEMPT)

    unclassified = discovered - classified
    assert not unclassified, (
        f"these modules call the model without Strands and are neither "
        f"required to carry its machinery nor exempted: {sorted(unclassified)}. "
        f"Either add them to REQUIRED with the facets they must carry, or to "
        f"EXEMPT with the reason they are not a production model call."
    )

    # No subtrahend beyond `discovered`: a carve-out that cannot fire gives a
    # reader the false impression that something needed one.
    stale = classified - discovered
    assert not stale, (
        f"these are listed but no longer call the model: {sorted(stale)}. "
        f"A list that outlives what it describes stops being a gate."
    )


def _code_of(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """`ast.dump` of the function with its DOCSTRING REMOVED.

    A docstring that explains a check by name would satisfy the gate:
    `ast.dump` renders a docstring as an ordinary `Constant`, so deleting
    vision's `finish_reason == "length"` check would leave the gate green while
    `_checked`'s docstring still mentions it. The gate would be reading prose
    about the property instead of the property.

    Every facet here is a short identifier that any honest docstring will
    mention, so this is not an edge case — it is the default failure mode of
    matching tokens against a dumped tree.
    """
    stripped = copy.deepcopy(node)
    if (
        stripped.body
        and isinstance(stripped.body[0], ast.Expr)
        and isinstance(stripped.body[0].value, ast.Constant)
        and isinstance(stripped.body[0].value.value, str)
    ):
        del stripped.body[0]

    # EVERY string constant goes, not only the docstring: deleting the real
    # truncation check and leaving `log.debug("... finish_reason not checked",
    # ...)` would keep this green while a cut-off image description was
    # returned as complete. A facet has to be USED, and a mention inside a log
    # line is not a use.
    for sub in ast.walk(stripped):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            sub.value = ""
    return ast.dump(stripped)


def _names_called(node: ast.AST) -> set[str]:
    """Every function name invoked anywhere inside `node`."""
    out: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            name = getattr(sub.func, "attr", None) or getattr(sub.func, "id", None)
            if name:
                out.add(name)
    return out


def _on_the_call_path(
    rel: str, fn: ast.FunctionDef | ast.AsyncFunctionDef, identifier: str,
) -> bool:
    """Whether `identifier` appears anywhere on the call path through `fn`."""
    # BOTH DIRECTIONS: UP, since `VisionClient._create` is bounded by `describe` above it; DOWN, since
    # `finish_reason` and usage live in a shared helper. The walk starts from a NODE, not a name: by name,
    # two classes with a `complete` overwrite each other and the gate reads the wrong body.
    tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
    by_name: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            by_name.setdefault(node.name, []).append(node)
    every = [n for group in by_name.values() for n in group]

    # `fn` was parsed from the same source by `_enclosing_functions_with_raw_calls`,
    # so it is an equal-but-distinct node; match it back by position, which is
    # what makes two same-named methods distinguishable at the START.
    here = [
        n for n in by_name.get(fn.name, [])
        if (n.lineno, n.col_offset) == (fn.lineno, fn.col_offset)
    ]
    if not here:                                               # pragma: no cover
        return False

    def _closure(
        step: Callable[
            [ast.FunctionDef | ast.AsyncFunctionDef],
            list[ast.FunctionDef | ast.AsyncFunctionDef],
        ],
    ) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
        seen = {id(n): n for n in here}
        frontier = list(here)
        while frontier:
            for nxt in step(frontier.pop()):
                if id(nxt) not in seen:
                    seen[id(nxt)] = nxt
                    frontier.append(nxt)
        return list(seen.values())

    def _down(node):  # type: ignore[no-untyped-def]
        return [
            target
            for name in _names_called(node)
            for target in by_name.get(name, [])
        ]

    def _up(node):  # type: ignore[no-untyped-def]
        return [n for n in every if node.name in _names_called(n)]

    path = _closure(_down) + _closure(_up)
    return any(identifier in _code_of(node) for node in path) or (
        identifier == "wait_for" and any(_uses_asyncio_timeout(node) for node in path)
    )


def _uses_asyncio_timeout(node: ast.AST) -> bool:
    return any(
        isinstance(stmt, ast.AsyncWith) and any(
            isinstance(item.context_expr, ast.Call)
            and isinstance(item.context_expr.func, ast.Attribute)
            and isinstance(item.context_expr.func.value, ast.Name)
            and item.context_expr.func.value.id == "asyncio"
            and item.context_expr.func.attr == "timeout"
            for item in stmt.items
        )
        for stmt in ast.walk(node)
    )


@pytest.mark.parametrize(
    # Selected on the FACET NAME, like its two siblings: selecting on "has any
    # facet at all" would keep selecting an entry that dropped `timeout`
    # specifically.
    "rel", sorted(r for r, facets in REQUIRED.items() if "timeout" in facets),
)
def test_a_raw_call_bounds_itself(rel: str) -> None:
    """A bound on the call path.

    The bare `AsyncOpenAI` default is 600s x retries. On the gate that runs
    while the conversation's slot is HELD, so an unbounded one is not a slow
    background job — it is a room that stops answering."""
    for fn in _enclosing_functions_with_raw_calls()[rel]:
        assert _on_the_call_path(rel, fn, "wait_for"), (
            f"{rel}::{fn.name} calls the model with no bound on its path"
        )


@pytest.mark.parametrize(
    "rel", sorted(r for r, facets in REQUIRED.items() if "finish_reason" in facets),
)
def test_a_raw_call_reads_finish_reason(rel: str) -> None:
    """A raw completion does not raise on a cut-off the way a Strands agent's
    `MaxTokensReachedException` does — it returns `finish_reason="length"` and
    a silently truncated body, which can still parse as JSON into something
    shorter and wrong. That is an ERROR reported as a PASS.

    **This is a presence check, not a value check, and the difference is real.**
    Replacing the gate's `finish_reason=choice.finish_reason or ""` with a
    literal `finish_reason="stop"` leaves every test in this file green: the
    token still appears, and what it appears in is no longer the provider's
    answer. Closing that here would mean dataflow analysis in an AST gate;
    what closes it instead is a unit test per client that makes the provider
    report a cut-off and asserts it comes back —
    `tests/unit/test_gate_model_client_trace.py::test_the_gate_reports_the_providers_own_finish_reason`.
    So read this file as «the machinery is wired», never as «the machinery is
    correct»; the second claim is one layer up and is made per call site."""
    for fn in _enclosing_functions_with_raw_calls()[rel]:
        assert _on_the_call_path(rel, fn, "finish_reason"), (
            f"{rel}::{fn.name} never reads `finish_reason`, so a truncated "
            f"body is indistinguishable from a complete one"
        )


def test_the_facet_lists_are_not_silently_empty() -> None:
    """A parametrized test over an empty set is SKIPPED, not passed — and
    pytest says so in a line nobody reads. A facet no `REQUIRED` entry carries
    would leave the test named for it never run at all."""
    for facet in FACETS:
        covered = [r for r, facets in REQUIRED.items() if facet in facets]
        assert covered, f"no REQUIRED entry carries {facet!r} — its test cannot run"


@pytest.mark.parametrize(
    "rel", sorted(r for r, facets in REQUIRED.items() if "usage" in facets),
)
def test_a_raw_call_records_its_token_usage(rel: str) -> None:
    """Strands emits `gen_ai.usage.*` on its own; a raw call emits nothing, and
    a generation reporting zero tokens is what Langfuse then shows forever."""
    for fn in _enclosing_functions_with_raw_calls()[rel]:
        assert _on_the_call_path(rel, fn, "usage"), (
            f"{rel}::{fn.name} never reads `response.usage`, so this call "
            f"exports to Langfuse costing nothing"
        )
