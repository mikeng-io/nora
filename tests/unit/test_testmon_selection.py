"""The recorded-dependency class of scripts/affected_tests.py on a GENERATED
mini package — real pytest-testmon recording under tmp_path, real edits, real
select(). No production rows; the record is built by the test, so a fake never
has to answer for the tool.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from scripts.affected_names import reach
from scripts.affected_tests import ALL, _import_graph, git_changed_paths, select
from scripts.fixture_record import RECORD_NAME, FixtureUsage, conftest_hashes, file_hash
from scripts.testmon_record import dep_hash

ROOT = Path(__file__).resolve().parents[2]


def _mini(root: Path) -> Path:
    """A package + tests, recorded once by the real tool."""
    (root / "pkg").mkdir(parents=True)
    (root / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n")
    (root / "conftest.py").write_text("")
    (root / "pkg/__init__.py").write_text("")
    (root / "pkg/core.py").write_text(
        "def helper(x):\n    return x + 1\n\ndef other(y):\n    return y * 2\n"
    )
    (root / "pkg/settings.py").write_text("LIMIT = 10\n")
    (root / "pkg/api.py").write_text("from pkg.settings import LIMIT\n")
    (root / "pkg/unused.py").write_text("def never():\n    return 0\n")
    tests = root / "tests"
    tests.mkdir()
    (tests / "test_api.py").write_text(
        "from pkg.api import LIMIT\n\ndef test_api():\n    assert LIMIT == 10\n"
    )
    (tests / "test_core.py").write_text(
        "from pkg.core import helper\n\ndef test_helper():\n    assert helper(1) == 2\n"
    )
    (tests / "test_words.py").write_text(
        "from pkg.core import helper\n\ndef test_words():\n    assert helper.__doc__ is None\n"
    )
    (tests / "test_other.py").write_text(
        "from pkg.core import other\n\ndef test_other():\n    assert other(2) == 4\n"
    )
    (tests / "test_settings.py").write_text(
        "from pkg.settings import LIMIT\n\ndef test_limit():\n    assert LIMIT == 10\n"
    )
    (tests / "test_reader.py").write_text(
        "from pathlib import Path\n\n"
        "def test_reads():\n    assert Path('docs/notes.md').read_text()\n"
    )
    (tests / "test_unrelated.py").write_text("def test_unrelated():\n    assert 1\n")
    (root / "docs").mkdir()
    (root / "docs/notes.md").write_text("# notes\n")
    return root


def _pytest(repo: Path, *args: str) -> subprocess.CompletedProcess:
    _record_inputs(repo)
    return subprocess.run(  # noqa: S603 - this interpreter, generated repo
        [sys.executable, "-m", "pytest", "-q", "-p", "scripts.fixture_record",
         f"--fixture-usage-output={repo / RECORD_NAME}", *args],
        cwd=repo, env={**os.environ, "PYTHONPATH": str(ROOT)},
        capture_output=True, text=True, check=False, timeout=120,
    )


@pytest.fixture
def recorded(tmp_path: Path) -> Path:
    repo = _mini(tmp_path / "repo")
    done = _pytest(repo, "--testmon")
    assert done.returncode == 0, done.stdout + done.stderr
    assert (repo / ".testmondata").is_file()
    return repo


def _select_edit(repo: Path, path: str, source: str) -> list[str] | str:
    """Commit the recorded tree, then edit one file as a pull request would."""
    for args in (["init", "-q"], ["add", "."],
                 ["-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                  "-c", "commit.gpgsign=false", "commit", "-qm", "recorded"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)  # noqa: S603
    (repo / path).write_text(source)
    changed = git_changed_paths(repo, "HEAD", include_worktree=True)
    assert path in changed
    changed[:] = [path]
    return select(changed, repo)


_OTHER = "\ndef other(y):\n    return y * 2\n"


def test_a_function_body_edit_selects_only_the_tests_that_ran_it(recorded):
    source = "def helper(x):\n    return x + 2\n" + _OTHER
    assert _select_edit(recorded, "pkg/core.py", source) == ["tests/test_core.py"]


def test_a_docstring_edit_selects_tests_that_never_call_the_function(recorded):
    """A tool's docstring is prompt text: tests read it without a call."""
    source = 'def helper(x):\n    """Add one."""\n    return x + 1\n' + _OTHER
    selected = _select_edit(recorded, "pkg/core.py", source)
    assert selected == ["tests/test_core.py", "tests/test_words.py"]


def _reach(old: str, new: str, other: str = "", *, name: str = "other.py"):
    """What a change of `m.py` reaches there and in one file that imports it."""
    files = {"m.py": new, name: other}
    return reach("m.py", old, new, read=files.get, is_test=lambda path: path.startswith("tests/"),
                 importers=lambda path: [name] if path == "m.py" and other else [])


def _edit(body: str, importer: str = "", **kwargs):
    return _reach(body.replace("2", "1"), body, importer, **kwargs)


@pytest.mark.parametrize(("body", "importer", "expected"), [
    ("def make(): return 2\n", "", {"m.py": {"make"}}),
    ("def make(): return 2\nTABLE = make()\ndef read(): return TABLE\n", "",
     {"m.py": {"make", "read"}}),
    ("def make(): return 2\ndef build(): return make()\nTABLE = build()\n"
     "def read(): return TABLE\n", "", {"m.py": {"make", "read"}}),
    ("class R:\n    def __init__(self): self.n = 2\nTABLE = R()\ndef read(): return TABLE\n", "",
     {"m.py": {"R.__init__", "read"}}),
    ("class R:\n    def __init_subclass__(cls): cls.n = 2\ndef read(): return R\n", "",
     {"m.py": {"R.__init_subclass__", "read"}}),
    ("def make(): return 2\n", "from m import make\n" "@make\ndef run(): pass\ndef go(): run()\n",
     {"m.py": {"make"}, "other.py": {"go"}}),
    ("def make(): return 2\n", "import m\ndef run(x=m.make()): pass\ndef go(): run()\n",
     {"m.py": {"make"}, "other.py": {"go"}}),
    ("def make(): return 2\n", "from m import make\ndef run(): return make()\n",
     {"m.py": {"make"}}),
    ("LIMIT = 2\n", "from m import LIMIT as TOP\ndef run(): return TOP\ndef idle(): pass\n",
     {"other.py": {"run"}}),
    ("LIMIT = 2\n", "import m\ndef run(): return m.LIMIT\ndef idle(): return m.OTHER\n",
     {"other.py": {"run"}}),
    ("LIMIT = 2\n", "import m\nTOP = m.LIMIT + 5\ndef run(): return TOP\n", {"other.py": {"run"}}),
    ("LIMIT = 2\n", "def run():\n    from m import LIMIT\n    return LIMIT\n",
     {"other.py": {"run"}}),
    ("Kind = int, 2\n", "from m import Kind\ndef tool(k: Kind): pass\nTOOLS = [tool]\n"
     "def run(): return TOOLS\n", {"other.py": {"run"}}),
    ("class Row:\n    size: int = 2\n    def total(self): return self.size\n",
     "from m import Row\ndef make(): return Row()\ndef show(row: Row): return row\n",
     {"m.py": {"Row.total"}, "other.py": {"make"}}),
], ids=["called-later", "called-at-import", "through-a-helper", "through-a-class", "class-hook",
        "decorator", "default", "importer-calls-it-later", "constant", "constant-by-module",
        "constant-into-constant", "import-in-a-function", "schema-type", "class-body"])
def test_a_change_reaches_the_functions_that_use_its_name(body, importer, expected):
    assert dict(_edit(body, importer).functions) == expected


_BEFORE = ("import os\nLIMIT = 1\nclass Store:\n    def get(self): return LIMIT\n"
           "def read(): return LIMIT\n")


@pytest.mark.parametrize("after", [
    _BEFORE.replace("LIMIT = 1\n", "LIMIT = 1\nEXTRA = make(3)\ndef make(n): return n\n"),
    _BEFORE.replace("import os\n", "import os\nimport re\nfrom typing import Any\n"),
    _BEFORE.replace("    def get", "    def put(self): return 0\n    def get"),
    "def early(): pass\n" + _BEFORE,
    _BEFORE.replace("import os\n", "import os\n# A comment.\n\n"),
], ids=["name", "import", "method", "function-above-others", "comment"])
def test_what_a_change_only_adds_reaches_nothing_that_was_there(after):
    found = _reach(_BEFORE, after, "from m import Store, read\ndef run(): return read(), Store()\n")
    assert not found.functions and not found.whole and not found.tests


@pytest.mark.parametrize(("before", "after"), [
    ("def read(): return min(1, 2)\n", "def read(): return min(1, 2)\ndef min(*_): return 0\n"),
    ("class A(Base):\n    pass\ndef read(): return A()\n",
     "class A(Base):\n    def get(self): pass\ndef read(): return A()\n"),
    ("META = Meta()\ndef read(): return META\n",
     "META = Meta()\nUSERS = Table(META)\ndef read(): return META\n"),
    ("META = Meta()\ndef read(): return META\n",
     "META = Meta()\n" "@META.on\ndef hook(): pass\ndef read(): return META\n"),
], ids=["shadows-a-builtin", "may-override", "written-to-by-a-call", "registered-on"])
def test_an_addition_that_changes_an_old_name_reaches_its_users(before, after):
    assert _reach(before, after).functions["m.py"] >= {"read"}


def test_top_level_code_that_names_nothing_counts_for_the_whole_module():
    assert _edit("LIMIT = 5\nregister(2)\n").whole == {"m.py"}
    assert _edit("LIMIT = 2\n", "from m import LIMIT\nregister(LIMIT)\n").whole == {"other.py"}


@pytest.mark.parametrize("source", [
    'def tool():\n    """New 2."""\n',
    'class Tools:\n    def tool(self):\n        """New 2."""\n',
], ids=["function", "method"])
def test_a_docstring_reaches_what_names_its_function(source):
    """A tool's docstring is prompt text: it is read without a call."""
    name = "tool" if source.startswith("def") else "Tools"
    other = f"from m import {name}\nALL = [{name}]\ndef show(): return ALL\n"
    assert _edit(source, other).functions["other.py"] == {"show"}


def test_a_changed_name_reaches_the_tests_that_import_it():
    other = "from m import {}\ndef test_it(): pass\n"
    body = "LIMIT = 2\nOTHER = 5\n"
    assert _edit(body, other.format("LIMIT"), name="tests/test_a.py").tests == {"tests/test_a.py"}
    assert not _edit(body, other.format("OTHER"), name="tests/test_a.py").tests


@pytest.mark.parametrize(("test", "after", "listed"), [
    ("from m import Store", "class Store:\n    def get(self): pass\n    def put(self): 0\n", True),
    ("import m", "class Store:\n    def get(self): pass\nclass Other: pass\n", True),
    ("from m import Store", "class Store:\n    def get(self): pass\nclass Other: pass\n", False),
], ids=["new-method", "new-name-in-the-module", "new-name-beside-it"])
def test_what_is_added_reaches_the_tests_that_may_list_it(test, after, listed):
    """A test may forbid an addition: `vars(Store)`, or every class of a module."""
    before = "class Store:\n    def get(self): pass\n"
    found = _reach(before, after, f"{test}\ndef test_it(): pass\n", name="tests/test_a.py")
    assert found.tests == ({"tests/test_a.py"} if listed else set())


def test_a_method_added_to_a_protocol_reaches_what_checks_against_it():
    before = "class Port(Protocol):\n    def get(self): ...\n"
    other = "from m import Port\ndef fits(x): return isinstance(x, Port)\n"
    found = _reach(before, before + "    def put(self): ...\n", other)
    assert found.functions["other.py"] == {"fits"}


@pytest.mark.parametrize("body", [
    "def run(n=2): return n\n", "LIMIT = 2\ndef run(n=LIMIT): return n\n",
    "@cached(2)\ndef run(): return 5\n",
    "LIMIT = 2\nclass A:\n    def run(self, n=LIMIT): return n\n",
], ids=["default", "default-by-name", "decorator", "method"])
def test_a_changed_default_or_decorator_changes_the_function(body):
    assert {name.rpartition(".")[2] for name in _edit(body).functions["m.py"]} == {"run"}


def test_a_function_moved_down_the_file_was_not_changed(recorded):
    """The record numbers a file's functions, so one more above them once renamed them all."""
    source = (recorded / "pkg/core.py").read_text()
    above = "def first():\n    return 0\n\n" + source
    assert _select_edit(recorded, "pkg/core.py", above) == []


def test_a_module_level_constant_edit_selects_the_importing_test(recorded):
    (recorded / "pkg/settings.py").write_text("LIMIT = 11\n")
    selected = select(["pkg/settings.py"], recorded)
    assert selected != ALL
    assert "tests/test_settings.py" in selected
    assert "tests/test_api.py" in selected  # reaches it through pkg.api
    assert "tests/test_core.py" not in selected


def test_a_constant_edit_follows_imports_through_production_modules(recorded):
    """`from pkg.api import LIMIT` never names pkg.settings — only the
    transitive production import graph selects this test (the record cannot
    see a collection-time import)."""
    (recorded / "pkg/settings.py").write_text("LIMIT = 111\n")
    selected = select(["pkg/settings.py"], recorded)
    assert selected != ALL
    assert "tests/test_api.py" in selected
    # and the selection really is the transitive one, not everything
    assert "tests/test_unrelated.py" not in selected


def test_unresolvable_importers_fail_closed_to_all(recorded, monkeypatch):
    monkeypatch.setattr(
        "scripts.affected_tests._import_graph",
        lambda repo: 1 / 0,
    )
    assert select(["pkg/settings.py"], recorded) == ALL


def test_an_invalid_python_file_is_all_not_a_subset(recorded):
    (recorded / "pkg/broken.py").write_text("def broken(:\n")
    assert select(["pkg/settings.py"], recorded) == ALL


def _shape_repo(
    root: Path, init: str, test_src: str, api: str = "from pkg import LIMIT\n",
) -> Path:
    (root / "pkg").mkdir(parents=True)
    (root / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n")
    (root / "conftest.py").write_text("")
    (root / "pkg/__init__.py").write_text(init)
    (root / "pkg/settings.py").write_text("LIMIT = 10\n")
    (root / "pkg/api.py").write_text(api)
    (root / "pkg/mod.py").write_text("Y = 1\n")
    (root / "pkg/unused.py").write_text("X = 1\n")
    (root / "tests").mkdir()
    (root / "tests/test_target.py").write_text(test_src)
    (root / "tests/test_unrelated.py").write_text("def test_u():\n    assert 1\n")
    done = _pytest(root, "--testmon")
    assert done.returncode == 0, done.stdout + done.stderr
    return root


_INIT_REEXPORT = "from .settings import LIMIT\n"
_INIT_ABSOLUTE = "from pkg.settings import LIMIT\n"
_TARGET_DIRECT = "from pkg.api import LIMIT\n\ndef test_target():\n    assert LIMIT == 10\n"
_TARGET_IMPORT_MOD = "import pkg.api\n\ndef test_target():\n    assert pkg.api.LIMIT == 10\n"
_TARGET_FROM_PKG_MOD = "from pkg import api\n\ndef test_target():\n    assert api.LIMIT == 10\n"
_TARGET_FROM_PKG = "from pkg import LIMIT\n\ndef test_target():\n    assert LIMIT == 10\n"
_TARGET_BODY = "def test_target():\n    from pkg.api import LIMIT\n    assert LIMIT == 10\n"
_TARGET_TYPE_CHECKING = (
    "from typing import TYPE_CHECKING\n"
    "if TYPE_CHECKING:\n    from pkg.api import LIMIT\n"
    "else:\n    LIMIT = 10\n"
    "def test_target():\n    assert LIMIT == 10\n"
)
_TARGET_TRY = (
    "try:\n    from pkg.api import LIMIT\n"
    "except ImportError:\n    LIMIT = 10\n"
    "def test_target():\n    assert LIMIT == 10\n"
)
_TARGET_RELATIVE_API = "from pkg.api import LIMIT\n\ndef test_target():\n    assert LIMIT == 10\n"


@pytest.mark.parametrize(("init", "test_src", "edit_path"), [
    (_INIT_REEXPORT, _TARGET_DIRECT, "pkg/settings.py"),
    (_INIT_ABSOLUTE, _TARGET_DIRECT, "pkg/settings.py"),
    (_INIT_REEXPORT, _TARGET_IMPORT_MOD, "pkg/settings.py"),
    (_INIT_REEXPORT, _TARGET_FROM_PKG_MOD, "pkg/settings.py"),
    (_INIT_REEXPORT, _TARGET_FROM_PKG, "pkg/settings.py"),
    (_INIT_REEXPORT, _TARGET_BODY, "pkg/settings.py"),
    (_INIT_REEXPORT, _TARGET_TYPE_CHECKING, "pkg/settings.py"),
    (_INIT_REEXPORT, _TARGET_TRY, "pkg/settings.py"),
    # the reviewer case: __init__ re-exports, api binds from the package
    ("from .settings import LIMIT\n", _TARGET_FROM_PKG, "pkg/settings.py"),
    # a constant rebound in __init__ itself
    ("LIMIT = 10\n", _TARGET_FROM_PKG, "pkg/__init__.py"),
], ids=[
    "direct", "absolute_init", "import_mod", "from_pkg_mod",
    "from_pkg_reexport", "body_import", "type_checking", "try_except",
    "reviewer_reexport", "init_constant",
])
def test_import_shapes_select_the_reader(tmp_path, init, test_src, edit_path):
    repo = _shape_repo(tmp_path / "repo", init, test_src)
    target = repo / edit_path
    target.write_text(target.read_text().replace("LIMIT = 10", "LIMIT = 111"))
    selected = select([edit_path], repo)
    assert selected != ALL
    assert "tests/test_target.py" in selected
    assert "tests/test_unrelated.py" not in selected


def test_a_submodule_import_reaches_the_parent_init(tmp_path):
    """`import pkg.settings` binds `pkg` too — editing `pkg/__init__.py`
    selects a test whose chain reaches it only through the parent edge."""
    repo = _shape_repo(
        tmp_path / "repo", "LIMIT = 10\n", _TARGET_IMPORT_MOD,
        api="import pkg.settings\nLIMIT = pkg.settings.LIMIT\n",
    )
    (repo / "pkg/__init__.py").write_text("LIMIT = 111\n")
    selected = select(["pkg/__init__.py"], repo)
    assert selected != ALL
    assert "tests/test_target.py" in selected


def test_a_test_importing_the_package_reaches_its_init(tmp_path):
    """Round-3 case: `import pkg.mod` binds `pkg` — editing pkg/__init__.py
    must select a test that only reads pkg.X through the parent."""
    repo = _shape_repo(
        tmp_path / "repo", "X = 10\n",
        "import pkg.mod\n\ndef test_target():\n    assert pkg.X == 10\n",
        api="import pkg\n",
    )
    (repo / "pkg/__init__.py").write_text("X = 111\n")
    selected = select(["pkg/__init__.py"], repo)
    assert selected != ALL
    assert "tests/test_target.py" in selected


_EXTRA_SHAPES = [
    # (init, api, test_src, edit_path)
    ("X = 10\n", "import pkg\n",
     "import pkg.mod\n\ndef t():\n    assert pkg.X == 10\n", "pkg/__init__.py"),
    ("X = 10\n", "Y = 1\n",
     "import pkg as p\nimport pkg.mod\n\ndef t():\n    assert p.X == 10\n",
     "pkg/__init__.py"),
    ("from .settings import LIMIT\n", "from pkg import LIMIT\n",
     "from pkg.api import LIMIT\n\ndef t():\n    assert LIMIT == 10\n",
     "pkg/settings.py"),
    ("from .settings import LIMIT\n", "from pkg import LIMIT\n",
     "from pkg import *\n\ndef t():\n    assert LIMIT == 10\n",
     "pkg/settings.py"),
    ("LIMIT = 10\n", "import pkg.settings\nLIMIT = pkg.settings.LIMIT\n",
     "from pkg.api import LIMIT\n\ndef t():\n    assert LIMIT == 10\n",
     "pkg/__init__.py"),
]


@pytest.mark.parametrize(("init", "api", "test_src", "edit_path"), _EXTRA_SHAPES,
                         ids=["alias_pkg", "import_as", "direct2", "star", "via_init_chain"])
def test_more_import_shapes_select_the_reader(
    tmp_path, init, api, test_src, edit_path,
):
    """Each shape the reviewers ran selects the reader — one resolver, one
    ancestor rule, no per-call-site patching."""
    repo = _shape_repo(tmp_path / "repo", init, test_src, api=api)
    target = repo / edit_path
    target.write_text(target.read_text().replace("= 10", "= 111"))
    selected = select([edit_path], repo)
    assert selected != ALL
    assert "tests/test_target.py" in selected


def test_a_file_the_graph_cannot_name_is_all(recorded):
    """A bare-root module (no package can import it) has unresolvable
    importers — ALL, never an empty subset."""
    (recorded / "helper.py").write_text("X = 1\n")
    assert select(["helper.py"], recorded) == ALL


def test_every_repo_package_root_resolves():
    """Every importable top-level package in THIS repo resolves in the one
    graph — a src/ or unknown layout would raise (ALL), never a subset."""
    root = Path(__file__).resolve().parents[2]
    graph = _import_graph(root)
    for top in ("nora", "evals", "scripts", "tests", "app", "deploy"):
        assert top in graph
    # `site/` is stdlib-shadowed — no interpreter can import it, so it is
    # correctly excluded rather than resolved to the wrong package
    assert "site" not in graph


def test_a_computed_dynamic_import_is_a_documented_blind_spot(tmp_path):
    """importlib.import_module() with a COMPUTED name carries no literal the
    scan can match and no static edge the graph can follow — selection does
    NOT cover it. This test pins the limitation; it does not pretend."""
    repo = _shape_repo(
        tmp_path / "repo", _INIT_REEXPORT,
        "import importlib\n"
        "LIMIT = importlib.import_module('pkg.' + 'settings').LIMIT\n"
        "def test_target():\n    assert LIMIT == 10\n",
    )
    (repo / "pkg/settings.py").write_text("LIMIT = 111\n")
    assert "tests/test_target.py" not in select(["pkg/settings.py"], repo)


def test_a_data_file_a_test_reads_selects_that_reader(recorded):
    selected = select(["docs/notes.md"], recorded)
    assert selected != ALL
    assert "tests/test_reader.py" in selected
    # control: a data file nothing reads selects nothing
    (recorded / "docs/orphan.md").write_text("# orphan\n")
    assert "tests/test_reader.py" not in select(["docs/orphan.md"], recorded)


def test_an_unread_path_selects_nothing(recorded):
    (recorded / "data").mkdir()
    (recorded / "data/blob.bin").write_bytes(b"\x00")
    assert select(["data/blob.bin"], recorded) == []


def test_a_py_change_nothing_depends_on_is_none_only_with_a_valid_record(recorded):
    assert select(["pkg/unused.py"], recorded) == []
    # the same diff without a usable record is ALL, never NONE
    (recorded / ".testmondata").write_bytes(b"junk")
    assert select(["pkg/unused.py"], recorded) == ALL


def test_a_missing_record_fails_closed_to_all(tmp_path):
    repo = _mini(tmp_path / "repo")
    _record_inputs(repo)
    usage = FixtureUsage()
    usage.conftests = conftest_hashes(repo)
    usage.tests = {
        path.relative_to(repo).as_posix(): (file_hash(path), set())
        for path in (repo / "tests").glob("test_*.py")
    }
    usage.write(repo / RECORD_NAME, dep_hash(repo))
    assert not (repo / ".testmondata").exists()
    assert select(["pkg/core.py"], repo) == ALL


def test_a_corrupt_record_fails_closed_to_all(recorded):
    (recorded / ".testmondata").write_bytes(b"not a database")
    assert select(["pkg/core.py"], recorded) == ALL


def test_an_environment_mismatched_record_fails_closed_to_all(recorded):
    """The record keys (packages, python_version); a record from another
    environment selects everything, which select() reports as ALL."""
    db = sqlite3.connect(recorded / ".testmondata")
    db.execute("UPDATE environment SET python_version='0.0.0'")
    db.commit()
    db.close()
    assert select(["pkg/core.py"], recorded) == ALL


def test_a_nora_data_file_stays_all_even_with_a_valid_record(recorded):
    (recorded / "nora").mkdir()
    (recorded / "nora/doctrine.md").write_text("# doctrine\n")
    assert select(["nora/doctrine.md"], recorded) == ALL


def test_a_test_in_a_namespace_subdir_is_all_not_silently_dropped(tmp_path):
    """Under a REGULAR tests package grimp drops a dir without __init__.py —
    the completeness guard turns a scanned module the resolver missed into
    ALL, never a silent []."""
    repo = _shape_repo(tmp_path / "repo", _INIT_REEXPORT, _TARGET_DIRECT)
    (repo / "tests/__init__.py").write_text("")  # tests is a real package
    (repo / "tests/sub").mkdir()
    (repo / "tests/sub/test_target.py").write_text(
        "from pkg.settings import LIMIT\n\ndef test_sub():\n    assert LIMIT == 10\n"
    )
    done = _pytest(repo, "--testmon")
    assert done.returncode == 0
    (repo / "pkg/settings.py").write_text("LIMIT = 111\n")
    assert select(["pkg/settings.py"], repo) == ALL
    # Reuse the same complete capture to isolate the graph's package boundary.
    (repo / "tests/sub/__init__.py").write_text("")
    selected = select(["pkg/settings.py"], repo)
    assert selected != ALL
    assert "tests/sub/test_target.py" in selected


def test_every_collectible_test_dir_is_a_package():
    """The real repo can never slide into namespace test dirs: every tests/
    dir holding a collectible test file has __init__.py, so the completeness
    guard does not turn every production edit into ALL."""
    root = Path(__file__).resolve().parents[2]
    offenders = [
        d for d in (root / "tests").rglob("*") if d.is_dir()
        and any(f.name.startswith("test_") and f.suffix == ".py"
                for f in d.glob("*.py"))
        and not (d / "__init__.py").is_file()
    ]
    assert offenders == []


def _record_inputs(repo: Path, version: str = "1.0.0") -> None:
    (repo / "pyproject.toml").write_text(f'[project]\nname = "synthetic"\nversion = "{version}"\n')
    (repo / "uv.lock").write_text(
        f'version = 1\n\n[[package]]\nname = "nora"\nversion = "{version}"\n'
    )


def test_merged_record_keeps_a_red_test_that_only_its_own_code_selects(tmp_path):
    from scripts import testmon_record

    repo = _mini(tmp_path / "repo")
    _record_inputs(repo)
    (repo / "tests/test_core.py").write_text(
        "from pkg.core import helper\n\ndef test_helper():\n    assert helper(1) == 0\n"
    )
    records = []
    red = ["tests/test_core.py"]
    rest = sorted(str(path.relative_to(repo)) for path in (repo / "tests").glob("test_*.py")
                  if str(path.relative_to(repo)) not in red)
    for index, (files, expected) in enumerate(((red, 1), (rest, 0))):
        done = _pytest(repo, "--testmon", *files)
        assert done.returncode == expected, done.stdout + done.stderr
        record = tmp_path / f"shard-{index}"
        (repo / testmon_record.DB_NAME).rename(record)
        records.append(record)

    merged = testmon_record.merge(repo, records)
    with sqlite3.connect(merged) as db:
        nodes = dict(db.execute("SELECT test_name, failed FROM test_execution"))
    assert len(nodes) == 7
    assert nodes["tests/test_core.py::test_helper"] == 1
    assert nodes["tests/test_settings.py::test_limit"] == 0
    (repo / "pkg/settings.py").write_text("LIMIT = 11\n")
    selected = select(["pkg/settings.py"], repo)
    assert "tests/test_settings.py" in selected
    assert not {"tests/test_core.py", "tests/test_unrelated.py"} & set(selected)
    (repo / "pkg/core.py").write_text("def helper(x):\n    return x + 2\n")
    assert "tests/test_core.py" in select(["pkg/core.py"], repo)


@pytest.mark.parametrize("changed_input", [None, "uv.lock", "pyproject.toml", "python"])
def test_fetched_record_only_rewrites_the_environment_for_matching_inputs(
    recorded, monkeypatch, changed_input,
):
    from scripts import testmon_record

    _record_inputs(recorded)
    db_path = recorded / testmon_record.DB_NAME
    version = testmon_record.platform.python_version()
    major, minor, patch = map(int, version.split("."))
    remote_version = f"{major}.{minor}.{patch + 1}"
    with monkeypatch.context() as producer:
        producer.setattr(testmon_record.platform, "python_version", lambda: remote_version)
        remote_hash = testmon_record.dep_hash(recorded)
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("UPDATE environment SET python_version = ?", (remote_version,))
        db.execute("INSERT INTO metadata VALUES ('nora:dep_hash', ?)", (remote_hash,))
    data = db_path.read_bytes()
    db_path.unlink()
    if changed_input == "python":
        different_minor = f"{major}.{minor + 1}.0"
        monkeypatch.setattr(testmon_record.platform, "python_version", lambda: different_minor)
    elif changed_input:
        with (recorded / changed_input).open("a") as source:
            source.write("\n[changed]\ninput = 1\n")
    local_hash = testmon_record.dep_hash(recorded)
    assert (local_hash == remote_hash) is (changed_input is None)
    installed = testmon_record._install(recorded, data, local_hash, "0" * 40)
    (recorded / "pkg/settings.py").write_text("LIMIT = 11\n")
    if changed_input:
        assert installed is None
        assert select(["pkg/settings.py"], recorded) == ALL
        db_path.write_bytes(data)  # An existing cache must also fail closed.
        assert select(["pkg/settings.py"], recorded) == ALL
    else:
        assert installed == db_path
        with sqlite3.connect(db_path) as db:
            assert db.execute("SELECT python_version FROM environment").fetchone() == (version,)
        selected = select(["pkg/settings.py"], recorded)
        assert selected != ALL
        assert "tests/test_settings.py" in selected
        assert "tests/test_unrelated.py" not in selected


def test_a_record_made_before_a_release_commit_still_selects_after_it(recorded):
    from scripts import ci_plan, testmon_record

    def git(*args: str) -> str:
        return subprocess.run(  # noqa: S603 - fixed git argv, generated repo
            ["git", *args], cwd=recorded, check=True, capture_output=True, text=True,
        ).stdout.strip()

    git("init", "-q")
    git("add", "pyproject.toml", "uv.lock")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "recorded")
    recorded_at = git("rev-parse", "HEAD")
    key = dep_hash(recorded)
    names = testmon_record.artifact_name(recorded), testmon_record.fixture_artifact_name(recorded)
    db_path = recorded / testmon_record.DB_NAME
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("INSERT INTO metadata VALUES ('nora:dep_hash', ?)", (key,))
    data = db_path.read_bytes()
    db_path.unlink()

    _record_inputs(recorded, "1.0.1")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "release")
    assert ci_plan._release_diff(recorded, recorded_at, git("rev-parse", "HEAD"))
    released = dep_hash(recorded)
    assert (testmon_record.artifact_name(recorded),
            testmon_record.fixture_artifact_name(recorded)) == names
    assert testmon_record._install(recorded, data, released, "0" * 40) == db_path
    assert FixtureUsage.read(recorded / RECORD_NAME, released).tests
    (recorded / "pkg/settings.py").write_text("LIMIT = 11\n")
    selected = select(["pkg/settings.py"], recorded)
    assert selected != ALL
    assert "tests/test_settings.py" in selected
    assert "tests/test_unrelated.py" not in selected
