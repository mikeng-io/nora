"""Post-import isolation for the root fixtures without importing Nora eagerly."""

from __future__ import annotations

import importlib
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from importlib.abc import Loader, MetaPathFinder
from importlib.machinery import ModuleSpec
from types import ModuleType

HOOKS = {
    "nora.subject.sandbox_lock": (),
    "nora.subject.obtain": ("evals.subject_config",),
}

_by_leaf = {name.rpartition(".")[2]: name for name in HOOKS}
SANDBOX_LOCK = _by_leaf["sandbox_lock"]
OBTAIN = _by_leaf["obtain"]

_ModuleCallback = Callable[[ModuleType], None]


class _AfterImportLoader(Loader):
    def __init__(self, loader: Loader, callback: _ModuleCallback) -> None:
        self._loader = loader
        self._callback = callback

    def create_module(self, spec: ModuleSpec) -> ModuleType | None:
        return self._loader.create_module(spec)

    def exec_module(self, module: ModuleType) -> None:
        self._loader.exec_module(module)
        self._callback(module)


class _AfterImportFinder(MetaPathFinder):
    def __init__(self, names: tuple[str, ...], callback: _ModuleCallback) -> None:
        self._names = names
        self._callback = callback

    def find_spec(self, fullname, path=None, target=None) -> ModuleSpec | None:
        if fullname not in self._names:
            return None
        # Compose with other import hooks, including another isolation scope.
        rest = sys.meta_path[sys.meta_path.index(self) + 1:]
        for finder in rest:
            if (spec := finder.find_spec(fullname, path, target)) is not None:
                if spec.loader is not None:
                    spec.loader = _AfterImportLoader(spec.loader, self._callback)
                return spec
        return None


@contextmanager
def after_import(names: tuple[str, ...], callback: _ModuleCallback) -> Iterator[None]:
    """Apply the callback to collection-time and later imports alike."""
    finder = _AfterImportFinder(names, callback)
    sys.meta_path.insert(0, finder)
    try:
        for name in names:
            if (module := sys.modules.get(name)) is not None:
                callback(module)
        yield
    finally:
        sys.meta_path.remove(finder)


@contextmanager
def when_template_needed(prepare: Callable[[], object]) -> Iterator[None]:
    parent = OBTAIN.rpartition(".")[0]
    dependency, = HOOKS[OBTAIN]
    names = (OBTAIN, parent, dependency)
    loaded: set[str] = set()
    prepared = False

    def ready(module: ModuleType) -> None:
        nonlocal prepared
        loaded.add(module.__name__)
        # The config builder imports symbols re-exported by the parent, which
        # imports obtain before binding those symbols. A caller importing the
        # builder first also needs to finish loading it before we use it.
        if prepared or not {OBTAIN, parent} <= loaded:
            return
        if dependency in sys.modules and dependency not in loaded:
            return
        prepared = True
        prepare()

    with after_import(names, ready):
        yield


def load_template_inputs() -> ModuleType:
    dependency, = HOOKS[OBTAIN]
    return importlib.import_module(dependency)
