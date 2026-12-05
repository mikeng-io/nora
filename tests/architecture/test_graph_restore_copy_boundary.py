"""Raw historical images stay inside the reviewed restore transaction."""

import ast
from collections import Counter
from functools import cache
from importlib.util import resolve_name
from pathlib import Path

import pytest

from tests.architecture.graph_reader_scan import Site, _fingerprint, _scoped_nodes, _symbols

_ROOT = Path(__file__).resolve().parents[2]
_HISTORY = "nora.infra.sql.history"
_COPY = "nora.infra.sql.snapshot_at"
_SEED = f"{_COPY}.seed"
_AS_OF = f"{_HISTORY}.as_of"
_APPEND_ONLY = f"{_HISTORY}.append_only_as_of"
_BUILDER = f"{_HISTORY}._history_as_of"
_IDENTITIES = f"{_HISTORY}.message_ids_as_of"
_COPY_HISTORY = f"{_COPY}._copy_history"

TRUSTED_COPY_SITES = frozenset({
    Site(_HISTORY, "as_of", "e868e59758541bc1a232"),
    Site(_HISTORY, "_history_as_of", "61ad2f32b3719afac4cb"),
    Site(_HISTORY, "append_only_as_of", "3bec9617efc3826fa849"),
    Site(_COPY, "_copy_history", "d8f195561825779efe26"),
})
IDENTITY_SITE = Site(_HISTORY, "message_ids_as_of", "e5b8b185f174866c6f78")
HISTORY_SPLIT_SOURCE = Site(_HISTORY, "as_of", "e868e59758541bc1a232")

_REFERENCES = Counter({
    (_AS_OF, _SEED): 1,
    (_APPEND_ONLY, _SEED): 1,
    (_COPY_HISTORY, _SEED): 1,
    (_BUILDER, _AS_OF): 1,
    (_BUILDER, _IDENTITIES): 1,
    (_SEED, "nora.app.cli.cmd_snapshot"): 1,
    (_SEED, "nora.subject.sandbox_restore.sandbox_as_of"): 1,
})
_TRUSTED_REFERENCES = {target for target, _ in _REFERENCES}

# These bodies establish custody, including the empty and different target,
# source read-only transaction, insert-only sink, and pre-exposure reacquisition.
_COPY_BODIES = {
    _AS_OF: "73fa7cf884c36325b090",
    _APPEND_ONLY: "c491b7fea926622bdea4",
    _BUILDER: "8a5d69022e8bec68cd83",
    _COPY_HISTORY: "51c89ec949640bfd957b",
    _SEED: "a0b30e8811c60ded6c93",
    f"{_COPY}._refuse_a_target_that_holds_rows": "e8b7e3055090459c9345",
    "nora.app.cli.cmd_snapshot": "0e7343f16006b0027d28",
    "nora.subject.sandbox_restore.sandbox_as_of": "213e214b3352b0cd0c98",
}


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and (parent := _dotted(node.value)):
        return f"{parent}.{node.attr}"
    return ""


def _references(
    module: str, package: str, tree: ast.Module, targets: set[str] | None = None,
) -> Counter[tuple[str, str]]:
    targets = _TRUSTED_REFERENCES if targets is None else targets
    imports: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            origin = resolve_name("." * node.level + (node.module or ""), package)
            for alias in node.names:
                imported = imports.setdefault(alias.asname or alias.name, set())
                imported.add(f"{origin}.{alias.name}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                imported = imports.setdefault(alias.asname or root, set())
                imported.add(alias.name if alias.asname else root)
    references: Counter[tuple[str, str]] = Counter()
    for owner, symbol in [(tree, "<module>"), *_symbols(tree)]:
        for node in _scoped_nodes(owner):
            ref = _dotted(node)
            if (isinstance(node, ast.Call) and _dotted(node.func) == "getattr"
                    and len(node.args) > 1):
                member = node.args[1]
                if isinstance(member, ast.Constant) and isinstance(member.value, str):
                    ref = f"{_dotted(node.args[0])}.{member.value}"
                elif bound := _dotted(node.args[0]):
                    ref = f"{bound}.*"
            if not ref or not isinstance(getattr(node, "ctx", ast.Load()), ast.Load):
                continue
            root, suffix = ref.split(".", maxsplit=1) if "." in ref else (ref, "")
            candidates = {f"{module}.{ref}"} | {
                f"{origin}.{suffix}" if suffix else origin for origin in imports.get(root, ())
            }
            matched = targets & candidates
            if ref.endswith(".*"):
                matched |= {target for target in targets
                            if f"{target.rpartition('.')[0]}.*" in candidates}
            for target in matched:
                references[target, f"{module}.{symbol}"] += 1
    return references


def _check_identity_projection(node: ast.AST) -> None:
    calls = [part for part in _scoped_nodes(node) if isinstance(part, ast.Call)]
    projection, = [call for call in calls if isinstance(call.func, ast.Attribute)
                   and call.func.attr == "with_only_columns"]
    expected = ast.parse('image["id"].as_integer()', mode="eval").body
    assert len(projection.args) == 1 and not projection.keywords
    assert _fingerprint(projection.args[0]) == _fingerprint(expected)
    # Bind the narrowed statement and its platform/room conditions to the actual executor.
    assert _fingerprint(node) == "a9c5cfe2409e5f06bbdc"


@cache
def production_modules(needles: tuple[str, ...]) -> list[tuple[str, str, ast.Module]]:
    modules = []
    for package in ("nora", "evals"):
        for path in (_ROOT / package).rglob("*.py"):
            parts = path.relative_to(_ROOT).with_suffix("").parts
            if parts[:2] == ("nora", "testing"):
                continue
            source = path.read_text()
            if not any(needle in source for needle in needles):
                continue
            module = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
            modules.append((module, ".".join(parts[:-1]), ast.parse(source)))
    return modules


@cache
def require_trusted_restore_copy_boundary() -> None:
    references: Counter[tuple[str, str]] = Counter()
    bodies = {}
    names = (*_COPY_BODIES, *_TRUSTED_REFERENCES, _IDENTITIES)
    needles = (*sorted({name.rsplit(".", 1)[-1] for name in names}), "getattr")
    for module, package, tree in production_modules(needles):
        references.update(_references(module, package, tree))
        for node, symbol in _symbols(tree):
            name = f"{module}.{symbol}"
            if name in _COPY_BODIES:
                bodies[name] = _fingerprint(node)
            if name == _IDENTITIES:
                _check_identity_projection(node)
    assert references == _REFERENCES
    assert bodies == _COPY_BODIES


def test_trusted_restore_copier_has_exact_callers_and_an_isolated_sink():
    require_trusted_restore_copy_boundary()


def test_trusted_restore_copier_detects_an_aliased_new_caller():
    source = """
from nora.infra.sql.history import as_of as hold

def read_for_model():
    return hold
"""
    assert _references("nora.extra", "nora", ast.parse(source)) == {
        (_AS_OF, "nora.extra.read_for_model"): 1,
    }


def test_restore_parity_projection_rejects_content():
    path = _ROOT / "nora/infra/sql/history.py"
    source = path.read_text().replace('with_only_columns(image["id"].as_integer())',
                                      'with_only_columns(image["id"].as_integer(), image["body"])')
    node, = [node for node, name in _symbols(ast.parse(source)) if name == IDENTITY_SITE.symbol]
    with pytest.raises(AssertionError):
        _check_identity_projection(node)
