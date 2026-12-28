"""Record pytest's per-file fixture closure and fixture execution dependencies."""

from __future__ import annotations

import fcntl
import hashlib
import inspect
import os
import platform
import re
import stat
import subprocess
import sys
from collections import defaultdict
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from functools import cache
from pathlib import Path, PurePosixPath
from threading import Lock, Thread
from types import CodeType, FrameType
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest

if TYPE_CHECKING or __package__:
    from scripts.testmon_record import RECORD_NAME as RECORD_NAME
    from scripts.testmon_record import FixtureId, RepoReads, RepoWideCause
    from scripts.testmon_record import FixtureUsage as FixtureUsage
else:
    from testmon_record import RECORD_NAME as RECORD_NAME
    from testmon_record import FixtureId, RepoReads, RepoWideCause
    from testmon_record import FixtureUsage as FixtureUsage

_PROCESS_PREFIXES = ("os.fork", "os.spawn", "os.posix_spawn", "os.exec")
_RUNNER_DIRECTORIES = {
    ".git", ".venv", "site-packages", "__pycache__", ".pytest_cache", "complete-result",
}
_RUNNER_FILES = {
    RECORD_NAME, ".coverage", "coverage.xml", ".testmondata",
    ".testmondata-shm", ".testmondata-wal", ".testmondata-journal",
}
_GIT_INDEX = ("git", "ls-files", "--cached", "-z")
# These programs' recorded reads are limited to repository paths in their arguments.
_ARGUMENT_READ_PROGRAMS = frozenset({"redis-server", "ffmpeg", "ffprobe"})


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


def merge_records(paths: Iterable[Path], target: Path, key: str) -> None:
    sources = iter(paths)
    usage = FixtureUsage.read(next(sources), key)
    for path in sources:
        usage.merge(FixtureUsage.read(path, key))
    usage.write(target, key)


def _repo_files(root: Path) -> set[str]:
    if (root / ".git").exists():
        # Run before enabling the audit hook. Git reports only repository-owned names.
        indexed = subprocess.run(  # noqa: S603 -- fixed git index query
            _GIT_INDEX, cwd=root, stdout=subprocess.PIPE, check=True,
        ).stdout
        return {os.fsdecode(path) for path in indexed.split(b"\0") if path}
    # Generated pytest projects have no index. Their initial files are their inputs.
    return {str((directory / name).relative_to(root))
            for directory, _, names in root.walk() for name in names}


class AuditReads:
    """Attribute repository reads only when their execution owns a context."""

    def __init__(self, root: Path) -> None:
        self.root = str(root)
        self.prefix = self.root + os.sep
        self.files = {path for path in _repo_files(root)
                      if not _RUNNER_DIRECTORIES.intersection(path.split("/"))}
        self.directories = {str(parent) for file in self.files
                            for parent in PurePosixPath(file).parents}
        self.owner: ContextVar[str | FixtureId | None] = ContextVar("read_owner", default=None)
        self.suspended = ContextVar("fixture_read_suspended", default=False)
        self.reads: dict[str | FixtureId, RepoReads] = {}
        self.unattributed: dict[str, int] = {}
        self.lock = Lock()
        self.enabled = True

    @contextmanager
    def owning(self, owner: str | FixtureId | None) -> Iterator[None]:
        token = self.owner.set(owner)
        try:
            yield
        finally:
            self.owner.reset(token)

    @contextmanager
    def suspend(self) -> Iterator[None]:
        token = self.suspended.set(True)
        try:
            yield
        finally:
            self.suspended.reset(token)

    def _relative(self, target: str | bytes | os.PathLike) -> str | None:
        path = os.fsdecode(target)
        if not os.path.isabs(path):
            path = os.path.join(os.getcwd(), path)
        path = os.path.normpath(path)
        if path.startswith(self.prefix):
            return path[len(self.prefix):]
        return "." if path == self.root else None

    def _note(
        self, event: str, *, opened: str | None = None, listed: str | None = None,
        process: tuple | None = None,
    ) -> None:
        owner = self.owner.get()
        cause = (
            self._cause(event, process, sys._getframe(1))
            if owner is not None and opened is None and listed is None else None
        )
        with self.lock:
            if not self.enabled:
                return
            if owner is None:
                program = f" {_program_name(event, process)}" if process is not None else ""
                frame = sys._getframe(1)
                location = "unknown"
                while frame is not None:
                    name = frame.f_code.co_filename
                    if name != __file__ and (relative := self._relative(name)) in self.files:
                        location = f"{relative}:{frame.f_lineno}"
                        break
                    frame = frame.f_back
                key = f"{event}{program} at {location}"
                self.unattributed[key] = self.unattributed.get(key, 0) + 1
                return
            reads = self.reads.get(owner)
            if reads is None:
                reads = self.reads[owner] = RepoReads()
            if opened is not None:
                reads.opened.add(opened)
            elif listed is not None:
                reads.listed.add(listed)
            elif cause is not None:
                reads.repo_wide = True
                reads.causes.add(cause)

    def _cause(self, event: str, process: tuple | None, frame: FrameType | None) -> RepoWideCause:
        try:
            program = _program_name(event, process) if process is not None else ""
        except TypeError:
            program = ""
        invocation = ""
        python = re.fullmatch(r"(?:python|pypy)(?:[0-9]+(?:\.[0-9]+)?)?t?d?", program)
        if process is not None and python:
            argv, cwd = _process_invocation(event, process)
            invocation = self._python_invocation(argv, cwd)
        if "\\" in program or program in {".", ".."}:
            program = ""
        while frame is not None:
            name = frame.f_code.co_filename
            relative = self._relative(name)
            if (name != __file__ and relative is not None and relative in self.files
                    and "\\" not in relative and "\0" not in relative):
                return RepoWideCause(event, program, invocation, relative)
            frame = frame.f_back
        return RepoWideCause(event, program, invocation)

    def _python_invocation(self, argv: object, cwd: str) -> str:
        if not isinstance(argv, (list, tuple)):
            return ""
        arguments = iter(argv[1:])
        for raw in arguments:
            if not isinstance(raw, (str, bytes, os.PathLike)):
                return ""
            arg = os.fsdecode(raw)
            if arg == "--check-hash-based-pycs":
                next(arguments, None)
                continue
            if arg == "--":
                script = next(arguments, None)
                return self._script_path(script, cwd)
            if not arg.startswith("-"):
                return self._script_path(arg, cwd)
            if arg == "-" or arg.startswith("--"):
                return ""
            # CPython accepts combined short switches before a mode or option value.
            option = arg[1:].lstrip("bBdEhiIOPqRsSuvx?")
            if option.startswith("c"):
                return "-c"
            if option.startswith("m"):
                module = option[1:] or next(arguments, "")
                if isinstance(module, bytes):
                    module = os.fsdecode(module)
                if isinstance(module, str) and all(
                    part.isidentifier() for part in module.split(".")
                ):
                    return f"-m {module}"
                return ""
            if option in {"W", "X"}:
                next(arguments, None)
        return ""

    def _script_path(self, script: object, cwd: str) -> str:
        if not isinstance(script, (str, bytes, os.PathLike)):
            return ""
        name = os.fsdecode(script)
        if not name or "\0" in name:
            return ""
        path = self._relative(os.path.realpath(os.path.join(cwd, name)))
        return path if path and path != "." and "\\" not in path else ""

    def _fd_target(self, fd: int) -> str | None:
        try:
            if sys.platform == "darwin":
                return os.fsdecode(fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024)).split(b"\0", 1)[0])
            return os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            return None

    def _open(self, target: Any, flags: int) -> None:
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
            return
        if isinstance(target, int):
            try:
                if not stat.S_ISREG(os.fstat(target).st_mode):
                    return
            except OSError:
                return
            target = self._fd_target(target)
        if not isinstance(target, (str, bytes, os.PathLike)):
            self._note("open")
            return
        relative = self._relative(target)
        if relative is None or relative not in self.files or relative in _RUNNER_FILES:
            return
        if _runner_source_io(sys._getframe(3), unowned=self.owner.get() is None):
            return
        path = os.path.join(self.root, relative)
        owner = self.owner.get()
        reads = self.reads.get(owner) if owner is not None else None
        if reads is not None and relative in reads.opened:
            return
        try:
            regular = stat.S_ISREG(os.lstat(path).st_mode)
            if not regular and os.path.islink(path):
                path = os.path.realpath(path)
                relative = self._relative(path)
                regular = relative in self.files and stat.S_ISREG(os.stat(path).st_mode)
        except FileNotFoundError:
            return
        except OSError:
            self._note("open")
            return
        if regular:
            self._note("open", opened=relative)

    def _list(self, event: str, target: Any, *, descriptor: int | None = None) -> None:
        fd = target if isinstance(target, int) else descriptor
        if fd is not None:
            name = "." if isinstance(target, int) else os.fsdecode(target)
            resolved = self._fd_target(fd)
            if resolved is None or self._relative(os.path.join(resolved, name)) is not None:
                self._note(event)
            return
        if target is None:
            target = "."
        if not isinstance(target, (str, bytes, os.PathLike)):
            self._note(event)
            return
        relative = self._relative(target)
        if relative is None:
            return
        if event == "os.fwalk":
            self._note(event)
        elif relative in self.directories and not _runner_directory_io(sys._getframe(3)):
            self._note(event, listed=relative)

    def _note_program_arguments(self, event: str, args: tuple) -> None:
        argv, cwd = _process_invocation(event, args)
        if not isinstance(argv, (list, tuple)):
            return
        for raw in argv[1:]:
            name = os.fsdecode(raw)
            if name.startswith("--") and "=" in name:
                name = name.partition("=")[2]
            if not name or "\0" in name:
                continue
            path = os.path.realpath(os.path.join(cwd, name))
            relative = self._relative(path)
            if (relative is None or "\\" in relative
                    or _RUNNER_DIRECTORIES.intersection(relative.split("/"))):
                continue
            if os.path.isdir(path):
                self._note(event, listed=relative)
            elif os.path.exists(path):
                self._note(event, opened=relative)

    def audit(self, event: str, args: tuple) -> None:
        if not self.enabled or self.suspended.get():
            return
        if event == "open":
            self._open(args[0], args[2])
        elif event in ("os.listdir", "os.scandir"):
            self._list(event, args[0])
        elif event == "os.fwalk":
            self._list(event, args[0], descriptor=args[4])
        elif event == "glob.glob/2":
            pattern, _, root, fd = args
            prefix = os.path.dirname(os.fsdecode(pattern))
            while any(char in prefix for char in "*?["):
                prefix = os.path.dirname(prefix)
            self._list(
                event, os.path.join(os.fsdecode(root) if root else "", prefix), descriptor=fd
            )
        elif event in ("subprocess.Popen", "os.system") or event.startswith(_PROCESS_PREFIXES):
            if self.owner.get() is not None:
                start_event, start_args = event, args
                # Unix spawn* forks in os._spawnvef and execs after child auditing stops.
                if (event == "os.fork"
                        and _caller_site(frame := sys._getframe(2)) == ("os", "_spawnvef")):
                    start_event = "os.spawn"
                    start_args = (None, frame.f_locals["file"], frame.f_locals["args"])
                if _program_name(start_event, start_args) in _ARGUMENT_READ_PROGRAMS:
                    self._note_program_arguments(start_event, start_args)
                    return
            if event == "subprocess.Popen":
                command, argv, cwd, _ = args
                if _runner_command(command, argv):
                    return
                if self._relative(cwd if cwd is not None else ".") is None:
                    return
            elif self._relative(".") is None:
                return
            self._note(event, process=args)


def _program_name(event: str, args: tuple) -> str:
    if event == "os.system":
        return "sh"
    if event.startswith("os.fork"):
        return os.path.basename(sys.executable)
    program = args[1] if event == "os.spawn" else args[0]
    if isinstance(program, int):
        return ""
    return os.path.basename(os.fsdecode(program))


def _process_invocation(event: str, args: tuple) -> tuple[object, str]:
    if event == "subprocess.Popen":
        return args[1], os.fsdecode(args[2]) if args[2] is not None else "."
    if event == "os.spawn":
        return args[2], "."
    if event in {"os.exec", "os.posix_spawn"}:
        return args[1], "."
    return None, "."


def _caller_site(frame: FrameType) -> tuple[str, str]:
    return frame.f_globals.get("__name__", ""), frame.f_code.co_name


def _runner_source_io(frame: FrameType, *, unowned: bool) -> bool:
    while frame.f_back is not None and (
        _caller_site(frame) in {("pathlib", "open"), ("pathlib", "read_bytes")}
        or (unowned and frame.f_globals.get("__name__") in {"inspect", "tokenize", "linecache"})
    ):
        frame = frame.f_back
    return _caller_site(frame) in {
        ("_pytest.assertion.rewrite", "_rewrite_test"),
        ("testmon.process_code", "read_source_sha"),
        ("importlib._bootstrap_external", "get_data"),
        ("warnings", "_formatwarnmsg_impl"),
        ("_pytest._code.source", "findsource"),
        ("_pytest._code.source", "__init__"),
        ("coverage.debug", "short_stack"),  # Who started it: `scripts.testmon_monitor`, for one.
    }


def _runner_directory_io(frame: FrameType) -> bool:
    while frame.f_back is not None and (
        _caller_site(frame) in {("pathlib", "_scandir"), ("pathlib", "_select_from"),
                                ("pathlib", "glob"), ("_pytest.config", "<genexpr>")}
        or frame.f_globals.get("__name__") in {"glob", "importlib.metadata"}
    ):
        frame = frame.f_back
    return _caller_site(frame) in {
        ("_pytest.pathlib", "scandir"),
        ("_pytest.config", "_set_initial_conftests"),
        ("_pytest.config", "_decide_args"),
        ("testmon.common", "<genexpr>"),
        ("importlib._bootstrap_external", "_fill_cache"),
    }


@cache
def _runner_signatures() -> set[tuple[str, ...]]:
    # execnet.gateway_io.popen_args, xdist.remote.getinfodict -> platform,
    # testmon.process_code.noncached_get_files_shas, and pytest_cost.finish.
    signatures = {
        (sys.executable, "-u", "-c", "import sys;exec(eval(sys.stdin.readline()))"),
        ("uname", "-p"),
        ("git", "ls-files", "--stage", "-m"),
        ("git", "rev-parse", "--absolute-git-dir"),
        _GIT_INDEX,
    }
    if sys.platform == "darwin":
        target = platform._follow_symlinks(sys.executable)  # type: ignore[attr-defined]
        signatures.add(("file", "-b", target))
    return signatures


def _runner_command(command: Any, argv: Any) -> bool:
    if not isinstance(argv, (tuple, list)) or not argv:
        return False
    try:
        signature = tuple(os.fsdecode(arg) for arg in argv)
        return os.fsdecode(command) == signature[0] and signature in _runner_signatures()
    except TypeError:
        return False


class Recorder:
    """Capture test reads and fixture dependencies while pytest owns execution."""

    def __init__(self, root: Path, audit: AuditReads) -> None:
        self.root = root
        self.audit = audit
        self.tests: dict[str, set[FixtureId]] = defaultdict(set)
        self.fixtures: dict[FixtureId, set[tuple[str, str]]] = {}
        self.dependencies: dict[FixtureId, set[FixtureId]] = defaultdict(set)
        self.item: pytest.Item | None = None
        self.deselected: set[str] = set()
        self.selected: set[str] = set()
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
        if isinstance(identity := self.audit.owner.get(), tuple):
            self.fixtures[identity].add((path, code.co_qualname.replace(".<locals>", "")))
        return None

    @contextmanager
    def _execution(self, definition: pytest.FixtureDef) -> Iterator[None]:
        with self.audit.owning(self.identity_of(definition)):
            yield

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
        self.selected.update(path for item in items if (path := self.path_of(str(item.path))))

    def pytest_deselected(self, items: list[pytest.Item]) -> None:
        self.deselected.update(path for item in items if (path := self.path_of(str(item.path))))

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

    @pytest.hookimpl(tryfirst=True, wrapper=True)
    def pytest_runtest_call(self, item: pytest.Item) -> Iterator[Any]:
        with self.audit.owning(self.path_of(str(item.path))):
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
                path: digest(path) for path, _ in executed
            }
            usage.fixture_functions[identity] = executed
        usage.conftests = conftest_hashes(self.root)
        usage.deselected = self.deselected - self.selected
        with self.audit.lock:
            self.audit.enabled = False
            usage.unattributed = self.audit.unattributed.copy()
            for owner, reads in self.audit.reads.items():
                if isinstance(owner, tuple):
                    usage.fixture_reads[owner] = reads
                elif owner in usage.conftests:
                    usage.conftest_reads[owner] = reads
                elif owner in usage.tests:
                    usage.reads[owner] = reads
                else:
                    usage.unattributed[f"Uncollected import: {owner}"] = 1
        return usage


_AUDIT_KEY = pytest.StashKey[AuditReads]()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--fixture-usage-output", type=Path, required=True)
    global _audit_hook_installed
    # Registration precedes pytest's path discovery and the initial conftests.
    if not _audit_hook_installed:
        sys.addaudithook(_audit_event)  # noqa: TID251 - for the whole run, and in no test
        os.register_at_fork(after_in_child=_stop_auditing_child)
        _audit_hook_installed = True


_audit_hook_installed = False
_active_audit: AuditReads | None = None


def _stop_auditing_child() -> None:
    # The parent's fork evidence covers the child's effects.
    if _active_audit is not None:
        _active_audit.enabled = False


def _audit_event(event: str, args: tuple) -> None:
    if (audit := _active_audit) is not None:
        audit.audit(event, args)


@contextmanager
def _thread_owners(audit: AuditReads) -> Iterator[None]:
    start, submit = Thread.start, ThreadPoolExecutor.submit

    def start_owned(thread: Thread) -> None:
        owner = audit.owner.get()
        if owner is None:
            return start(thread)
        run = thread.run
        original = vars(thread).get("run")

        def restore() -> None:
            if original is None:
                vars(thread).pop("run", None)
            else:
                thread.run = original  # type: ignore[method-assign]

        def run_owned() -> None:
            restore()
            with audit.owning(owner):
                run()

        # Thread.start returns only after the thread bootstraps, not after it runs.
        thread.run = run_owned  # type: ignore[method-assign]
        try:
            start(thread)
        except BaseException:
            restore()
            raise

    def submit_owned(pool: ThreadPoolExecutor, fn: Any, /, *args: Any, **kwargs: Any) -> Any:
        owner = audit.owner.get()

        def work() -> Any:
            with audit.owning(owner):
                return fn(*args, **kwargs)

        # A newly created pool thread is infrastructure for later submissions too.
        with audit.owning(None):
            return submit(pool, work)

    with patch.object(Thread, "start", start_owned), patch.object(
        ThreadPoolExecutor, "submit", submit_owned,
    ):
        yield


@pytest.hookimpl(tryfirst=True, wrapper=True)
def pytest_load_initial_conftests(early_config: pytest.Config) -> Iterator[Any]:
    from _pytest import config, python

    global _active_audit
    audit = AuditReads(early_config.rootpath.resolve())
    early_config.stash[_AUDIT_KEY] = audit
    _active_audit = audit
    conftest_import, test_import = config.import_path, python.import_path

    def import_conftest(path: str | os.PathLike[str], **kwargs: Any) -> Any:
        with audit.owning(audit._relative(path)):
            return conftest_import(path, **kwargs)

    def import_test(path: str | os.PathLike[str], **kwargs: Any) -> Any:
        with audit.owning(audit._relative(path)):
            return test_import(path, **kwargs)

    def cleanup() -> None:
        global _active_audit
        _active_audit = None
        config.import_path = conftest_import
        python.import_path = test_import

    config.import_path = import_conftest
    python.import_path = import_test
    early_config.add_cleanup(cleanup)
    owners = _thread_owners(audit)
    owners.__enter__()
    early_config.add_cleanup(lambda: owners.__exit__(None, None, None))
    return (yield)


class Publication:
    def __init__(self, config: pytest.Config, key: str, recorder: Recorder) -> None:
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

    @pytest.hookimpl(trylast=True, wrapper=True)
    def pytest_sessionfinish(self, exitstatus: int) -> Iterator[Any]:
        result = yield
        if exitstatus not in (0, 1, 5):
            return result
        with self.recorder.audit.suspend():
            usage = self.recorder.usage()
            if self.incomplete:
                raise pytest.UsageError("Incomplete fixture recording")
            if self.usage is not None:
                usage.merge(self.usage, workers=True)
            elif getattr(self.config.option, "numprocesses", 0):
                raise pytest.UsageError("Missing worker fixture records")
            if hasattr(self.config, "workerinput"):
                self.config.workeroutput["fixture_usage"] = usage.encode(self.key)  # type: ignore[attr-defined]
                return result
            path = self.config.getoption("--fixture-usage-output")
            if path.exists():
                previous = FixtureUsage.read(path, self.key)
                previous.merge(usage)
                usage = previous
            usage.write(path, self.key)
        return result


def pytest_configure(config: pytest.Config) -> None:
    audit = config.stash[_AUDIT_KEY]
    recorder = Recorder(Path(audit.root), audit)
    with audit.suspend():
        publication = Publication(config, record_key(recorder.root), recorder)
    config.pluginmanager.register(recorder)
    config.pluginmanager.register(publication)
