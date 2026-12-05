"""The selector's static rules on small, generated source trees."""

from pathlib import Path
from textwrap import dedent

import pytest

from scripts import affected_tests as selector

_SOURCE = "nora/source.py"
_PURE = "tests/test_pure.py"
_CONSUMER = "tests/scoped/test_consumer.py"
_PEER = "tests/scoped/test_peer.py"
_EMPTY = "def test_it(): pass\n"
_MIGRATION = "nora/infra/sql/migrations/versions/0123_change.py"


def _repo(root: Path, files: dict[str, str]) -> Path:
    for path, source in {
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


def _record(monkeypatch, *files: str) -> None:
    # Substitute the external replay, keeping the selector and graph real.
    monkeypatch.setattr(selector, "_testmon_targets", lambda repo: set(files))


def _walking_repo(root: Path, consumer: str, extra: dict[str, str] | None = None) -> Path:
    return _repo(root, {
        "nora/subject/__init__.py": "",
        "nora/subject/obtain.py": "",
        _CONSUMER: consumer,
        _PEER: _EMPTY,
        **(extra or {}),
    })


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
    _record(monkeypatch)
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
    _record(monkeypatch)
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
    _record(monkeypatch, _CONSUMER)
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
    _record(monkeypatch)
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
    _record(monkeypatch)
    assert selector.select([_MIGRATION], repo) == [
        _CONSUMER, _PEER,
        "tests/test_admin.py", "tests/test_imported_fixture.py", "tests/test_url.py",
    ]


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
    _record(monkeypatch, _CONSUMER, _PURE)
    assert selector.select([_SOURCE], repo) == selector.ALL
    _record(monkeypatch)
    assert selector.select([_SOURCE], repo) == [_CONSUMER]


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
    _record(monkeypatch)
    assert selector.select([_SOURCE], repo) == expected


@pytest.mark.parametrize("importing", [
    "import tests.scoped.conftest\n",
    "from tests.scoped import conftest\n",
    "from tests.scoped.conftest import *\n",
], ids=["module", "package-module", "star"])
def test_an_opaque_conftest_import_from_a_test_selects_all(tmp_path, monkeypatch, importing):
    repo = _repo(tmp_path, {
        "tests/scoped/conftest.py": """
            import pytest
            @pytest.fixture
            def resource():
                from nora.source import VALUE
                return VALUE
        """,
        _CONSUMER: importing + _EMPTY,
        _PEER: _EMPTY,
    })
    _record(monkeypatch)
    assert selector.select([_SOURCE], repo) == selector.ALL


@pytest.mark.parametrize("importing", [
    "import tests.scoped.conftest\n",
    "from tests.scoped import conftest\n",
    "from tests.scoped.conftest import *\n",
], ids=["module", "package-module", "star"])
def test_an_opaque_conftest_import_from_a_helper_selects_all(tmp_path, monkeypatch, importing):
    repo = _repo(tmp_path, {
        "tests/scoped/conftest.py": """
            import pytest
            @pytest.fixture
            def resource():
                from nora.source import VALUE
                return VALUE
        """,
        "tests/helper.py": importing,
        _CONSUMER: _EMPTY,
    })
    _record(monkeypatch)
    assert selector.select([_SOURCE], repo) == selector.ALL


@pytest.mark.parametrize("importing", [
    "import tests.scoped.conftest\n",
    "from tests.scoped.conftest import *\n",
], ids=["module", "star"])
def test_an_opaque_conftest_import_from_another_conftest_selects_all(
    tmp_path, monkeypatch, importing,
):
    repo = _repo(tmp_path, {
        "tests/scoped/conftest.py": """
            import pytest
            @pytest.fixture
            def resource():
                from nora.source import VALUE
                return VALUE
        """,
        "tests/other/__init__.py": "",
        "tests/other/conftest.py": importing,
        _CONSUMER: _EMPTY,
    })
    _record(monkeypatch)
    assert selector.select([_SOURCE], repo) == selector.ALL


def test_a_computed_opaque_conftest_fixture_closure_selects_all(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {
        "tests/scoped/conftest.py": """
            import pytest
            @pytest.fixture
            def dynamic(request):
                return request.getfixturevalue(request.param)
        """,
        _CONSUMER: """
            import pytest
            import tests.scoped.conftest
            @pytest.fixture
            def resource():
                from nora.source import VALUE
                return VALUE

            def test_it(): pass
        """,
        _PEER: _EMPTY,
    })
    _record(monkeypatch)
    assert selector.select([_SOURCE], repo) == selector.ALL


def _reexport_repo(root: Path, reexport: str, consumer: str) -> Path:
    return _repo(root, {
        _MIGRATION: "revision = '0123'",
        "tests/conftest.py": """
            import pytest
            @pytest.fixture
            def _pg_container(): pass
            @pytest.fixture
            def pg_template(_pg_container): pass
        """,
        "tests/db_helpers.py": "from tests.conftest import pg_template\n",
        "tests/reexport.py": reexport,
        _CONSUMER: consumer,
        _PEER: _EMPTY,
    })


@pytest.mark.parametrize(("reexport", "consumer"), [
    (
        "from tests.db_helpers import *\n",
        "from tests.reexport import pg_template\ndef test_it(pg_template): pass",
    ),
    (
        "import tests.db_helpers as helpers\npg_template = helpers.pg_template\n",
        "from tests.reexport import pg_template\ndef test_it(pg_template): pass",
    ),
    (
        "from tests.db_helpers import pg_template\ndatabase = pg_template\n",
        "from tests.reexport import database\ndef test_it(database): pass",
    ),
    (
        "import tests.db_helpers as helpers\n",
        "from tests.reexport import helpers\ndef test_it(): pass",
    ),
], ids=["star", "attribute", "alias", "module"])
def test_an_opaque_fixture_reexport_selects_all(tmp_path, monkeypatch, reexport, consumer):
    repo = _reexport_repo(tmp_path, reexport, consumer + "\n")
    _record(monkeypatch)
    assert selector.select([_MIGRATION], repo) == selector.ALL


@pytest.mark.parametrize("argument", ["NAMES[0]", "*NAMES"], ids=["expression", "starred"])
def test_computed_usefixtures_selects_the_conftest_directory(tmp_path, monkeypatch, argument):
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
    _record(monkeypatch)
    assert selector.select([_SOURCE], repo) == [_CONSUMER, _PEER]


def test_a_request_in_a_nested_helper_selects_its_database_consumer(tmp_path, monkeypatch):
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
    _record(monkeypatch)
    assert selector.select([_MIGRATION], repo) == [_CONSUMER]


def test_a_literal_fixture_request_in_a_hook_selects_its_scope(tmp_path, monkeypatch):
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
    _record(monkeypatch)
    assert selector.select([_SOURCE], repo) == [_CONSUMER, _PEER]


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
    _record(monkeypatch)
    assert selector.select([_MIGRATION], repo) == ["tests/architecture/test_scan_migrations.py"]


@pytest.mark.parametrize("walker", ["walk_packages", "iter_modules"])
def test_a_pkgutil_package_walk_is_charged_the_walked_package_closure(
    tmp_path, monkeypatch, walker,
):
    repo = _repo(tmp_path, {
        "nora/subject/__init__.py": "",
        "nora/subject/obtain.py": "",
        _CONSUMER: (
            "import pkgutil\nimport nora.subject\n"
            "def test_it():\n"
            f"    list(pkgutil.{walker}(nora.subject.__path__, f'{{nora.subject.__name__}}.'))\n"
        ),
        _PEER: _EMPTY,
    })
    _record(monkeypatch)
    assert selector.select(["nora/subject/obtain.py"], repo) == [_CONSUMER]


def test_a_pkgutil_walk_through_a_constant_import_loop_is_charged(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {
        "nora/subject/__init__.py": "",
        "nora/subject/obtain.py": "",
        _CONSUMER: """
            import importlib
            import pkgutil
            READER_PACKAGES = ("nora.subject",)
            def test_it():
                for name in READER_PACKAGES:
                    package = importlib.import_module(name)
                    list(pkgutil.walk_packages(package.__path__, f"{name}."))
        """,
        _PEER: _EMPTY,
    })
    _record(monkeypatch)
    assert selector.select(["nora/subject/obtain.py"], repo) == [_CONSUMER]


def test_an_unresolved_pkgutil_walk_selects_all(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {
        _CONSUMER: (
            "import pkgutil\n"
            "def test_it(path):\n"
            "    list(pkgutil.walk_packages(path, 'nora.'))\n"
        ),
    })
    _record(monkeypatch)
    assert selector.select(["nora/source.py"], repo) == selector.ALL


@pytest.mark.parametrize("consumer", [
    """
        import pkgutil
        def test_it():
            list(pkgutil.walk_packages(holder.pkg.__path__, "nora."))
    """,
    """
        import importlib
        import pkgutil
        def test_it():
            package = importlib.import_module("nora.subject")
            package = None
            list(pkgutil.walk_packages(package.__path__, "nora."))
    """,
    """
        import pkgutil
        import nora.subject as package
        def test_it():
            package += 1
            list(pkgutil.walk_packages(package.__path__, "nora."))
    """,
    """
        import pkgutil
        import nora.subject as package
        def test_it(package):
            list(pkgutil.walk_packages(package.__path__, "nora."))
    """,
], ids=["unbound-dotted", "reassigned", "augassign-shadow", "parameter-shadow"])
def test_an_untrusted_pkgutil_owner_or_binding_selects_all(tmp_path, monkeypatch, consumer):
    repo = _walking_repo(tmp_path, consumer)
    _record(monkeypatch)
    assert selector.select(["nora/subject/obtain.py"], repo) == selector.ALL


def test_a_pkgutil_alias_bound_to_two_packages_selects_all(tmp_path, monkeypatch):
    repo = _walking_repo(tmp_path, """
        import importlib
        import pkgutil
        def test_it(flag):
            if flag:
                package = importlib.import_module("nora.subject")
            else:
                package = importlib.import_module("nora.other")
            list(pkgutil.walk_packages(package.__path__, "nora."))
    """, {
        "nora/other/__init__.py": "",
        "nora/other/obtain.py": "",
    })
    _record(monkeypatch)
    assert selector.select(["nora/subject/obtain.py"], repo) == selector.ALL


@pytest.mark.parametrize("importer", [
    'importlib.import_module(".subject", "nora")',
    'importlib.import_module("nora.subject", "nora")',
], ids=["relative", "two-argument"])
def test_a_pkgutil_walk_through_an_unsupported_import_module_selects_all(
    tmp_path, monkeypatch, importer,
):
    repo = _walking_repo(tmp_path, f"""
        import importlib
        import pkgutil
        def test_it():
            package = {importer}
            list(pkgutil.walk_packages(package.__path__, "nora."))
    """)
    _record(monkeypatch)
    assert selector.select(["nora/subject/obtain.py"], repo) == selector.ALL


def test_a_pkgutil_star_import_selects_all(tmp_path, monkeypatch):
    repo = _walking_repo(tmp_path, """
        from pkgutil import *
        import nora.subject
        def test_it():
            list(walk_packages(nora.subject.__path__, "nora."))
    """)
    _record(monkeypatch)
    assert selector.select(["nora/subject/obtain.py"], repo) == selector.ALL


def test_a_pkgutil_walk_in_a_conftest_selects_all(tmp_path, monkeypatch):
    repo = _walking_repo(tmp_path, _EMPTY, {
        "tests/scoped/conftest.py": """
            import pkgutil
            import nora.subject
            def pytest_collection_modifyitems():
                list(pkgutil.walk_packages(nora.subject.__path__, "nora."))
        """,
    })
    _record(monkeypatch)
    assert selector.select(["nora/subject/obtain.py"], repo) == selector.ALL


def test_a_tests_package_walk_without_an_import_graph_selects_all(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {
        "tests/walked/__init__.py": "",
        "tests/walked/helper.py": "",
        _CONSUMER: """
            import importlib
            import pkgutil
            READER_PACKAGES = ("tests.walked",)
            def test_it():
                for name in READER_PACKAGES:
                    package = importlib.import_module(name)
                    list(pkgutil.walk_packages(package.__path__, f"{name}."))
        """,
    })
    _record(monkeypatch)
    assert selector.select(["tests/walked/helper.py"], repo) == selector.ALL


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
    _record(monkeypatch)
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
    _record(monkeypatch)
    assert selector.select([_SOURCE], repo) == [_CONSUMER]


def test_nonliteral_hook_dependencies_select_all(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {"tests/isolation_hooks.py": 'HOOKS = {"nora.source": dependencies}'})
    _record(monkeypatch)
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
    _record(monkeypatch)
    assert selector.select([changed], repo) == [_CONSUMER]
