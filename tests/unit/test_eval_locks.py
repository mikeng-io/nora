"""Eval runs on one host share what they only read and take turns at what they change.

A run takes one of `NORA_EVAL_MAX_CONCURRENT` slots or refuses; readers share a
source and replacing it needs it alone; template clones take turns. A separate open
file description models a separate process, as `flock` treats it.
"""

from __future__ import annotations

import fcntl
import os
import threading
import time
from pathlib import Path

import pytest

import evals.__main__ as m
from nora.subject import sandbox_lock
from nora.subject.sandbox_lock import (
    EvalLockHeldError,
    eval_live_slot,
    live_slot_provenance,
    source_db_lock,
    template_clone_lock,
)
from tests.integration.test_grading_contract import generated_cli_contract as generated_cli_contract
from tests.integration.test_spike_visibility import otlp_wire as otlp_wire
from tests.unit.test_eval_main_budget import configured_main as configured_main

_SOURCE = "postgresql+asyncpg://u:p@127.0.0.1:5435/nora_20261221_101500_eval"


def _set_argv(monkeypatch: pytest.MonkeyPatch, *args: str) -> None:
    monkeypatch.setattr("sys.argv", ["python -m evals", *args])


def _holder(path: Path) -> int:
    """Another process's hold: a separate open file description."""
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return fd


def _slot(index: int) -> Path:
    return sandbox_lock.EVAL_LOCK_DIR / f"nora-eval-slot-{index}.lock"


def test_two_runs_hold_slots_side_by_side_and_a_third_is_refused() -> None:
    with eval_live_slot(max_slots=2) as first, eval_live_slot(max_slots=2) as second:
        assert live_slot_provenance(first) == {
            "slot_index": 0, "max_slots": 2, "active_sibling_slots": 1}
        assert live_slot_provenance(second)["slot_index"] == 1
        with pytest.raises(EvalLockHeldError, match="all 2 eval slots"), \
                eval_live_slot(max_slots=2):
            pass
    with eval_live_slot(max_slots=2) as again:  # released on exit
        assert live_slot_provenance(again) == {
            "slot_index": 0, "max_slots": 2, "active_sibling_slots": 0}


@pytest.mark.parametrize("value", ["0", "9", "two", "-1"])
def test_an_invalid_slot_count_refuses(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv(sandbox_lock.MAX_CONCURRENT_ENV, value)
    with pytest.raises(EvalLockHeldError, match="from 1 to 8"), eval_live_slot():
        pass


def test_the_slot_count_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(sandbox_lock.MAX_CONCURRENT_ENV, "1")
    with eval_live_slot(), pytest.raises(EvalLockHeldError, match="all 1 eval slots"), \
            eval_live_slot():
        pass


def test_a_child_takes_its_parents_slot_and_refuses_any_other_descriptor(tmp_path: Path) -> None:
    with eval_live_slot(max_slots=1) as parent:
        with eval_live_slot(max_slots=1, inherited=parent) as child:
            assert live_slot_provenance(child)["slot_index"] == 0
        stranger = os.open(tmp_path / "other.lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            with pytest.raises(EvalLockHeldError, match="no slot"), \
                    eval_live_slot(inherited=stranger):
                pass
        finally:
            os.close(stranger)
    # A slot descriptor another run holds is not this child's to share.
    elsewhere = _holder(_slot(0))
    unheld = os.open(_slot(0), os.O_RDWR)
    try:
        with pytest.raises(EvalLockHeldError, match="another run's slot"), \
                eval_live_slot(inherited=unheld):
            pass
    finally:
        os.close(unheld)
        os.close(elsewhere)


def test_readers_share_a_source_and_its_replacement_waits_for_none() -> None:
    with source_db_lock(_SOURCE), source_db_lock(_SOURCE):
        with pytest.raises(EvalLockHeldError, match="still reads"), \
                source_db_lock(_SOURCE, exclusive=True):
            pass
        # Another database, such as a backfill's, is never blocked by these readers.
        with source_db_lock(_SOURCE.replace("nora_20261221_101500_eval", "nora_backfill_x"),
                            exclusive=True):
            pass
    with source_db_lock(_SOURCE, exclusive=True), \
            pytest.raises(EvalLockHeldError, match="being replaced"), source_db_lock(_SOURCE):
        pass


def test_every_loopback_spelling_names_one_source() -> None:
    localhost = _SOURCE.replace("127.0.0.1", "localhost")
    with source_db_lock(localhost), pytest.raises(EvalLockHeldError), \
            source_db_lock(_SOURCE, exclusive=True):
        pass


def test_clones_of_one_template_take_turns_and_other_templates_do_not_wait() -> None:
    template = _SOURCE.replace("_eval", "_eval_blank")
    order: list[str] = []
    inside = threading.Event()

    def second() -> None:
        inside.wait()
        with template_clone_lock(template, timeout_seconds=5):
            order.append("second")

    worker = threading.Thread(target=second)
    worker.start()
    with template_clone_lock(template):
        inside.set()
        started = time.monotonic()
        with template_clone_lock(_SOURCE, timeout_seconds=0.5):  # a different template
            pass
        assert time.monotonic() - started < 0.5
        time.sleep(0.2)
        order.append("first")
    worker.join(timeout=5)
    assert order == ["first", "second"]


def test_a_template_held_past_the_bound_refuses() -> None:
    template = _SOURCE.replace("_eval", "_eval_blank")
    with template_clone_lock(template), pytest.raises(EvalLockHeldError, match="stayed locked"), \
            template_clone_lock(template, timeout_seconds=0.1):
        pass


def _stub_run(monkeypatch: pytest.MonkeyPatch, reached: list[str]) -> None:
    """A run that gets past the slot: every later step is recorded."""
    monkeypatch.setattr(m, "source_url_for", lambda *a, **k: _SOURCE)

    def _record(name: str, result: object = None):
        def _call(*_a, **_k):
            reached.append(name)
            return result

        return _call

    monkeypatch.setattr(m, "refuse_if_source_diverges_from_head", _record("refuse"))
    monkeypatch.setattr(m, "_sweep_stale_private_blanks", _record("sweep"))
    monkeypatch.setattr(m, "shared_database_versions", _record("versions"))


def test_a_run_is_refused_while_every_slot_is_held(
    monkeypatch: pytest.MonkeyPatch, capsys,
) -> None:
    monkeypatch.setenv(sandbox_lock.MAX_CONCURRENT_ENV, "1")
    reached: list[str] = []
    _stub_run(monkeypatch, reached)
    _set_argv(monkeypatch, "no_trigger")
    held = _holder(_slot(0))
    try:
        assert m.main() == 2
    finally:
        os.close(held)
    assert reached == []  # nothing past the slot: no source check, no template, no case
    assert "eval slots" in capsys.readouterr().err


class _Stop(Exception):
    """Ends a run once it is inside its locks; raised past every later step."""


def test_the_slot_and_source_are_held_through_the_run_and_released_when_it_ends(
    monkeypatch: pytest.MonkeyPatch, configured_main,
) -> None:
    reached: list[str] = []
    _stub_run(monkeypatch, reached)
    seen_during: list[tuple[bool, bool]] = []

    def _probe_inside_the_run(*_a, **_k):
        replaced = True
        try:
            with source_db_lock(_SOURCE, exclusive=True):
                pass
        except EvalLockHeldError:
            replaced = False
        seen_during.append((sandbox_lock.live_slots_held() == 1, replaced))
        raise _Stop

    monkeypatch.setattr(m, "_sweep_stale_private_blanks", _probe_inside_the_run)
    _set_argv(monkeypatch, "no_trigger")
    with pytest.raises(_Stop):
        m.main()
    assert seen_during == [(True, False)]
    # Released when the run ends, even by an exception.
    assert sandbox_lock.live_slots_held() == 0
    with source_db_lock(_SOURCE, exclusive=True):
        pass


def test_builtin_slot_does_not_self_deadlock_with_documented_outer_flock() -> None:
    outer = _holder(sandbox_lock.EVAL_LOCK_DIR / "nora-eval.lock")
    try:
        with eval_live_slot():
            pass
    finally:
        os.close(outer)


def test_materialise_writes_owner_only_config_and_refuses_symlinks(tmp_path) -> None:
    import stat
    from pathlib import Path

    from evals.subject_config import materialise

    example = Path(__file__).resolve().parents[2] / "config.example.toml"
    deployment = tmp_path / "deployment.toml"
    deployment.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
    target = tmp_path / "config.evaluation.toml"
    materialise(example=example, deployment=deployment, target=target)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600

    link = tmp_path / "symlink.toml"
    link.symlink_to(target)
    with pytest.raises(OSError):
        materialise(example=example, deployment=deployment, target=link)


async def test_verify_saved_database_revision_acquires_template_clone_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import contextlib

    from nora.subject import sandbox_registration as reg

    seen: list[str] = []

    @contextlib.asynccontextmanager
    async def _spy_lock(url: str, *, timeout_seconds: float = 120.0):
        seen.append(url)
        yield

    monkeypatch.setattr(reg, "template_clone_lock_async", _spy_lock)
    monkeypatch.setattr(reg, "head_revision", lambda: "0173_deeds")
    monkeypatch.setattr(reg, "current_revision", lambda _url: "0173_deeds")
    assert await reg.verify_saved_database_revision(_SOURCE, "nora_saved_test") == "0173_deeds"
    assert len(seen) == 1 and seen[0].endswith("/nora_saved_test")
