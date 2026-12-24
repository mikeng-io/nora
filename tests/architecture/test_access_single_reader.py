"""Only the file backend and the loaders read who `policy.toml` lists; every other module asks
`nora.access.IdentityAccess`, since under managed identity the listings may name nobody.

The scan follows a `Conversation` inside one function, from where one comes from (a policy's rooms,
a call or a parameter annotated with the type) to `persons`. One handed on as `Any` is missed."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

#: The listings' own readers: the loaders, the file backend and the one place that asks either.
OWNERS = (
    "nora/_policy_listings.py", "nora/_file_access.py", "nora/policy.py", "nora/config_reload.py",
    "nora/domain/resource_registry.py", "nora/access.py", "nora/people/adapters/",
)

#: Every other module that reads a listing, and why that is right.
EXCEPTIONS = {
    "nora/agent/lineage.py": "takes the listing only when the file is the selected backend",
    "nora/analytics/composition.py": "the file branch; managed reads ManagedAnalyticsInputs",
    "nora/app/composition_readers.py": "the file branch of whose posts a unit pays for",
    "nora/app/documents_service.py": "rooms_named, wired only for the file backend",
    "nora/app/memory_routing.py": "the old portal's lookups, wired only for the file backend",
    "nora/app/report.py": "`nora groups` prints the file, and under managed says who holds it",
    "nora/domain/identity.py": "listed_units, called by the file branch of the access layer",
    "nora/infra/social/subjects.py": "PersonsSubjectIndex, built only for the file backend",
    "nora/infra/sql/item_registration.py": "takes the listing only when no managed access is set",
    "nora/people/app/managed_admission.py": "converts the file into managed statements, once",
    "nora/platform/bridge/projection.py": "the bridges' projection: mikeng-io/nora-work#46",
    "nora/subject/": "evaluation replays, which refuse managed identity",
}

_ANSWERS = frozenset({
    "is_allowed", "may_direct", "check_room", "dm_persons", "_admin_persons"})
_ROOM_TYPE = re.compile(r"\b(_?Conversation|ListsPersons)\b")
#: Calls that hand on the rooms they were given.
_HANDS_ON = frozenset({
    "dict", "enumerate", "filter", "frozenset", "get", "items", "iter", "list", "next", "pop",
    "replace", "reversed", "set", "sorted", "tuple", "values", "zip"})
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def _mentions_room(annotation: ast.expr | None) -> bool:
    return annotation is not None and bool(_ROOM_TYPE.search(ast.unparse(annotation)))


def _room_sources(tree: ast.Module) -> frozenset[str]:
    """Every function here whose declared answer holds a `Conversation`."""
    return frozenset(
        node.name for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and _mentions_room(node.returns)
    )


class _Listings(ast.NodeVisitor):
    """The lines of one module that read a listing."""

    def __init__(self, sources: frozenset[str]) -> None:
        self._sources = sources
        self._rooms: list[set[str]] = [set()]
        self.lines: set[int] = set()

    def _is_room(self, node: ast.AST | None) -> bool:
        """Whether an expression is a policy's room, or a collection of them."""
        match node:
            case ast.Name(id=name):
                return any(name in names for names in self._rooms)
            case ast.Attribute(attr="conversations"):
                return True
            case ast.Call(func=ast.Attribute(attr=name) | ast.Name(id=name)):
                if name in self._sources:
                    return True
                given = [node.func.value] if isinstance(node.func, ast.Attribute) else []
                return name in _HANDS_ON and any(map(self._is_room, (*given, *node.args)))
            case (ast.Await(value=inner) | ast.Subscript(value=inner) | ast.Starred(value=inner)
                  | ast.NamedExpr(value=inner)):
                return self._is_room(inner)
            case ast.ListComp(elt=inner) | ast.SetComp(elt=inner) | ast.GeneratorExp(elt=inner):
                return self._is_room(inner)
            case ast.DictComp(value=inner):
                return self._is_room(inner)
            case ast.BoolOp(values=several) | ast.Tuple(elts=several) | ast.List(elts=several):
                return any(map(self._is_room, several))
            case ast.IfExp(body=one, orelse=other):
                return self._is_room(one) or self._is_room(other)
        return False

    def _bind(self, target: ast.AST) -> None:
        self._rooms[-1].update(n.id for n in ast.walk(target) if isinstance(n, ast.Name))

    def _bind_all(self, scope: ast.AST) -> None:
        """Names bound to rooms in a function, until a pass finds no new one."""
        known = -1
        while known != len(self._rooms[-1]):
            known = len(self._rooms[-1])
            for node in ast.walk(scope):
                match node:
                    case (ast.For(target=target, iter=held) | ast.AsyncFor(target=target, iter=held)
                          | ast.comprehension(target=target, iter=held)
                          | ast.NamedExpr(target=target, value=held)) if self._is_room(held):
                        self._bind(target)
                    case ast.Assign(targets=[ast.Name() | ast.Tuple() as target], value=held) if (
                            self._is_room(held)):
                        self._bind(target)
                    case ast.AnnAssign(target=target, annotation=kind) if _mentions_room(kind):
                        self._bind(target)

    def generic_visit(self, node: ast.AST) -> None:
        if not isinstance(node, _SCOPES):
            super().generic_visit(node)
            return
        arguments = (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)
        self._rooms.append({a.arg for a in arguments if _mentions_room(a.annotation)})
        self._bind_all(node)
        super().generic_visit(node)
        self._rooms.pop()

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if isinstance(node.ctx, ast.Load) and (
            node.attr in _ANSWERS or (node.attr == "persons" and self._is_room(node.value))
        ):
            self.lines.add(node.lineno)
        self.generic_visit(node)


def _listing_lines(tree: ast.Module, sources: frozenset[str] = frozenset()) -> set[int]:
    visitor = _Listings(sources | _room_sources(tree))
    visitor._bind_all(ast.Module([n for n in tree.body if not isinstance(n, _SCOPES)], []))
    visitor.visit(tree)
    return visitor.lines


def _modules() -> Iterator[tuple[str, str]]:
    for package in ("nora", "scripts", "deploy"):
        for path in sorted((ROOT / package).rglob("*.py")):
            if ".venv" not in path.parts and "node_modules" not in path.parts:
                yield path.relative_to(ROOT).as_posix(), path.read_text(encoding="utf-8")


def _readers() -> dict[str, set[int]]:
    """Each module outside the owners that reads a listing, with the lines that do."""
    # Only a module that names one of these can say or read anything the scan looks for.
    trees = {path: ast.parse(text) for path, text in _modules()
             if any(word in text for word in (*_ANSWERS, "Conversation", ".persons"))}
    shared = frozenset(name for tree in trees.values() for name in _room_sources(tree)
                       if not name.startswith("_"))
    found = {path: _listing_lines(tree, shared) for path, tree in trees.items()
             if not path.startswith((*OWNERS, "nora/testing/"))}
    return {path: lines for path, lines in found.items() if lines}


def test_no_consumer_reads_who_the_policy_file_lists():
    strays = {path: sorted(lines) for path, lines in _readers().items()
              if not path.startswith(tuple(EXCEPTIONS))}
    assert not strays, (
        f"these read policy.toml's listings, which managed identity does not keep: {strays}. "
        "Ask nora.access.IdentityAccess (permitted, check, audiences, member_units) instead")


def test_every_exception_still_reads_a_listing():
    readers = tuple(_readers())
    idle = [path for path in EXCEPTIONS if not any(r.startswith(path) for r in readers)]
    assert not idle, f"no longer read a listing, so take them off the list: {idle}"


def test_the_scan_follows_a_room_to_its_listing_and_no_other_persons():
    source = '''
def looped(policy, person):
    return [c for c in policy.conversations if c.persons is not None and person in c.persons]
def called(policy):
    room = policy.conversation("signal", "g1")
    return room.persons
def held(rooms: dict[str, Conversation], key):
    return rooms[key].persons
def asked(policy):
    return policy.may_direct("ada", suspended=False)
def other(deps, outing):
    return deps.persons, outing.persons
def rebound(policy, facts):
    room = policy.conversation("signal", "g1")
    return facts.persons, room.unit
'''
    assert _listing_lines(ast.parse(source), frozenset({"conversation"})) == {3, 6, 8, 10}
