"""The selector's static rules on small, generated source trees."""

import json
import os
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

import pytest

from scripts import affected_tests as selector
from scripts.fixture_record import RECORD_NAME, FixtureUsage, conftest_hashes, file_hash
from scripts.testmon_record import RepoReads, dep_hash
from tests.unit.test_fixture_record import ROOT, run_mini_record

_SOURCE = "nora/source.py"
_PURE = "tests/test_pure.py"
_CONSUMER = "tests/scoped/test_consumer.py"
_PEER = "tests/scoped/test_peer.py"
_EMPTY = "def test_it(): pass\n"
_MIGRATION = "nora/infra/sql/migrations/versions/0123_change.py"
_SCOPED = "tests/scoped/conftest.py"
_RESOURCE = (_SCOPED, "resource", "resource")
_DATABASE = ("tests/conftest.py", "_pg_container", "_pg_container")


def _repo(root: Path, files: dict[str, str]) -> Path:
    for path, source in {
        "pyproject.toml": "",
        "uv.lock": "",
        "nora/__init__.py": "",
        _SOURCE: "VALUE = 1\n",
        "tests/__init__.py": "",
        "tests/scoped/__init__.py": "",
        _PURE: _EMPTY,
        **files,
    }.items():
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(dedent(source), encoding="utf-8")
    return root


def _record(monkeypatch, repo: Path, *files: str, uses=None, executed=None,
            unseen=()) -> FixtureUsage:
    monkeypatch.setattr(selector, "_testmon_targets", lambda repo: set(files))
    usage = FixtureUsage()
    usage.conftests = conftest_hashes(repo)
    usage.tests = {
        path.relative_to(repo).as_posix(): (file_hash(path), set())
        for path in (repo / "tests").rglob("test_*.py")
        if path.relative_to(repo).as_posix() not in unseen
    }
    for identity, consumers in (uses or {}).items():
        usage.fixtures[identity] = (
            file_hash(repo / identity[0]),
            {path: file_hash(repo / path) for path in (executed or {}).get(identity, ())},
        )
        for test in consumers:
            if test in usage.tests:
                usage.tests[test][1].add(identity)
    usage.write(repo / RECORD_NAME, dep_hash(repo))
    return usage


def builders_repo(tmp_path: Path) -> Path:
    root = Path(__file__).resolve().parents[2]
    repo = _repo(tmp_path, {
        path: (root / path).read_text()
        for path in ("tests/test_config.py", "tests/test_whereis.py", "tests/builders.py")
    } | {"tests/test_fixture_consumer.py": _EMPTY})
    usage = FixtureUsage()
    usage.tests = {
        path.relative_to(repo).as_posix(): (file_hash(path), set())
        for path in (repo / "tests").glob("test_*.py")
    }
    fixture = ("tests/builders.py", "recorded_builder", "recorded_builder")
    usage.tests["tests/test_fixture_consumer.py"][1].add(fixture)
    usage.fixtures[fixture] = file_hash(repo / "tests/builders.py"), {}
    usage.write(repo / RECORD_NAME, dep_hash(repo))
    return repo


def _assert_selected(selected: list[str] | str, record_property, *paths: str) -> None:
    record_property("master_or_candidate_selection", json.dumps(selected))
    assert selected == selector.ALL or set(paths) <= set(selected), selected


@pytest.mark.parametrize("changed", [_SOURCE, "tests/builders.py", "tests/scoped/helper.py"])
def test_helpers_select_their_transitive_collectible_importers(tmp_path, monkeypatch, changed):
    repo = _repo(tmp_path, {
        "tests/builders.py": "from nora.source import VALUE",
        "tests/scoped/helper.py": "from tests.builders import VALUE",
        _CONSUMER: "from .helper import VALUE\n" + _EMPTY,
        _PEER: (
            ("from tests.builders import VALUE\n" if changed != "tests/scoped/helper.py" else "")
            + _EMPTY
        ),
    })
    _record(monkeypatch, repo)
    expected = [_CONSUMER] if changed == "tests/scoped/helper.py" else [_CONSUMER, _PEER]
    assert selector.select([changed], repo) == expected


@pytest.mark.parametrize(("consumer", "extra_fixtures", "autouse", "expected"), [
    ("def test_it(resource): pass", "", False, [_CONSUMER]),
    (_EMPTY, "", True, [_CONSUMER, _PEER]),
    (
        "def test_it(wrapper): pass",
        "@pytest.fixture\ndef wrapper(resource): pass",
        False,
        [_CONSUMER],
    ),
    ('pytestmark = pytest.mark.usefixtures("resource")\n' + _EMPTY, "", False, [_CONSUMER]),
    ('def test_it(request): request.getfixturevalue("resource")', "", False, [_CONSUMER]),
    (
        'def test_it(request, fixture_name): request.getfixturevalue(fixture_name)',
        '@pytest.fixture\ndef fixture_name(): return "resource"',
        False,
        [_CONSUMER, _PEER],
    ),
], ids=["session", "autouse", "chain", "usefixtures", "literal", "computed"])
def test_fixture_dependencies_select_their_consumers(
    tmp_path, monkeypatch, consumer, extra_fixtures, autouse, expected,
):
    repo = _repo(tmp_path, {
        "tests/scoped/conftest.py": (
            "import pytest\nfrom nora.source import VALUE\n"
            f"@pytest.fixture(scope='session', autouse={autouse})\n"
            "def resource(): return VALUE\n" + extra_fixtures
        ),
        _CONSUMER: "import pytest\n" + consumer,
        _PEER: _EMPTY,
    })
    _record(monkeypatch, repo, uses={_RESOURCE: expected}, executed={_RESOURCE: [_SOURCE]})
    assert selector.select([_SOURCE], repo) == expected


def test_session_fixture_adds_consumers_missing_from_the_execution_record(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {
        "tests/scoped/conftest.py": """
            import pytest
            @pytest.fixture(scope="session")
            def resource():
                from nora.source import VALUE
                return VALUE
        """,
        _CONSUMER: "def test_it(resource): pass",
        _PEER: "def test_it(resource): pass",
    })
    _record(monkeypatch, repo, _CONSUMER,
            uses={_RESOURCE: [_CONSUMER, _PEER]}, executed={_RESOURCE: [_SOURCE]})
    assert selector.select([_SOURCE], repo) == [_CONSUMER, _PEER]


@pytest.mark.parametrize("use", [
    "def pytest_collection_modifyitems(items): return VALUE",
    "@pytest.fixture(params=[VALUE])\ndef resource(request): return request.param",
    "SETTING = VALUE",
], ids=["hook", "parametrization", "constant"])
def test_conftest_use_outside_fixture_bodies_selects_its_directory(tmp_path, monkeypatch, use):
    repo = _repo(tmp_path, {
        "tests/scoped/conftest.py": "import pytest\nfrom nora.source import VALUE\n" + use,
        _CONSUMER: _EMPTY,
        _PEER: _EMPTY,
    })
    _record(monkeypatch, repo)
    assert selector.select([_SOURCE], repo) == [_CONSUMER, _PEER]


def test_migrations_select_the_postgres_fixture_closure(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {
        _MIGRATION: "revision = '0123'",
        "tests/conftest.py": """
            import pytest
            @pytest.fixture
            def _pg_container(): pass
            @pytest.fixture
            def pg_admin(_pg_container): pass
            @pytest.fixture
            def pg_template(pg_admin): pass
            @pytest.fixture
            def pg_url(pg_template): pass
        """,
        "tests/scoped/conftest.py": """
            from pytest import fixture
            @fixture
            def leased_db(pg_url): pass
        """,
        _CONSUMER: "def test_it(pg_template): pass",
        _PEER: "def test_it(leased_db): pass",
        "tests/db_helpers.py": """
            import pytest
            @pytest.fixture
            def database(pg_admin): pass
        """,
        "tests/test_imported_fixture.py": (
            "from tests.db_helpers import database as local_db\n"
            "def test_it(local_db): pass"
        ),
        "tests/test_admin.py": "def test_it(pg_admin): pass",
        "tests/test_url.py": "def test_it(pg_url): pass",
    })
    consumers = [_CONSUMER, _PEER, "tests/test_admin.py",
                 "tests/test_imported_fixture.py", "tests/test_url.py"]
    _record(monkeypatch, repo, uses={_DATABASE: consumers})
    assert selector.select([_MIGRATION], repo) == consumers


@pytest.mark.parametrize("path", [
    "uv.lock", "pyproject.toml", ".python-version", "Makefile", "Dockerfile",
    "deploy/site/Dockerfile", "deploy/komodo/Periphery.Dockerfile", "deploy/infra/Dockerfile.ci",
    "docker-compose.yml", "alembic.ini", ".github/workflows/ci.yml",
    ".githooks/pre-commit", "tests/scoped/conftest.py", "nora/resources.json",
    ".claude/skills/redirect",
])
def test_environment_runtime_data_and_noncanonical_skill_links_select_all(tmp_path, path):
    repo = _repo(tmp_path, {_CONSUMER: _EMPTY})
    assert selector.select([_CONSUMER], repo) == ["tests/architecture", _CONSUMER]
    assert selector.select([_CONSUMER, path], repo) == selector.ALL


@pytest.mark.parametrize("renamed", [False, True])
def test_deleted_or_renamed_test_selects_all(tmp_path, renamed):
    repo = _repo(tmp_path, {_CONSUMER: _EMPTY})
    assert selector.select([_CONSUMER], repo) == ["tests/architecture", _CONSUMER]
    deleted = "tests/scoped/test_deleted.py"
    changed = [_CONSUMER, deleted] if renamed else [deleted]
    assert selector.select(changed, repo) == selector.ALL


def test_missing_or_mismatched_record_selects_all(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {_CONSUMER: "from nora.source import VALUE\n" + _EMPTY})
    assert selector.select([_SOURCE], repo) == selector.ALL
    # A mismatched testmon environment asks for all available tests.
    _record(monkeypatch, repo, _CONSUMER, _PURE)
    assert selector.select([_SOURCE], repo) == selector.ALL
    _record(monkeypatch, repo)
    assert selector.select([_SOURCE], repo) == [_CONSUMER]


def test_a_recorded_program_argument_selects_its_starter(tmp_path, monkeypatch):
    path = "tests/fixtures/input.mp4"
    repo = _repo(tmp_path, {path: "", _CONSUMER: _EMPTY})
    usage = _record(monkeypatch, repo)
    usage.reads[_CONSUMER] = RepoReads(opened={path})
    usage.write(repo / RECORD_NAME, dep_hash(repo))
    assert selector.select([path], repo) == [_CONSUMER]
    assert selector.select([_SOURCE], repo) == []


def test_selector_error_selects_all(tmp_path):
    repo = _repo(tmp_path, {_CONSUMER: "def malformed(\n"})
    assert selector.select([_CONSUMER], repo) == selector.ALL
    (repo / _CONSUMER).write_text(_EMPTY, encoding="utf-8")
    assert selector.select([_CONSUMER], repo) == ["tests/architecture", _CONSUMER]


@pytest.mark.parametrize("extension", ["toml", "json"])
def test_test_data_selects_its_readers_and_their_consumers(tmp_path, extension):
    data = f"tests/fixtures/values.{extension}"
    repo = _repo(tmp_path, {
        data: "{}",
        "tests/builders.py": f"def read(): return open({data!r}).read()",
        _CONSUMER: "from tests.builders import read\ndef test_it(): read()",
        _PEER: f"def test_it(): open({data!r}).read()",
    })
    assert selector.select([data], repo) == [_CONSUMER, _PEER]


def test_a_document_and_its_test_reader_narrow_independently(tmp_path):
    document = "docs/example.md"
    repo = _repo(tmp_path, {
        document: "# Example",
        _CONSUMER: f"def test_it(): open({document!r}).read()",
    })
    assert selector.select([document], repo) == [
        "tests/architecture/test_doc_references_resolve.py", _CONSUMER,
    ]
    assert selector.select([_CONSUMER], repo) == ["tests/architecture", _CONSUMER]


@pytest.mark.parametrize(("consumer", "expected"), [
    (
        "from tests.scoped.conftest import resource as shared\ndef test_it(shared): pass",
        [_CONSUMER, "tests/test_importer.py"],
    ),
    (
        "def test_it():\n    from tests.scoped.conftest import resource\n    resource()",
        [_CONSUMER, "tests/test_importer.py"],
    ),
], ids=["module-import", "function-import"])
def test_importing_a_conftest_fixture_keeps_its_body_dependencies(
    tmp_path, monkeypatch, consumer, expected,
):
    repo = _repo(tmp_path, {
        "tests/scoped/conftest.py": """
            import pytest
            @pytest.fixture
            def resource():
                from nora.source import VALUE
                return VALUE
        """,
        _CONSUMER: "def test_it(resource): pass",
        "tests/test_importer.py": consumer,
    })
    _record(monkeypatch, repo, uses={_RESOURCE: [_CONSUMER]}, executed={_RESOURCE: [_SOURCE]})
    assert selector.select([_SOURCE], repo) == expected


@pytest.mark.parametrize("argument", ["NAMES[0]", "*NAMES"], ids=["expression", "starred"])
@pytest.mark.parametrize("recorded", [True, False], ids=["recorded", "unseen"])
def test_computed_usefixtures_selects_its_consumer(
    tmp_path, monkeypatch, argument, recorded, record_property,
):
    repo = _repo(tmp_path, {
        "tests/scoped/conftest.py": """
            import pytest
            @pytest.fixture
            def resource():
                from nora.source import VALUE
                return VALUE
        """,
        _CONSUMER: f'import pytest\nNAMES = ["resource"]\n'
        f'pytestmark = pytest.mark.usefixtures({argument})\n' + _EMPTY,
        _PEER: _EMPTY,
    })
    if recorded:
        _capture_usage(repo)
    else:
        _record(monkeypatch, repo, unseen=[_CONSUMER])
    monkeypatch.setattr(selector, "_testmon_targets", lambda repo: set())
    selected = selector.select([_SOURCE], repo)
    _assert_selected(selected, record_property, _CONSUMER)


@pytest.mark.parametrize("recorded", [True, False], ids=["recorded", "unseen"])
def test_a_request_in_a_nested_helper_selects_its_database_consumer(
    tmp_path, monkeypatch, recorded, record_property,
):
    repo = _repo(tmp_path, {
        _MIGRATION: "revision = '0123'",
        "tests/conftest.py": """
            import pytest
            @pytest.fixture
            def _pg_container(): pass
            @pytest.fixture
            def pg_template(_pg_container): pass
        """,
        "tests/scoped/fixtures.py": """
            def open_database(request):
                return request.getfixturevalue("pg_template")
        """,
        "tests/scoped/helper.py": "from .fixtures import open_database",
        _CONSUMER: (
            "from .helper import open_database\ndef test_it(request): open_database(request)"
        ),
        _PEER: _EMPTY,
    })
    if recorded:
        _capture_usage(repo)
    else:
        _record(monkeypatch, repo, unseen=[_CONSUMER])
    monkeypatch.setattr(selector, "_testmon_targets", lambda repo: set())
    selected = selector.select([_MIGRATION], repo)
    _assert_selected(selected, record_property, _CONSUMER)


@pytest.mark.parametrize("recorded", [True, False], ids=["recorded", "unseen"])
def test_a_literal_fixture_request_in_a_hook_selects_its_scope(
    tmp_path, monkeypatch, recorded, record_property,
):
    repo = _repo(tmp_path, {
        "tests/scoped/conftest.py": """
            import pytest
            @pytest.fixture
            def resource():
                from nora.source import VALUE
                return VALUE

            def pytest_runtest_call(item):
                item._request.getfixturevalue("resource")
        """,
        _CONSUMER: _EMPTY,
        _PEER: _EMPTY,
    })
    if recorded:
        _capture_usage(repo)
    else:
        _record(monkeypatch, repo, unseen=[_CONSUMER, _PEER])
    monkeypatch.setattr(selector, "_testmon_targets", lambda repo: set())
    selected = selector.select([_SOURCE], repo)
    _assert_selected(selected, record_property, _CONSUMER, _PEER)


def test_a_migration_selects_its_directory_readers(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {
        _MIGRATION: "revision = '0123'",
        "tests/architecture/__init__.py": "",
        "tests/architecture/test_scan_migrations.py": """
            import ast
            from pathlib import Path
            VERSIONS = Path.cwd() / "nora" / "infra" / "sql" / "migrations" / "versions"
            def test_revisions():
                for file in VERSIONS.glob("*.py"):
                    ast.parse(file.read_text())
        """,
        "tests/architecture/test_scan_other_python.py": """
            import ast
            from pathlib import Path
            def test_sources():
                for file in Path("scripts").glob("*.py"):
                    ast.parse(file.read_text())
        """,
    })
    _record(monkeypatch, repo)
    assert selector.select([_MIGRATION], repo) == ["tests/architecture/test_scan_migrations.py"]


@pytest.mark.parametrize("consumer", [
    _EMPTY + "import nora.subject.obtain\n",
    'import importlib\ndef test_it(): importlib.import_module("nora.subject.obtain")\n',
], ids=["static", "literal-importlib"])
def test_hook_dependency_selects_only_watched_module_consumers(tmp_path, monkeypatch, consumer):
    repo = _repo(tmp_path, {
        "tests/conftest.py": "import tests.isolation_hooks\n",
        "tests/isolation_hooks.py": 'HOOKS = {"nora.subject.obtain": ("evals.subject_config",)}',
        "nora/subject/__init__.py": "",
        "nora/subject/obtain.py": "",
        "evals/subject_config.py": "",
        _CONSUMER: consumer,
    })
    _record(monkeypatch, repo)
    assert selector.select(["evals/subject_config.py"], repo) == [_CONSUMER]


def test_hook_dependencies_follow_chained_hooks(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {
        "tests/isolation_hooks.py": (
            'HOOKS = {"nora.first": ("nora.second",), "nora.second": ("nora.source",)}'
        ),
        "nora/first.py": "",
        "nora/second.py": "",
        _CONSUMER: "import nora.first\n" + _EMPTY,
    })
    _record(monkeypatch, repo)
    assert selector.select([_SOURCE], repo) == [_CONSUMER]


def test_nonliteral_hook_dependencies_select_all(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {"tests/isolation_hooks.py": 'HOOKS = {"nora.source": dependencies}'})
    _record(monkeypatch, repo)
    assert selector.select([_SOURCE], repo) == selector.ALL


def test_hook_declaration_is_not_a_read_of_the_watched_module(tmp_path, monkeypatch):
    changed = "nora/subject/obtain.py"
    repo = _repo(tmp_path, {
        "tests/conftest.py": "import tests.isolation_hooks\n",
        "tests/isolation_hooks.py": 'HOOKS = {"nora.subject.obtain": ("evals.subject_config",)}',
        "nora/subject/__init__.py": "",
        "evals/subject_config.py": "",
        changed: "",
        _CONSUMER: "import nora.subject.obtain\n" + _EMPTY,
    })
    _record(monkeypatch, repo)
    assert selector.select([changed], repo) == [_CONSUMER]


@pytest.mark.parametrize("condition", ["missing", "mismatched", "corrupt"])
def test_a_helper_needs_a_valid_fixture_inventory(tmp_path, monkeypatch, condition):
    helper = "tests/scoped/helper.py"
    repo = _repo(tmp_path, {
        helper: "VALUE = 1",
        _CONSUMER: "from .helper import VALUE\n" + _EMPTY,
    })
    usage = _record(monkeypatch, repo)
    assert selector.select([helper], repo) == [_CONSUMER]
    record = repo / RECORD_NAME
    if condition == "missing":
        record.unlink()
    elif condition == "mismatched":
        usage.write(record, "wrong-key")
    else:
        record.write_bytes(b"bad JSON")
    assert selector.select([helper], repo) == selector.ALL


@pytest.mark.parametrize("change", ["add", "remove", "edit"])
def test_a_stale_conftest_inventory_selects_all(tmp_path, monkeypatch, change):
    repo = _repo(tmp_path, {_SCOPED: "", _CONSUMER: "import nora.source\n" + _EMPTY})
    _record(monkeypatch, repo)
    assert selector.select([_SOURCE], repo) == [_CONSUMER]
    if change == "add":
        (repo / "tests/conftest.py").touch()
    elif change == "remove":
        (repo / _SCOPED).unlink()
    else:
        (repo / _SCOPED).write_text("# edit")
    assert selector.select([_SOURCE], repo) == selector.ALL


@pytest.mark.parametrize("change", ["unseen", "edited", "broken"])
def test_a_source_change_rechecks_unseen_or_changed_tests_and_importers(
    tmp_path, monkeypatch, change,
):
    importer = "tests/test_importing_consumer.py"
    repo = _repo(tmp_path, {
        _CONSUMER: _EMPTY,
        importer: "from tests.scoped.test_consumer import test_it\n" + _EMPTY,
    })
    _record(monkeypatch, repo, unseen=[_CONSUMER] if change == "unseen" else [])
    if change != "unseen":
        (repo / _CONSUMER).write_text("# edited\n" + (_EMPTY if change == "edited" else "def ?"))
    expected = selector.ALL if change == "broken" else [_CONSUMER, importer]
    assert selector.select([_SOURCE], repo) == expected


@pytest.mark.parametrize("change", ["source", "definition", "execution", "removed", "invalid"])
def test_fixture_consumers_follow_helper_definitions_execution_and_staleness(
    tmp_path, monkeypatch, change,
):
    helper = "tests/scoped/helper.py"
    execution = "tests/scoped/setup_work.py"
    identity = (helper, "resource", "resource")
    repo = _repo(tmp_path, {
        helper: "VALUE = 1",
        execution: "VALUE = 2",
        _CONSUMER: _EMPTY,
        _PEER: "from .helper import VALUE\n" + _EMPTY,
    })
    _record(monkeypatch, repo, uses={identity: [_CONSUMER]}, executed={identity: [execution]})
    assert selector.select([_SOURCE], repo) == []
    if change == "definition":
        (repo / helper).write_text("VALUE = 3")
        assert selector.select([helper], repo) == [_CONSUMER, _PEER]
        assert selector.select([_SOURCE], repo) == selector.ALL
    elif change == "removed":
        (repo / helper).unlink()
        assert selector.select([_SOURCE], repo) == selector.ALL
    elif change == "invalid":
        (repo / helper).write_text("def ?")
        assert selector.select([helper], repo) == selector.ALL
    else:
        (repo / execution).write_text("VALUE = 3")
        assert selector.select([execution if change == "execution" else _SOURCE], repo) == [
            _CONSUMER,
        ]


def test_stale_collectible_fixture_owner_reaches_its_consumers_and_importers(tmp_path, monkeypatch):
    owner = "tests/test_owner.py"
    importer = "tests/test_owner_importer.py"
    identity = (owner, "resource", "resource")
    repo = _repo(tmp_path, {
        owner: _EMPTY, importer: "import tests.test_owner\n" + _EMPTY, _CONSUMER: _EMPTY,
    })
    _record(monkeypatch, repo, uses={identity: [_CONSUMER]})
    assert selector.select([_SOURCE], repo) == []
    (repo / owner).write_text(_EMPTY + "# updated fixture definition")
    assert selector.select([_SOURCE], repo) == [_CONSUMER, owner, importer]


def _capture_usage(repo: Path) -> None:
    done = subprocess.run(  # noqa: S603 — this interpreter and generated repo
        [sys.executable, "-m", "pytest", "-q", "-p", "scripts.fixture_record",
         f"--fixture-usage-output={repo / RECORD_NAME}", "tests"],
        cwd=repo,
        env={**os.environ, "PYTHONPATH": str(ROOT), "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
        capture_output=True, text=True, timeout=20, check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.parametrize(("binding", "origin"), [
    ("import tests.catalog.conftest as catalog\nresource = catalog.resource\n", "module"),
    ("from tests.catalog import conftest\nresource = conftest.resource\n", "package-module"),
    ("from tests.catalog.conftest import *\n", "star"),
    ("import tests.catalog.conftest as catalog\nresource = catalog.resource\n", "computed"),
], ids=["module", "package-module", "star", "computed"])
@pytest.mark.parametrize("via", ["test", "helper", "conftest"])
@pytest.mark.parametrize("recorded", [True, False], ids=["recorded", "unseen"])
def test_an_opaque_conftest_import_selects_the_fixture_consumer(
    tmp_path, monkeypatch, binding, origin, via, recorded, record_property,
):
    fixture = "tests/catalog/conftest.py"
    body = "def test_it(resource): assert resource == 7\n"
    if origin == "computed":
        body = 'def test_it(request): assert request.getfixturevalue("re" + "source") == 7\n'
    files = {
        "tests/catalog/__init__.py": "",
        fixture: """
            import pytest

            @pytest.fixture
            def resource():
                from nora.source import make_value
                return make_value()
        """,
        _SOURCE: "def make_value(): return 7\n",
        _PEER: _EMPTY,
    }
    if via == "conftest":
        files[_SCOPED] = binding
    elif via == "helper":
        files["tests/scoped/helper.py"] = binding
        body = "from .helper import resource\n" + body
    else:
        body = binding + body
    files[_CONSUMER] = body if recorded else _EMPTY
    repo = _repo(tmp_path, files)
    if recorded:
        _capture_usage(repo)
    else:
        _record(monkeypatch, repo, unseen=[_CONSUMER])
        (repo / _CONSUMER).write_text(body)
    monkeypatch.setattr(selector, "_testmon_targets", lambda repo: set())
    selected = selector.select([_SOURCE], repo)
    _assert_selected(selected, record_property, _CONSUMER)


_REEXPORTS = [
    ("star", "from tests.db_helpers import *",
     "from tests.reexport import pg_template", "pg_template"),
    ("attribute", "import tests.db_helpers as helpers\npg_template = helpers.pg_template",
     "from tests.reexport import pg_template", "pg_template"),
    ("alias", "from tests.db_helpers import pg_template\ndatabase = pg_template",
     "from tests.reexport import database", "database"),
    ("module", "import tests.db_helpers as helpers",
     "from tests.reexport import helpers\ndatabase = helpers.pg_template", "database"),
    ("assignment", "",
     "from tests.conftest import pg_template\ndatabase = pg_template", "database"),
    ("if", "", "if True:\n    from tests.conftest import pg_template as database", "database"),
    ("try", "", "try:\n    from tests.conftest import pg_template as database\n"
     "except ImportError:\n    raise", "database"),
    ("compound", "", "from tests.conftest import pg_template\ndatabase, _ = pg_template, None",
     "database"),
    ("getattr", "", "from tests import db_helpers\ndatabase = getattr(db_helpers, 'pg_template')",
     "database"),
    ("rebound", "", "import pytest\nfrom tests.conftest import pg_template\n"
     "@pytest.fixture\ndef database(): return False\ndatabase = pg_template", "database"),
]


@pytest.mark.parametrize(("reexport", "importing", "fixture"), [
    pytest.param(reexport, importing, fixture, id=label)
    for label, reexport, importing, fixture in _REEXPORTS
])
@pytest.mark.parametrize("recorded", [True, False], ids=["recorded", "edited"])
def test_fixture_reexports_select_their_migration_consumer(
    tmp_path, monkeypatch, reexport, importing, fixture, recorded, record_property,
):
    consumer = f"{importing}\n\ndef test_it({fixture}): assert {fixture} == 'database'\n"
    repo = _repo(tmp_path, {
        _MIGRATION: "revision = '0123'",
        "tests/conftest.py": """
            import pytest
            @pytest.fixture
            def _pg_container(): return "database"
            @pytest.fixture
            def pg_template(_pg_container): return _pg_container
        """,
        "tests/db_helpers.py": "from tests.conftest import pg_template\n",
        "tests/reexport.py": reexport,
        _CONSUMER: consumer if recorded else _EMPTY,
        _PEER: _EMPTY,
    })
    if recorded:
        _capture_usage(repo)
    else:
        _record(monkeypatch, repo)
        (repo / _CONSUMER).write_text(consumer)
    monkeypatch.setattr(selector, "_testmon_targets", lambda repo: set())
    selected = selector.select([_MIGRATION], repo)
    _assert_selected(selected, record_property, _CONSUMER)


@pytest.mark.parametrize("added", [True, False], ids=["added", "edited"])
@pytest.mark.parametrize("recorded", [True, False], ids=["recorded", "unseen"])
def test_collective_identity_is_selected_when_a_migration_changes(
    tmp_path, monkeypatch, added, recorded, record_property,
):
    root = Path(__file__).resolve().parents[2]
    path = "tests/integration/test_managed_collective_identity.py"
    source = (root / path).read_text()
    assert "social = _sql_social" in source
    repo = _repo(tmp_path, {
        "tests/integration/__init__.py": "",
        "tests/conftest.py": (root / "tests/conftest.py").read_text(),
        "tests/integration/test_character_social.py": (
            root / "tests/integration/test_character_social.py"
        ).read_text(),
        path: source,
        **({} if added else {_MIGRATION: "revision = '0123'"}),
    })
    _record(monkeypatch, repo, uses={_DATABASE: [path]}, unseen=[] if recorded else [path])
    if added:
        (repo / _MIGRATION).parent.mkdir(parents=True)
    (repo / _MIGRATION).write_text("revision = 'changed'")
    selected = selector.select([_MIGRATION], repo)
    _assert_selected(selected, record_property, path)


def test_unattributed_repo_read_forces_all(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {
        _CONSUMER: _EMPTY,
        "conftest.py": """
            from pathlib import Path
            from threading import Thread

            def pytest_sessionstart():
                worker = Thread(target=(Path("nora") / "source.py").read_text)
                worker.start()
                worker.join()
        """,
    })
    run_mini_record(repo)
    monkeypatch.setattr(selector, "_testmon_targets", lambda repo: set())
    assert selector.select([_SOURCE], repo) == selector.ALL


@pytest.mark.parametrize(("operation", "path", "reader", "wanted"), [
    ("add", "nora/a/new.py", "nora/a", _CONSUMER),
    ("add", "nora/a/new/deep/file.py", "nora/a", _CONSUMER),
    ("edit", "nora/a/b.py", "nora/a", _CONSUMER),
    ("edit", "nora/a/b.py", "open", _CONSUMER),
    ("add", "nora/a/new.py", "process", _CONSUMER),
    ("edit", "nora/a/b.py", "tmp", _PEER),
    ("delete", "nora/a/b.py", "nora/a", _CONSUMER),
    ("remove-tree", "nora/a/deep/file.py", "nora/a", _CONSUMER),
    ("edit", "nora/a/b.py", "nora", _PEER),
    ("edit", "nora/a/b.py", ".", _PEER),
    ("add", "new.data", ".", _CONSUMER),
    ("delete", "old.data", ".", _CONSUMER),
    ("edit", "old.data", ".", _CONSUMER),
    ("rename", "nora/a/deep/file.py", "nora/a", _CONSUMER),
], ids=["added-child", "new-subpackage", "parent-metadata", "opened-file", "repo-wide",
        "temp-only", "deleted-module", "removed-subpackage", "no-grandparent",
        "no-root-for-nested-edit", "root-add", "root-delete", "root-edit", "rename"])
def test_recorded_reads_select_only_affected_tests(
    tmp_path, monkeypatch, operation, path, reader, wanted,
):
    # Encode the dynamically resolved paths as pieces to bypass the static reader.
    listing = '''
        import os
        import subprocess
        from pathlib import Path
        def test_reader(tmp_path):
            path = Path("".join(map(chr, {codes!r})))
            {body}
    '''
    def source(kind):
        target, body = {
            "open": ("nora/a/b.py", "assert path.read_bytes() == b''"),
            "process": (".", 'subprocess.run(["git", "ls-files"], cwd=Path.cwd(), check=True)'),
            "tmp": (".", 'assert list(tmp_path.iterdir()) == []'),
        }.get(kind, (kind, "for entry in os.scandir(path): entry.stat()"))
        return listing.format(codes=list(map(ord, target)), body=body)

    repo = _repo(tmp_path, {
        "nora/a/__init__.py": "", "nora/a/b.py": "",
        "nora/a/deep/file.py": "", "old.data": "original",
        ".gitignore": ".fixture-usage.json\n__pycache__/\n.pytest_cache/\n",
        _CONSUMER: source(reader),
        _PEER: source("nora/a") if wanted == _PEER else _EMPTY,
    })

    def git(*args):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)  # noqa: S603

    git("init", "-q")
    git("add", ".")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-qm", "initial")
    run_mini_record(repo)
    target = repo / path
    if operation == "rename":
        destination = repo / "nora/renamed"
        destination.mkdir()
        (destination / "__init__.py").touch()
        target.rename(destination / "file.py")
    elif operation in {"delete", "remove-tree"}:
        target.unlink()
    else:
        for directory in reversed(target.parents):
            if directory.is_relative_to(repo) and not directory.is_dir():
                directory.mkdir()
                (directory / "__init__.py").touch()
        target.write_text("VALUE = 2")
    monkeypatch.setattr(selector, "_testmon_targets", lambda repo: set())
    paths = selector.git_changed_paths(repo, "HEAD", include_worktree=True)
    assert selector.select(paths, repo) == [wanted]
    if reader == "process":
        # Compare below schema admission, where the selector uses the recorded reads.
        usage = FixtureUsage.read(repo / RECORD_NAME, dep_hash(repo))
        usage.reads[wanted].causes.clear()
        state = selector._FixtureState(repo, usage)
        monkeypatch.setattr(selector, "_fixture_state", lambda repo: state)
        assert selector.select(paths, repo) == [wanted]
