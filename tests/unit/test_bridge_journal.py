"""Journal recovery semantics (docs/design/platform/README.md §journal)."""

import os

import pytest

from nora.platform.bridge.journal import Journal, JournalError, _line


def test_journal_torn_tail_truncates_and_replays_intact(tmp_path) -> None:
    p = tmp_path / "j.jsonl"
    j = Journal(p)
    j.append({"n": 1})
    j.append({"n": 2})
    with p.open("ab") as fh:  # crash mid-write — no newline
        fh.write(b'{"n":3, "par')
    records = j.recover()
    assert [r["n"] for r in records] == [1, 2]
    # The torn bytes are gone; a subsequent append lands cleanly.
    j.append({"n": 4})
    assert [r["n"] for r in j.recover()] == [1, 2, 4]


def test_journal_interior_corruption_refuses_instead_of_dropping(tmp_path) -> None:
    p = tmp_path / "j.jsonl"
    j = Journal(p)
    j.append({"n": 1})
    j.append({"n": 2})
    data = p.read_bytes()
    nl = data.find(b"\n")
    p.write_bytes(data[:nl + 1] + b"GARBAGE\n" + data[nl + 1:])
    with pytest.raises(JournalError):
        j.recover()


def test_journal_preflight_fails_closed(tmp_path) -> None:
    blocked = tmp_path / "a-file-not-a-dir"
    blocked.write_text("x")
    with pytest.raises(JournalError):
        Journal(blocked / "j.jsonl").probe()


def test_a_journal_is_broken_from_a_failed_write_until_the_next_good_one(tmp_path) -> None:
    path = tmp_path / "j.jsonl"
    journal = Journal(path)
    journal.append({"n": 1})
    assert not journal.broken
    path.chmod(0o444)
    with pytest.raises(JournalError):
        journal.append({"n": 2})
    assert journal.broken
    path.chmod(0o644)
    with path.open("ab") as fh:  # what a full disk leaves of a line
        fh.write(b'9 1 {"n":')
    journal.append({"n": 3})
    assert not journal.broken
    assert [r["n"] for r in journal.recover()] == [1, 3]


def test_a_journal_that_cannot_be_read_stays_broken_though_it_can_be_written(tmp_path) -> None:
    path = tmp_path / "j.jsonl"
    journal = Journal(path)
    path.write_bytes(b"GARBAGE\n")
    with path.open("ab") as fh:
        fh.write(_line({"n": 1}))
    with pytest.raises(JournalError):
        journal.recover()
    journal.probe()
    assert journal.broken


def _disk_full(monkeypatch) -> None:
    """The line is on the disk whole, and the disk does not promise to keep it."""
    def _refuse(fd: int) -> None:
        raise OSError("generated disk failure")

    monkeypatch.setattr(os, "fsync", _refuse)


def test_a_write_that_failed_leaves_nothing_even_when_the_line_looks_whole(
    tmp_path, monkeypatch,
) -> None:
    journal = Journal(tmp_path / "j.jsonl")
    journal.append({"n": 1})
    _disk_full(monkeypatch)
    with pytest.raises(JournalError):
        journal.append({"n": 2})
    assert journal.recover() == [{"n": 1}]
    monkeypatch.undo()
    journal.append({"n": 3})
    assert journal.recover() == Journal(tmp_path / "j.jsonl").recover() == [{"n": 1}, {"n": 3}]


def test_what_is_held_belongs_to_the_journal_and_is_written_first(tmp_path, monkeypatch) -> None:
    journal = Journal(tmp_path / "j.jsonl")
    journal.append({"n": 1})
    _disk_full(monkeypatch)
    for n in (2, 3):
        journal.append({"n": n}, hold=True)
    assert (journal.broken, journal.holding) == (True, True)
    assert journal.recover() == [{"n": 1}, {"n": 2}, {"n": 3}]
    monkeypatch.undo()
    journal.append({"n": 4})
    assert (journal.broken, journal.holding) == (False, False)
    assert Journal(tmp_path / "j.jsonl").recover() == [{"n": n} for n in (1, 2, 3, 4)]


def test_memory_holds_so_many_and_refuses_the_next(tmp_path, monkeypatch) -> None:
    journal = Journal(tmp_path / "j.jsonl")
    monkeypatch.setattr("nora.platform.bridge.journal.MOST_HELD", 1)
    _disk_full(monkeypatch)
    journal.append({"n": 1}, hold=True)
    with pytest.raises(JournalError):
        journal.append({"n": 2}, hold=True)


def test_a_journal_somebody_cut_or_took_away_is_written_from_where_it_ends(tmp_path) -> None:
    path = tmp_path / "j.jsonl"
    journal = Journal(path)
    journal.append({"n": 1})
    path.unlink()
    journal.append({"n": 2})
    with path.open("ab") as fh:  # another hand wrote a whole line
        fh.write(_line({"n": 3}))
    journal.append({"n": 4})
    assert journal.recover() == [{"n": 2}, {"n": 3}, {"n": 4}]
