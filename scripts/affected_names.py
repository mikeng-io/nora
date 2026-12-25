"""Which functions a changed name reaches: what a diff changed, and what uses it by name."""

from __future__ import annotations

import ast
import builtins
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field

_Function = ast.FunctionDef | ast.AsyncFunctionDef
_Definition = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
# Python calls these while an object or a class is made, so no call names them.
_ON_CALL = {"__init__", "__new__", "__post_init__", "__call__"}
_CLASS_HOOKS = {"__init_subclass__", "__set_name__"}
_PLAIN_BASES = {"Protocol", "object"}
_PLAIN_DECORATORS = {"dataclass", "runtime_checkable"}


def _shape(node: object) -> str:
    """The tree without its positions or function bodies, which are compared on their own."""
    if isinstance(node, ast.AST):
        parts = (
            "..." if name == "body" and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            else _shape(value) for name, value in ast.iter_fields(node)
        )
        return f"{type(node).__name__}({','.join(parts)})"
    if isinstance(node, list):
        return f"[{','.join(map(_shape, node))}]"
    return repr(node)


def _dotted(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and (owner := _dotted(node.value)):
        return f"{owner}.{node.attr}"
    return None


def _last(node: ast.AST) -> str:
    node = node.func if isinstance(node, ast.Call) else node
    node = node.value if isinstance(node, ast.Subscript) else node
    return (_dotted(node) or "?").rpartition(".")[2]


def _inside(nodes: Iterable[ast.AST]) -> Iterator[ast.AST]:
    """Every node a piece of code runs itself: a nested function's body is its own piece."""
    pending = list(nodes)
    while pending:
        node = pending.pop()
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            pending.extend(_signature(node))
        else:
            pending.extend(ast.iter_child_nodes(node))


def _signature(node: _Function) -> list[ast.AST]:
    return [*node.decorator_list, node.args, *([node.returns] if node.returns else [])]


def _uses(nodes: Iterable[ast.AST]) -> set[str]:
    """The names some code reads, dotted ones too, and the ones it imports for itself."""
    found: set[str] = set()
    for node in _inside(nodes):
        if (name := _dotted(node)) is not None:
            found.add(name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            found.update(alias.asname or alias.name for alias in node.names)
        elif (isinstance(node, ast.Constant) and isinstance(node.value, str)
              and node.value.isidentifier()):  # A quoted annotation, or a name for `getattr`.
            found.add(node.value)
    return found


def _calls(nodes: Iterable[ast.AST]) -> set[str]:
    """What runs while this code loads: the calls outside a lambda, and the decorators."""
    found: set[str] = set()
    pending = list(nodes)
    while pending:
        node = pending.pop()
        if isinstance(node, ast.Call) and (name := _dotted(node.func)):
            found.add(name)
        if isinstance(node, _Definition):
            found.update(name for d in node.decorator_list if (name := _dotted(d)))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            pending.extend(_signature(node))
        elif not isinstance(node, ast.Lambda):
            pending.extend(ast.iter_child_nodes(node))
    return found


def _bound(node: ast.AST) -> set[str]:
    """The names a top-level statement gives a value to."""
    names: set[str] = set()
    pending = [node]
    while pending:
        current = pending.pop()
        if isinstance(current, _Definition):
            names.add(current.name)
        elif isinstance(current, (ast.Import, ast.ImportFrom)):
            names.update(a.asname or a.name.split(".")[0] for a in current.names)
        elif isinstance(current, ast.Name):
            if isinstance(current.ctx, ast.Store):
                names.add(current.id)
        elif not isinstance(current, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp,
                                      ast.GeneratorExp)):
            pending.extend(ast.iter_child_nodes(current))
    return names


@dataclass
class Module:
    """One module's functions by qualified name, and its top-level statements by name."""

    functions: dict[str, list[_Function]] = field(default_factory=lambda: defaultdict(list))
    statements: dict[str, list[ast.stmt]] = field(default_factory=lambda: defaultdict(list))
    imports: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    loose: list[ast.stmt] = field(default_factory=list)

    @classmethod
    def read(cls, source: str) -> Module:
        module = cls()
        tree = ast.parse(source)
        module._functions(tree, ())
        pending = list(reversed(tree.body))
        if tree.body and ast.get_docstring(tree) is not None:
            module.statements["__doc__"].append(pending.pop())
        while pending:
            node = pending.pop()
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    origin = (getattr(node, "module", None), getattr(node, "level", 0))
                    module.imports[alias.asname or alias.name.split(".")[0]].append(
                        repr((origin, alias.name, alias.asname)))
            elif isinstance(node, ast.If) and _last(node.test) == "TYPE_CHECKING":
                pending.extend(reversed((*node.body, *node.orelse)))
            elif isinstance(node, ast.If) and "__name__" in _uses([node.test]):
                module.statements["__main__"].append(node)
            elif names := _bound(node):
                for name in names:
                    module.statements[name].append(node)
            else:
                module.loose.append(node)
        return module

    def _functions(self, node: ast.AST, owners: tuple[str, ...]) -> None:
        for child in ast.iter_child_nodes(node):
            inside = owners
            if isinstance(child, _Definition):
                inside = (*owners, child.name)
                if not isinstance(child, ast.ClassDef):
                    self.functions[".".join(inside)].append(child)
            self._functions(child, inside)

    def body(self, name: str) -> list[str]:
        return [_shape(node.body) for node in self.functions.get(name, ())]


@dataclass
class Changes:
    """What differs between two versions of one module."""

    functions: set[str] = field(default_factory=set)
    names: set[str] = field(default_factory=set)
    # New names, and classes that only got new methods: only what lists them sees those.
    grown: set[str] = field(default_factory=set)
    # Top-level code that gives no name a value differs, so anything may.
    whole: bool = False


def _plain(node: ast.AST) -> bool:
    """A class whose annotations nothing reads: no base or decorator that builds a schema."""
    return isinstance(node, ast.ClassDef) and all(
        _last(base) in _PLAIN_BASES for base in node.bases
    ) and all(_last(item) in _PLAIN_DECORATORS for item in node.decorator_list)


def _only_grew(old: ast.ClassDef, new: ast.ClassDef) -> bool:
    """Whether a plain class only got new methods, which nothing can call yet."""
    if any(_last(base) not in _PLAIN_BASES for base in new.bases) or new.keywords:
        return False
    before = list(map(_shape, old.body))
    added = []
    for item in new.body:
        if before and _shape(item) == before[0]:
            before.pop(0)
        else:
            added.append(item)
    known = {item.name for item in old.body if isinstance(item, _Definition)}
    return (not before and _shape(old.decorator_list) == _shape(new.decorator_list)
            and _shape(old.bases) == _shape(new.bases) and not old.keywords
            and all(isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and not item.name.startswith("__") and item.name not in known
                    for item in added))


def _handed(nodes: list[ast.AST]) -> set[str]:
    """The names a new statement passes to a call, which may write to them: `Table(metadata)`."""
    names: set[str] = set()
    for node in _inside(nodes):
        if isinstance(node, ast.Attribute) and node in nodes:  # `@app.on`
            names.update(filter(None, [_dotted(node.value)]))
        if isinstance(node, ast.Call):
            for value in (*node.args, *(word.value for word in node.keywords)):
                names.update(filter(None, [_dotted(value)]))
            if isinstance(node.func, ast.Attribute):
                names.update(filter(None, [_dotted(node.func.value)]))
    return names


def compare(old: Module, new: Module) -> Changes:
    changes = Changes(whole=list(map(_shape, old.loose)) != list(map(_shape, new.loose)))
    changes.functions = {name for name in old.functions if old.body(name) != new.body(name)}
    for name in old.imports.keys() | new.imports.keys():
        if ((name in old.imports or hasattr(builtins, name))
                and old.imports.get(name) != new.imports.get(name)):
            changes.names.add(name)
    literal = {name for name, nodes in new.statements.items() if all(
        isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None
        and not any(isinstance(part, (ast.Call, ast.List, ast.Dict, ast.Set))
                    for part in ast.walk(node.value)) for node in nodes)}
    for name in (old.statements.keys() | new.statements.keys()) - {"__all__"}:
        was, now = old.statements.get(name, []), new.statements.get(name, [])
        if list(map(_shape, was)) == list(map(_shape, now)):
            continue
        ran = [part for node in now for part in (
            node.decorator_list if isinstance(node, _Definition) else [node])]
        changes.names.update(_handed(ran) - literal - set(new.functions))
        if not was and name not in old.imports and not (
            hasattr(builtins, name) or name.startswith("__")
        ):
            changes.grown.add(name)
            continue
        if len(was) == len(now) == 1 and isinstance(was[0], ast.ClassDef) and isinstance(
            now[0], ast.ClassDef,
        ):
            if _only_grew(was[0], now[0]):
                changes.grown.add(name)
                # `isinstance` against a protocol looks for every one of its methods.
                if any(_last(base) == "Protocol" for base in now[0].bases):
                    changes.names.add(name)
                continue
            changes.functions.update(
                method for method in old.functions if method.startswith(f"{name}."))
        changes.names.add(name)
        if name in new.functions:  # Its decorators or defaults: a call answers differently.
            changes.functions.add(name)
    for name in changes.functions & new.functions.keys():
        texts = [[ast.get_docstring(node) for node in version.functions[name]]
                 for version in (old, new)]
        if texts[0] != texts[1]:  # A tool's docstring is prompt text, read without a call.
            changes.names.add(name.partition(".")[0])
    return changes


def _imported(tree: Iterable[ast.AST], path: str) -> dict[str, set[str]]:
    """Each local name an import gives, with what it may stand for."""
    found: dict[str, set[str]] = defaultdict(set)
    parts = path.removesuffix(".py").split("/")
    for node in tree:
        if isinstance(node, ast.Import):
            for alias in node.names:
                found[alias.asname or alias.name].add(alias.name)
                if not alias.asname:  # `import a.b` gives `a` too.
                    for depth in range(1, alias.name.count(".") + 1):
                        package = ".".join(alias.name.split(".")[:depth])
                        found[package].add(package)
        elif isinstance(node, ast.ImportFrom):
            package = parts[:-node.level] if node.level else []
            prefix = ".".join((*package, *([node.module] if node.module else [])))
            for alias in node.names:
                found[alias.asname or alias.name].add(f"{prefix}.{alias.name}")
    return found


class _File:
    """A module as the walk below needs it: who uses each name, and who runs it at import."""

    def __init__(self, path: str, source: str) -> None:
        self.path = path
        self.module = Module.read(source)
        self.imported = _imported(ast.walk(ast.parse(source)), path)
        self.runs = {name: _uses(part for node in nodes for part in node.body)
                     for name, nodes in self.module.functions.items()}
        self.signs = {name: _uses(part for node in nodes for part in _signature(node))
                      for name, nodes in self.module.functions.items()}
        self.defaults = {name: _uses(part for node in nodes for part in (
            *node.decorator_list, *node.args.defaults, *filter(None, node.args.kw_defaults)))
                         for name, nodes in self.module.functions.items()}
        self.loose = _uses(self.module.loose)
        self.loose_calls = _calls(self.module.loose)
        self.reads: dict[str, set[str]] = defaultdict(set)
        self.calls: dict[str, set[str]] = defaultdict(set)
        self.lazy = "__getattr__" in self.module.functions
        for name, nodes in self.module.statements.items():
            self.calls[name] = _calls(nodes)
            for node in nodes:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    self.reads[name] |= _uses([
                        *node.decorator_list, *node.args.defaults,
                        *(value for value in node.args.kw_defaults if value)])
                elif isinstance(node, ast.ClassDef):
                    notes = [item.annotation for item in node.body
                             if isinstance(item, ast.AnnAssign)]
                    rest = [part for item in node.body for part in (
                        [item.value] if isinstance(item, ast.AnnAssign) and item.value
                        else [] if isinstance(item, ast.AnnAssign)
                        else [*item.decorator_list, *item.args.defaults]
                        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) else [item])]
                    self.reads[name] |= _uses([*node.bases, *node.decorator_list, *node.keywords,
                                               *rest])
                    if not _plain(node):
                        self.reads[name] |= _uses(notes)
                else:
                    self.reads[name] |= _uses([node])


@dataclass
class Reached:
    """Every function whose result a diff may change, and the tests that import a changed name."""

    functions: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    tests: set[str] = field(default_factory=set)
    # A module whose top-level code reads a changed name without giving one a value.
    whole: set[str] = field(default_factory=set)


def _module(path: str) -> str:
    return path.removesuffix(".py").replace("/", ".").removesuffix(".__init__")


def _aliases(imported: dict[str, set[str]], module: str, name: str) -> Iterator[str]:
    """What `module.name` is called in a file with these imports."""
    for alias, origins in imported.items():
        if f"{module}.{name}" in origins:
            yield alias
        elif f"{module}.*" in origins:
            yield name
        elif module in origins:
            yield f"{alias}.{name}"


def _listed(
    path: str, name: str, file: Callable[[str], _File | None],
    importers: Callable[[str], Iterable[str]], is_test: Callable[[str], bool],
) -> tuple[set[str], set[tuple[str, str]]]:
    """The tests that import a grown name or its module, and the test helpers that do."""
    tests: set[str] = set()
    helpers: set[tuple[str, str]] = set()
    seen: set[tuple[str, str]] = set()
    pending = [(path, name)]
    while pending:
        here = pending.pop()
        if here in seen:
            continue
        seen.add(here)
        for other in importers(here[0]):
            if (importer := file(other)) is None:
                continue
            for alias in _aliases(importer.imported, _module(here[0]), here[1]):
                if is_test(other):
                    tests.add(other)
                elif other.startswith("tests/"):
                    helpers.add((other, alias))
                elif "." not in alias:  # Another module passes the name on.
                    pending.append((other, alias))
    return tests, helpers


def reach(
    path: str, old: str, new: str, *, read: Callable[[str], str | None],
    importers: Callable[[str], Iterable[str]], is_test: Callable[[str], bool],
) -> Reached:
    """Follow what changed in one module through every use by name, across the repository.

    `importers` gives the files that import a file; `read` a file's current text.
    """
    changes = compare(Module.read(old), Module.read(new))
    found = Reached()
    if changes.whole:
        found.whole.add(path)
    files: dict[str, _File] = {path: _File(path, new)}
    names = [(path, name) for name in changes.names]
    called: list[tuple[str, str]] = []
    seen_names: set[tuple[str, str]] = set()
    seen_calls: set[tuple[str, str]] = set()

    def file(name: str) -> _File | None:
        if name not in files:
            source = read(name)
            if source is None:
                return None
            files[name] = _File(name, source)
        return files[name]

    def function(where: str, name: str) -> None:
        """This function may answer differently; so may what calls it while loading."""
        if name in found.functions[where]:
            return
        found.functions[where].add(name)
        owner, _, last = name.rpartition(".")
        if last in _CLASS_HOOKS and owner:
            names.append((where, owner.partition(".")[0]))
        called.append((where, owner if last in _ON_CALL and owner else last))
        if where.startswith("tests/"):  # A fixture runs once, so its test is not its only user.
            names.append((where, name.partition(".")[0]))

    for name in changes.functions:
        function(path, name)

    def outward(where: str, name: str, queue: list[tuple[str, str]]) -> None:
        if "." in name:
            return
        module = _module(where)
        parts = where.split("/")
        for depth in range(1, len(parts)):
            package = "/".join((*parts[:depth], "__init__.py"))
            if package != where and (parent := file(package)) is not None and parent.lazy and any(
                name in uses for uses in (*parent.runs.values(), *parent.reads.values())
            ):
                queue.append((package, name))
        for other in importers(where):
            if (importer := file(other)) is None:
                continue
            for alias in _aliases(files[other].imported, module, name):
                if is_test(other):
                    found.tests.add(other)
                else:
                    queue.append((importer.path, alias))

    for name in changes.grown:
        tests, helpers = _listed(path, name, file, importers, is_test)
        found.tests |= tests
        names.extend(helpers)

    while names or called:
        if names:
            where, name = names.pop()
            if (where, name) in seen_names:
                continue
            seen_names.add((where, name))
            here = files[where]
            typed = not all(map(_plain, here.module.statements.get(name, [ast.Pass()])))
            for other, uses in here.runs.items():
                if name in uses:
                    function(where, other)
                if name in here.defaults[other]:
                    function(where, other)
                if typed and name in here.signs[other]:  # A tool's schema is its annotations.
                    names.append((where, other.partition(".")[0]))
            for other in here.module.statements:
                if other != name and name in here.reads[other]:
                    names.append((where, other))
            if name in here.loose:
                found.whole.add(where)
            outward(where, name, names)
        else:
            where, name = called.pop()
            if (where, name) in seen_calls:
                continue
            seen_calls.add((where, name))
            here = files[where]
            last = name.rpartition(".")[2]
            for other, calls in here.calls.items():
                if other != "__main__" and any(
                    call == name or call.rpartition(".")[2] == last for call in calls
                ):
                    names.append((where, other))
            if any(call.rpartition(".")[2] == last for call in here.loose_calls):
                found.whole.add(where)
            for other, uses in here.runs.items():
                if name in uses and (where, other) not in seen_calls:
                    owner, _, tail = other.rpartition(".")
                    called.append((where, owner if tail in _ON_CALL and owner else tail))
            if name in here.module.statements:
                for other in importers(where):
                    module = _module(where)
                    if not is_test(other) and file(other) is not None:
                        called.extend((other, alias) for alias in _aliases(
                            files[other].imported, module, name))
    return found
