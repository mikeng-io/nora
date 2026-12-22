"""No function under `nora/agent/` calls a network parser or host predicate outside the link-
owner registry, except an owner's own read of its own network and the Instagram share
helper.
AST over the call sites, with an allowlist that only shrinks."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
#: Where the governed call sites live: `nora/agent/` (the registry and its
#: helpers) and, after ADR 0037 split `tools.py` by area, `nora/social/` —
#: the home of `social_fetch`.
SCAN_DIRS = (ROOT / "nora" / "agent", ROOT / "nora" / "social")

#: The registry module is exempt everywhere: it IS the registry.
_EXEMPT_MODULES = frozenset({"link_owners.py"})

#: The three domain modules whose `parse_link`/host predicate are governed.
_GOVERNED_DOMAIN_MODULES = ("x_links", "linkedin_links", "instagram_links")


def _is_governed_original_name(name: str) -> bool:
    """`parse_link`, or a host predicate (`is_x_host`, `is_linkedin_host`,
    and any future `is_..._host`) -- never `is_handle`."""
    return name == "parse_link" or (name.startswith("is_") and "host" in name)


#: enclosing function name -> the ONE reason it may call a governed name.
#: An allowlist that only SHRINKS: a fourth owner
#: adds one row for its own read; nothing here should ever grow for a
#: cross-network branch, since that is exactly what the registry replaced.
_ALLOWED: dict[str, str] = {
    "_shared_page_link": "the Instagram share render's own stale-cover link",
}


def _local_name(alias: ast.alias) -> str:
    return alias.asname or alias.name


def _governed_aliases(tree: ast.Module) -> dict[str, str]:
    """local alias -> original name, for every governed import in this
    module (`from ..domain.x_links import parse_link as _parse_x_link` ->
    `{"_parse_x_link": "parse_link"}`)."""
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or node.module is None:
            continue
        if not any(node.module.endswith(m) for m in _GOVERNED_DOMAIN_MODULES):
            continue
        for alias in node.names:
            if _is_governed_original_name(alias.name):
                aliases[_local_name(alias)] = alias.name
    return aliases


def _enclosing_function_name(tree: ast.Module, call: ast.Call) -> str | None:
    """Enclosing function name."""
    best: ast.FunctionDef | ast.AsyncFunctionDef | None = None
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        end = node.end_lineno or node.lineno
        if node.lineno <= call.lineno <= end and (best is None or node.lineno > best.lineno):
            best = node
    return best.name if best is not None else None


def _allowlisted(fn_name: str | None) -> bool:
    """`fn_name` in `_ALLOWED`, a `_<tool>__<step>` helper (ADR 0037) counting as its tool."""
    if fn_name is None:
        return False
    if fn_name in _ALLOWED:
        return True
    import re
    base = re.sub(r"^_+|__.*$", "", fn_name)
    return base in _ALLOWED


def _offenders_in(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    aliases = _governed_aliases(tree)
    if not aliases:
        return []
    out: list[str] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
            continue
        if node.func.id not in aliases:
            continue
        fn_name = _enclosing_function_name(tree, node)
        if _allowlisted(fn_name):
            continue
        out.append(
            f"{path.relative_to(ROOT)}:{node.lineno}: "
            f"{fn_name or '<module scope>'} calls {node.func.id} "
            f"({aliases[node.func.id]})"
        )
    return out


def test_no_function_calls_a_network_parser_or_host_predicate_outside_the_registry() -> None:
    offenders: list[str] = []
    for scan_dir in SCAN_DIRS:
        for path in sorted(scan_dir.rglob("*.py")):
            if path.name in _EXEMPT_MODULES:
                continue
            offenders.extend(_offenders_in(path))
    assert not offenders, (
        "a function outside the link-owner registry calls a network parser "
        "or host predicate directly (docs/design/social/README.md, "
        "\"Link owners\"): "
        f"{offenders}. Route it through nora.agent.link_owners.owner_of "
        "instead, or add the function to _ALLOWED with the reason."
    )


def test_the_allowlist_is_actually_exercised() -> None:
    """Positive control (CLAUDE.md: pair every zero-assertion with one): a
    stale `_ALLOWED` row (a function renamed or deleted) is a row that
    guards nothing forever, exactly the shape the sweep above cannot itself
    detect -- an empty offenders list is also what a vacuous allowlist
    produces."""
    called_in: set[str] = set()
    for scan_dir in SCAN_DIRS:
        for path in sorted(scan_dir.rglob("*.py")):
            if path.name in _EXEMPT_MODULES:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            aliases = _governed_aliases(tree)
            if not aliases:
                continue
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
                    continue
                if node.func.id not in aliases:
                    continue
                fn_name = _enclosing_function_name(tree, node)
                if fn_name is not None:
                    called_in.add(fn_name)
                    import re
                    called_in.add(re.sub(r"^_+|__.*$", "", fn_name))
    stale = set(_ALLOWED) - called_in
    assert not stale, f"_ALLOWED name(s) that call nothing governed: {sorted(stale)}"
