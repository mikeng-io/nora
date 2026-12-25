"""Journal recovery semantics (docs/design/platform/README.md §journal)."""

import pytest

from nora.platform.bridge.journal import Journal, JournalError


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
    path.write_bytes(b"GARBAGE\n")
    journal = Journal(path)
    journal.probe()
    with pytest.raises(JournalError):
        journal.recover()
    journal.probe()
    assert journal.broken
