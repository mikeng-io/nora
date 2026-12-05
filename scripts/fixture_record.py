"""Record pytest's per-file fixture closure and fixture execution dependencies."""

from __future__ import annotations

import hashlib
import inspect
import json
import sys
import tempfile
from collections import defaultdict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from functools import cache
from pathlib import Path, PurePosixPath
from types import CodeType
from typing import Any

import pytest

RECORD_NAME = ".fixture-usage.json"
FixtureId = tuple[str, str, str]


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def record_key(repo: Path) -> str:
    """Use the runner's dependency inputs for a generated suite with neither manifest."""
    from scripts.testmon_record import ROOT, dep_hash

    if (repo / "uv.lock").exists() or (repo / "pyproject.toml").exists():
        return dep_hash(repo)
    return dep_hash(ROOT)


def conftest_hashes(repo: Path) -> dict[str, str]:
    def unreadable(error: OSError) -> None:
        raise error

    files = {}
    for directory, subdirs, names in repo.walk(on_error=unreadable):
        subdirs[:] = [
            name for name in subdirs if name not in {".git", ".venv", "site-packages"}
        ]
        if "conftest.py" in names:
            path = directory / "conftest.py"
            files[path.relative_to(repo).as_posix()] = file_hash(path)
    return files


def _path(value: object) -> str:
    if (
        not isinstance(value, str) or not value.endswith(".py")
        or "\\" in value or "\0" in value
        or value.startswith("/") or any(part in ("", ".", "..") for part in value.split("/"))
        or {".git", ".venv", "site-packages"}.intersection(value.split("/"))
    ):
        raise ValueError("Invalid repository Python path in fixture record")
    return value


def _hash(value: object) -> str:
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)):
        raise ValueError("Invalid SHA-256 in fixture record")
    return value


def _fixture_id(value: object) -> FixtureId:
    if (not isinstance(value, list) or len(value) != 3
            or any(not isinstance(part, str) or not part for part in value)):
        raise ValueError("Invalid fixture identity")
    return _path(value[0]), value[1], value[2]


def _hashes(data: dict) -> dict[str, str]:
    return {_path(path): _hash(digest) for path, digest in data.items()}


class FixtureUsage:
    """The JSON record shared by workers, phases, shards and the selector."""

    def __init__(self) -> None:
        self.tests: dict[str, tuple[str, set[FixtureId]]] = {}
        self.fixtures: dict[FixtureId, tuple[str, dict[str, str]]] = {}
        self.conftests: dict[str, str] = {}

    def encode(self, key: str) -> dict:
        return {
            "dep_hash": key,
            "tests": {
                path: [digest, [list(fixture) for fixture in sorted(fixtures)]]
                for path, (digest, fixtures) in sorted(self.tests.items())
            },
            "fixtures": [
                [list(fixture), digest, dict(sorted(executed.items()))]
                for fixture, (digest, executed) in sorted(self.fixtures.items())
            ],
            "conftests": dict(sorted(self.conftests.items())),
        }

    @classmethod
    def decode(cls, data: dict, key: str) -> FixtureUsage:
        if data["dep_hash"] != key:
            raise ValueError("Fixture record has a different dependency hash")
        if not isinstance(data["tests"], dict) or not isinstance(data["fixtures"], list):
            raise ValueError("Malformed fixture record inventories")
        usage = cls()
        for path, (digest, fixtures) in data["tests"].items():
            if not isinstance(fixtures, list):
                raise ValueError("Malformed test fixture closure")
            usage.tests[_path(path)] = _hash(digest), set(map(_fixture_id, fixtures))
        for fixture, digest, executed in data["fixtures"]:
            identity = _fixture_id(fixture)
            if identity in usage.fixtures:
                raise ValueError("Duplicate fixture identity")
            usage.fixtures[identity] = _hash(digest), _hashes(executed)
        if any(not used <= usage.fixtures.keys() for _, used in usage.tests.values()):
            raise ValueError("Test refers to a missing fixture identity")
        usage.conftests = _hashes(data["conftests"])
        if any(PurePosixPath(path).name != "conftest.py" for path in usage.conftests):
            raise ValueError("Invalid conftest inventory")
        return usage

    @classmethod
    def read(cls, path: Path, key: str) -> FixtureUsage:
        try:
            return cls.decode(json.loads(path.read_bytes()), key)
        except (AttributeError, KeyError, TypeError) as exc:
            raise ValueError("Malformed fixture record") from exc

    def write(self, path: Path, key: str) -> None:
        with tempfile.TemporaryDirectory(dir=path.parent) as temp:
            staged = Path(temp) / path.name
            staged.write_text(json.dumps(self.encode(key), separators=(",", ":")), encoding="utf-8")
            staged.replace(path)

    def merge(self, other: FixtureUsage, *, workers: bool = False) -> None:
        if self.conftests != other.conftests:
            raise ValueError("Fixture records have different conftest inventories")
        for path, (digest, used) in other.tests.items():
            if path in self.tests:
                previous_digest, previous_tests = self.tests[path]
                if not workers or previous_digest != digest:
                    raise ValueError(f"Overlapping test files in fixture records: {path}")
                previous_tests.update(used)
            else:
                self.tests[path] = digest, used.copy()
        for identity, (digest, executed) in other.fixtures.items():
            previous_digest, previous_files = self.fixtures.setdefault(identity, (digest, {}))
            if previous_digest != digest or any(
                path in previous_files and previous_files[path] != sha
                for path, sha in executed.items()
            ):
                raise ValueError(f"Inconsistent fixture dependencies: {identity}")
            previous_files.update(executed)


def merge_records(paths: Iterable[Path], target: Path, key: str) -> None:
    sources = iter(paths)
    usage = FixtureUsage.read(next(sources), key)
    for path in sources:
        usage.merge(FixtureUsage.read(path, key))
    usage.write(target, key)


class Recorder:
    """Capture fixture setup and finalization while pytest owns fixture resolution."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.tests: dict[str, set[FixtureId]] = defaultdict(set)
        self.fixtures: dict[FixtureId, set[str]] = {}
        self.dependencies: dict[FixtureId, set[FixtureId]] = defaultdict(set)
        self.active: list[FixtureId | None] = []
        self.item: pytest.Item | None = None
        self.path_of = cache(self._path_of)
        self.identity_of = cache(self._identity_of)

    def _path_of(self, name: str) -> str | None:
        path = Path(name)
        if not path.is_absolute():
            path = self.root / path
        if path.suffix != ".py" or not path.is_relative_to(self.root):
            return None
        relative = path.relative_to(self.root)
        if {".git", ".venv", "site-packages"}.intersection(relative.parts):
            return None
        return relative.as_posix() if path.is_file() else None

    def _identity_of(self, definition: pytest.FixtureDef) -> FixtureId | None:
        func = inspect.unwrap(definition.func)
        code = getattr(func, "__code__", None)
        if code is None or (path := self.path_of(code.co_filename)) is None:
            return None
        identity = path, code.co_qualname, definition.argname
        self.fixtures.setdefault(identity, set())
        return identity

    def _note(self, code: CodeType, offset: int) -> Any:
        path = self.path_of(code.co_filename)
        if path is None:
            return sys.monitoring.DISABLE
        if self.active and (identity := self.active[-1]) is not None:
            self.fixtures[identity].add(path)
        return None

    @contextmanager
    def _execution(self, definition: pytest.FixtureDef) -> Iterator[None]:
        self.active.append(self.identity_of(definition))
        try:
            yield
        finally:
            self.active.pop()

    @contextmanager
    def monitor(self) -> Iterator[None]:
        from _pytest.fixtures import FixtureRequest, SubRequest

        active_fixture = FixtureRequest._get_active_fixturedef
        execute = pytest.FixtureDef.execute
        finish = pytest.FixtureDef.finish

        def get(self: FixtureRequest, argname: str) -> pytest.FixtureDef[object]:
            definition = active_fixture(self, argname)
            if isinstance(definition, pytest.FixtureDef):
                recorder._requested(definition, self)
            return definition

        def finalize(self: pytest.FixtureDef, request: SubRequest) -> None:
            with recorder._execution(self):
                finish(self, request)

        def resolve(self: pytest.FixtureDef, request: SubRequest) -> Any:
            recorder._requested(self, request._parent_request)
            return execute(self, request)

        recorder = self
        monitor = sys.monitoring
        tool = next((number for number in (3, 4) if monitor.get_tool(number) is None), None)
        if tool is None:
            raise RuntimeError("No monitoring tool ID available for fixture recording")
        monitor.use_tool_id(tool, "nora.fixture_record")
        events = monitor.events.PY_START, monitor.events.PY_RESUME
        try:
            for event in events:
                monitor.register_callback(tool, event, self._note)
            monitor.set_events(tool, events[0] | events[1])
            FixtureRequest._get_active_fixturedef = get  # type: ignore[method-assign]
            pytest.FixtureDef.execute = resolve  # type: ignore[method-assign]
            pytest.FixtureDef.finish = finalize  # type: ignore[method-assign]
            yield
        finally:
            FixtureRequest._get_active_fixturedef = active_fixture  # type: ignore[method-assign]
            pytest.FixtureDef.execute = execute  # type: ignore[method-assign]
            pytest.FixtureDef.finish = finish  # type: ignore[method-assign]
            monitor.set_events(tool, 0)
            for event in events:
                monitor.register_callback(tool, event, None)
            monitor.free_tool_id(tool)

    def _requested(self, definition: pytest.FixtureDef, request: Any) -> None:
        identity = self.identity_of(definition)
        if self.item is None or identity is None:
            return
        requesting = getattr(request, "_fixturedef", None)
        parent = self.identity_of(requesting) if requesting is not None else None
        # The import-hook template is charged by the selector's declared graph.
        if (parent == ("tests/conftest.py", "isolated_evaluation_template",
                       "isolated_evaluation_template")
                and identity == ("tests/conftest.py", "evaluation_config", "evaluation_config")):
            return
        if parent is not None:
            self.dependencies[parent].add(identity)
        if (path := self.path_of(str(self.item.path))) is not None:
            self.tests[path].add(identity)

    @pytest.hookimpl(tryfirst=True, wrapper=True)
    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> Iterator[None]:
        for item in items:
            path = self.path_of(str(item.path))
            if path is None:
                continue
            fixtures = self.tests[path]
            info = getattr(item, "_fixtureinfo", None)
            if info is not None:
                for definitions in info.name2fixturedefs.values():
                    fixtures.update(
                        identity for definition in definitions
                        if (identity := self.identity_of(definition)) is not None
                    )
        yield

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if "::" not in report.nodeid and (path := self.path_of(report.nodeid)) is not None:
            self.tests.setdefault(path, set())

    @pytest.hookimpl(wrapper=True)
    def pytest_runtestloop(self) -> Iterator[Any]:
        with self.monitor():
            return (yield)

    @pytest.hookimpl(tryfirst=True, wrapper=True)
    def pytest_runtest_protocol(self, item: pytest.Item) -> Iterator[Any]:
        self.item = item
        try:
            return (yield)
        finally:
            self.item = None

    @pytest.hookimpl(tryfirst=True, wrapper=True)
    def pytest_fixture_setup(self, fixturedef: pytest.FixtureDef) -> Iterator[Any]:
        with self._execution(fixturedef):
            return (yield)

    def usage(self) -> FixtureUsage:
        usage = FixtureUsage()
        digest = cache(lambda path: file_hash(self.root / path))
        for path, used in self.tests.items():
            closure = set(used)
            pending = list(used)
            while pending:
                new = self.dependencies.get(pending.pop(), set()) - closure
                closure.update(new)
                pending.extend(new)
            usage.tests[path] = digest(path), closure
        for identity, executed in self.fixtures.items():
            usage.fixtures[identity] = digest(identity[0]), {
                path: digest(path) for path in executed
            }
        usage.conftests = conftest_hashes(self.root)
        return usage


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--fixture-usage-output", type=Path, required=True)


class Publication:
    def __init__(self, config: pytest.Config, key: str, recorder: Recorder | None) -> None:
        self.config = config
        self.key = key
        self.recorder = recorder
        self.usage: FixtureUsage | None = None
        self.incomplete = False

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node: Any, error: object) -> None:
        data = getattr(node, "workeroutput", {}).get("fixture_usage")
        if error or data is None:
            self.incomplete = True
            return
        incoming = FixtureUsage.decode(data, self.key)
        if self.usage is None:
            self.usage = incoming
        else:
            self.usage.merge(incoming, workers=True)

    def pytest_sessionfinish(self, exitstatus: int) -> None:
        if exitstatus not in (0, 1, 5):
            return
        usage = self.recorder.usage() if self.recorder else self.usage
        if usage is None or self.incomplete:
            raise pytest.UsageError("Incomplete fixture recording")
        if hasattr(self.config, "workerinput"):
            self.config.workeroutput["fixture_usage"] = usage.encode(self.key)  # type: ignore[attr-defined]
            return
        path = self.config.getoption("--fixture-usage-output")
        if path.exists():
            usage = _append_phase(path, usage, self.key)
        usage.write(path, self.key)


def _append_phase(path: Path, phase: FixtureUsage, key: str) -> FixtureUsage:
    previous = FixtureUsage.read(path, key)
    previous.merge(phase)
    return previous


def pytest_configure(config: pytest.Config) -> None:
    root = config.rootpath
    workers = bool(getattr(config.option, "numprocesses", 0))
    recorder = Recorder(root) if hasattr(config, "workerinput") or not workers else None
    if recorder is not None:
        config.pluginmanager.register(recorder)
    config.pluginmanager.register(Publication(config, record_key(root), recorder))
