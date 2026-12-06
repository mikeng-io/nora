"""Selection shares reflect the cost of the tests each production edit reaches."""

from pathlib import Path

import pytest

from scripts import selection_report
from scripts.fixture_record import FixtureUsage, file_hash


def _write_tree(repo: Path, files: dict[str, str]) -> None:
    for path, source in files.items():
        file = repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(source, encoding="utf-8")


def test_median_weights_selected_files_by_recorded_duration(tmp_path):
    _write_tree(tmp_path, {
        "nora/__init__.py": "",
        "nora/first.py": "",
        "nora/second.py": "",
        "tests/__init__.py": "",
        "tests/test_first.py": "import nora.first",
        "tests/test_second.py": "import nora.second",
    })
    durations = {"tests/test_first.py": 1, "tests/test_second.py": 3}
    usage = FixtureUsage()
    usage.tests = {path: (file_hash(tmp_path / path), set()) for path in durations}
    assert selection_report.measure(tmp_path, durations, usage) == {
        "modules": 3, "median_pct": 75.0, "p75_pct": 87.5, "all": 0,
    }


def test_mismatched_duration_hash_is_refused(tmp_path, capsys, monkeypatch):
    _write_tree(tmp_path, {"nora/conftest.py": ""})
    monkeypatch.setattr(selection_report.selector, "ROOT", tmp_path)
    path = tmp_path / "durations.json"
    path.write_text('{"tests/test_first.py": 1}', encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        selection_report.main([
            "--durations", str(path), "--sha256", "0" * 64,
            "--fixture-usage", str(path), "--fixture-sha256", "0" * 64,
        ])
    assert exc.value.code == 2
    assert "SHA-256 mismatch" in capsys.readouterr().err


def test_all_selection_counts_as_the_entire_suite(tmp_path):
    _write_tree(tmp_path, {"nora/conftest.py": "", "tests/test_first.py": ""})
    usage = FixtureUsage()
    usage.conftests = {"nora/conftest.py": file_hash(tmp_path / "nora/conftest.py")}
    usage.tests = {"tests/test_first.py": (file_hash(tmp_path / "tests/test_first.py"), set())}
    assert selection_report.measure(tmp_path, {"tests/test_first.py": 1}, usage) == {
        "modules": 1, "median_pct": 100.0, "p75_pct": 100.0, "all": 1,
    }


def test_report_refuses_a_fixture_record_with_unpinned_bytes(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(selection_report.selector, "ROOT", tmp_path)
    durations = tmp_path / "durations.json"
    durations.write_text('{"tests/test_first.py": 1}')
    usage = tmp_path / "fixture-usage.json"
    usage.write_text("{}")
    with pytest.raises(SystemExit) as exc:
        selection_report.main([
            "--durations", str(durations), "--sha256", file_hash(durations),
            "--fixture-usage", str(usage), "--fixture-sha256", "0" * 64,
        ])
    assert exc.value.code == 2
    assert "fixture-usage.json SHA-256 mismatch" in capsys.readouterr().err


@pytest.mark.parametrize("target", ["tests/test_first.py", "tests"], ids=["file", "directory"])
def test_selected_collectible_files_require_a_duration(tmp_path, monkeypatch, target):
    files = {
        "nora/source.py": "",
        "tests/test_first.py": "",
        "tests/test_other.py": "",
    }
    _write_tree(tmp_path, files)
    usage = FixtureUsage()
    usage.tests = {
        path: (file_hash(tmp_path / path), set()) for path in files if path.startswith("tests/")
    }
    monkeypatch.setattr(selection_report.selector, "select", lambda *_: [target])
    with pytest.raises(ValueError, match=r"tests/test_first\.py"):
        selection_report.measure(tmp_path, {"tests/test_other.py": 1}, usage)


def test_report_counts_a_recorded_deselected_file_as_zero(tmp_path, monkeypatch):
    from scripts.testmon_record import dep_hash
    from tests.unit.test_fixture_record import run_mini_record

    _write_tree(tmp_path, {
        "pyproject.toml": '[tool.pytest.ini_options]\naddopts = "-k kept"\n',
        "uv.lock": "",
        "nora/source.py": "",
        "tests/test_omitted.py": "def test_omitted(): pass",
        "tests/test_kept.py": "def test_kept(): pass",
    })
    record = run_mini_record(tmp_path)
    usage = FixtureUsage.decode(record, dep_hash(tmp_path))
    monkeypatch.setattr(selection_report.selector, "select", lambda *_: ["tests/test_omitted.py"])
    assert selection_report.measure(tmp_path, {"tests/test_kept.py": 1.0}, usage) == {
        "modules": 1, "median_pct": 0.0, "p75_pct": 0.0, "all": 0,
    }
