"""Selection shares reflect the cost of the tests each production edit reaches."""

from pathlib import Path

import pytest

from scripts import selection_report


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
    assert selection_report.measure(tmp_path, durations) == {
        "modules": 3, "median_pct": 75.0, "p75_pct": 87.5, "all": 0,
    }


def test_mismatched_duration_hash_is_refused(tmp_path, capsys, monkeypatch):
    _write_tree(tmp_path, {"nora/conftest.py": ""})
    monkeypatch.setattr(selection_report.selector, "ROOT", tmp_path)
    path = tmp_path / "durations.json"
    path.write_text('{"tests/test_first.py": 1}', encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        selection_report.main(["--durations", str(path), "--sha256", "0" * 64])
    assert exc.value.code == 2
    assert "SHA-256 mismatch" in capsys.readouterr().err


def test_all_selection_counts_as_the_entire_suite(tmp_path):
    _write_tree(tmp_path, {"nora/conftest.py": ""})
    assert selection_report.measure(tmp_path, {"tests/test_first.py": 1}) == {
        "modules": 1, "median_pct": 100.0, "p75_pct": 100.0, "all": 1,
    }
