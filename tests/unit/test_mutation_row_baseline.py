"""A pull request may remove baseline entries but never add one."""

from scripts.mutation_row_baseline import added_entries

BASE = "tests/unit/test_a.py\ntests/unit/test_b.py\n"


def test_an_added_baseline_entry_is_reported() -> None:
    head = "tests/unit/test_a.py\ntests/unit/test_b.py\ntests/unit/test_c.py\n"
    assert added_entries(BASE, head) == ["tests/unit/test_c.py"]


def test_a_removed_baseline_entry_is_admitted() -> None:
    assert added_entries(BASE, "tests/unit/test_b.py\n") == []
    assert added_entries(BASE, BASE) == []


def test_a_base_without_the_baseline_admits_every_entry() -> None:
    assert added_entries(None, BASE) == []
