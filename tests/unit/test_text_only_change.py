"""A pull request of text alone runs the text checks and the tests that open its pages."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from scripts import affected_tests, ci_affected
from scripts.affected_tests import ALL, select
from tests.architecture.test_ci_plan import SUITE, _affected_plan, _planned
from tests.test_affected_tests import UNIVERSAL_DOC_READER, _synthetic


def test_a_document_named_in_a_test_or_helper_reaches_its_importers_without_a_record(tmp_path):
    repo = _synthetic(tmp_path, **{
        "__init__.py": "",
        "shared.py": "NOTES = 'docs/shared.md'\n",
        "test_names.py": "NOTES = 'docs/notes.md'\ndef helper(): ...\ndef test_it(): ...\n",
        "test_borrows.py": "from tests.test_names import helper\ndef test_it(): ...\n",
        "test_shares.py": "from tests.shared import NOTES\ndef test_it(): ...\n",
    })
    # Nothing is recorded here, so the borrower may read the page too.
    assert select(["docs/notes.md"], repo) == [
        UNIVERSAL_DOC_READER, "tests/test_borrows.py", "tests/test_names.py"]
    # A helper module is no test of its own, so its importers still read what it names.
    assert select(["docs/shared.md"], repo) == [UNIVERSAL_DOC_READER, "tests/test_shares.py"]


@pytest.mark.parametrize(("paths", "expected"), [
    ([".agents/skills/nora-land/SKILL.md", ".github/pull_request_template.md",
      "docs/engineering/orchestration.md", "README.md"], True),
    (["nora/skills/navigation/SKILL.md"], False),
    (["plugins/hk/nora_hk/skills/transit/SKILL.md"], False),
    (["docs/operations/runbook.md", "nora/config.py"], False),
    (["docs/operations/identity-preview.toml"], False),
    ([], False),
])
def test_text_only_means_markdown_that_nothing_running_reads(paths, expected):
    assert affected_tests.text_only(paths) is expected


def test_every_text_check_exists():
    assert all((affected_tests.ROOT / test).is_file() for test in affected_tests.TEXT_CHECKS)


def test_documents_alone_leave_out_the_tests_that_read_no_document():
    pages = [".agents/skills/nora-land/SKILL.md", ".github/pull_request_template.md",
             "docs/engineering/orchestration.md"]
    skipped = {"tests/test_affected_tests.py",
               "tests/architecture/test_graph_query_reader_base.py"}
    selected = select(pages)
    assert selected != ALL and not skipped & set(selected)
    mixed = select([pages[0], "tests/test_affected_tests.py"])
    assert mixed != ALL and "tests/test_affected_tests.py" in mixed


def _record_pages(monkeypatch, opened: dict[str, set[str]], current=frozenset(SUITE)) -> None:
    state = SimpleNamespace(
        open_readers=opened, current=set(current), tree_checks=set(),
        readers=lambda paths, entries: set().union(*(opened.get(path, set()) for path in paths)),
    )
    monkeypatch.setattr(affected_tests, "_fixture_state", lambda repo: state)


@pytest.mark.parametrize(("edits", "expected"), [
    ({"docs/notes.md": "# Notes\n"}, []),
    ({"docs/page.md": "# Page\n"}, SUITE[:1]),
    ({"docs/notes.md": "# Notes\n", "nora/feature.py": "VALUE = 2\n"}, SUITE),
])
def test_a_text_only_diff_plans_only_the_tests_that_open_its_pages(
    tmp_path, monkeypatch, edits, expected,
):
    _record_pages(monkeypatch, {"docs/page.md": {SUITE[0], affected_tests.TEXT_CHECKS[0]}})
    plan, _ = _affected_plan(tmp_path, SUITE, edits=edits)
    assert _planned(plan) == expected and plan["cause"] is None


def test_a_text_only_diff_plans_what_the_selector_finds_newer_than_the_record(
    tmp_path, monkeypatch,
):
    _record_pages(monkeypatch, {}, current=SUITE[1:])
    plan, _ = _affected_plan(tmp_path, SUITE[:2], edits={"docs/notes.md": "# Notes\n"})
    assert _planned(plan) == SUITE[:1]


def test_the_escape_report_counts_the_text_checks_as_run_for_text_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(ci_affected, "_select", lambda *_: ([], None))
    text, _ = ci_affected.selection_before(tmp_path, ["docs/notes.md"], "base")
    code, _ = ci_affected.selection_before(tmp_path, ["nora/feature.py"], "base")
    assert text == sorted(affected_tests.TEXT_CHECKS) and code == []


def test_a_text_only_diff_without_a_record_goes_by_the_selector(tmp_path):
    plan, _ = _affected_plan(tmp_path, SUITE[:1], edits={"docs/notes.md": "# Notes\n"})
    assert plan["selection"] == SUITE[:1]
