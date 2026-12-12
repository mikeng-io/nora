"""`scripts/snapshot_block_equivalence.py` run for real — the positive half
`tests/unit/test_snapshot_block_equivalence.py` cannot reach.

A generated eval source holds what a deployment's clone holds: the three
recorded in-force loads (written through the production `SqlRevisionStore`,
the same table the deployment's own start records), a tag turn's transcript
(written through `SqlRecordStore`) and the room's open position (written as
graph claims, the rows `standing` renders), all before the snapshot
instant. The live render runs inside the same finite recorded
services the script then opens: `materialise` writes `in_force/`,
`sandbox_as_of` restores as of T, `obtain` composes from the RECORDED config
through `SubjectSpec.config` inside a case-owned environment under
`RunEvidence`, and the rendered blocks compare EQUAL to the turn's own
prefill. The recorded model service carries no response at all: any dispatch
on this path is an unrecorded call and fails the environment, which is the
assertion that none was made.
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

import nora.app.composition as composition
from evals.backbone import _close
from nora.domain.models import NormalizedMessage
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, ENTITY
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.revisions import SqlRevisionStore
from nora.subject import SubjectSpec, obtain, sandbox_as_of
from nora.subject.as_of import render_tag_blocks
from nora.subject.eval_evidence import read_events
from nora.subject.obtain import build_config
from nora.subject.recorded_services import RecordedServices
from scripts import snapshot_block_equivalence as snap
from tests.integration.eval_clone_support import (
    IDENTITY,
    POLICY,
    ROOM,
    _eval_database,
    _recording,
    seed_legacy_hidden_message,
)

_SLOW_READ_SECONDS = 13.0


def _services(cfg: Any) -> dict[str, Any]:
    """One run's finite world — and NO model response recorded at all."""
    doc = _recording(cfg)._data
    doc["services"]["model"] = []
    # The peer card and representation reads are gone: `peer_card` and
    # `peer_history` are graph presentations now (design/cognition/
    # context.md's migration table), read from Postgres, not Honcho. Only
    # the workspace handshake remains.
    doc["services"]["bridge"] = doc["services"]["bridge"][:1]
    return doc


async def _graph_seed(engine: Any, unit: str, room: str, *, at_ms: int) -> None:
    """The room's account and its open position as graph rows — the claims a
    `called` pass reaches from the room pointer and renders as `profile`
    and `standing` (design/cognition/context.md's migration table).
    """
    graph = SqlCognitiveGraph(engine)
    room_entity = f"{unit}:room:signal:{room}"
    old = datetime.fromtimestamp((at_ms - 30 * 24 * 3_600_000) / 1000, tz=UTC)
    await graph.create(ENTITY, {
        "id": room_entity, "kind": "entity", "basis": "computed", "state": "admitted",
        "unit": unit, "name": room, "pointer_kind": "room",
        "pointer_ref": f"signal:{room}", "identities": [], "exposure": "internal",
        "writer": "test", "asserted_at": old,
    })
    when = datetime.fromtimestamp((at_ms - 30_000) / 1000, tz=UTC)
    await graph.create(CLAIM, {
        "id": "claim:situation:friday", "kind": "claim", "basis": "inferred",
        "state": "live", "unit": unit, "part": "situation",
        "content": {"text": "they are deciding between friday and saturday"},
        "reasoning": "deduced", "confidence": "high", "origin_room": room,
        "exposure": "internal", "writer": "test", "asserted_at": when,
    })
    await graph.create(EDGE, {
        "id": "edge:claim:situation:friday:about", "kind": "edge", "basis": "inferred",
        "state": "live", "unit": unit, "type": "about",
        "src_id": "claim:situation:friday", "dst_id": room_entity,
        "reasoning": "deduced", "confidence": "high", "exposure": "internal",
        "writer": "test", "asserted_at": old,
    })


class _SimulatedClock:
    """A manually advanced clock for the read deadline's existing timeout seam."""

    def __init__(self) -> None:
        self.now = 0.0
        self._waiters: list[tuple[float, asyncio.Future[None]]] = []

    def time(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds
        due = [entry for entry in self._waiters if entry[0] <= self.now]
        self._waiters[:] = [entry for entry in self._waiters if entry[0] > self.now]
        for _deadline, waiter in due:
            if not waiter.done():
                waiter.set_result(None)

    async def wait_until(self, deadline: float) -> None:
        if self.now >= deadline:
            return
        waiter = asyncio.get_running_loop().create_future()
        entry = (deadline, waiter)
        self._waiters.append(entry)
        try:
            await waiter
        finally:
            if entry in self._waiters:
                self._waiters.remove(entry)

    def timeout(self, seconds: float) -> _SimulatedTimeout:
        return _SimulatedTimeout(self, seconds)


class _SimulatedTimeout:
    def __init__(self, clock: _SimulatedClock, seconds: float) -> None:
        self._clock = clock
        self._seconds = seconds
        self._expired = False

    async def __aenter__(self) -> _SimulatedTimeout:
        self._task = asyncio.current_task()
        self._deadline = self._clock.time() + self._seconds
        self._watch = asyncio.create_task(self._cancel_at())
        return self

    async def _cancel_at(self) -> None:
        await self._clock.wait_until(self._deadline)
        self._expired = True
        if self._task is not None:
            self._task.cancel()

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        self._watch.cancel()
        if self._expired and (
                exc_type is None or issubclass(exc_type, asyncio.CancelledError)):
            raise TimeoutError
        if exc_type is None and self._clock.time() >= self._deadline:
            raise TimeoutError
        return False


class _ControlledAssembler:
    """The production assembler with a controlled graph-read duration."""

    def __init__(self, inner: Any, clock: _SimulatedClock, mode: str) -> None:
        self._inner = inner
        self._clock = clock
        self.mode = mode
        self.advanced_seconds = 0.0

    async def assemble(self, pass_name: Any, data: Any, floor: Any, scope: Any, now: Any) -> Any:
        if self.mode == "never":
            beyond = snap.OFFLINE_GRAPH_READ_TIMEOUT_SECONDS + 1.0
            self.advanced_seconds += beyond
            self._clock.advance(beyond)
            await asyncio.get_running_loop().create_future()
        if self.mode == "slow":
            self.advanced_seconds += _SLOW_READ_SECONDS
            self._clock.advance(_SLOW_READ_SECONDS)
            await asyncio.sleep(0)
        return await self._inner.assemble(pass_name, data, floor, scope, now)


class _GraphReadControls:
    """Inject the test clock through `EngagementGraph`'s existing timeout seam."""

    def __init__(self, monkeypatch) -> None:
        self.default_mode = "normal"
        self.assemblers: list[_ControlledAssembler] = []
        self.timeout_seconds: list[float] = []
        real = composition.EngagementGraph

        def construct(access, ids=None, assembler=None, *, timeout_seconds=None,
                      timeout=asyncio.timeout):
            clock = _SimulatedClock()
            controlled = (_ControlledAssembler(assembler, clock, self.default_mode)
                          if assembler is not None else None)
            if controlled is not None:
                self.assemblers.append(controlled)
            self.timeout_seconds.append(12 if timeout_seconds is None else timeout_seconds)
            explicit_timeout = ({} if timeout_seconds is None
                                else {"timeout_seconds": timeout_seconds})
            if self.default_mode == "normal":
                return real(access, ids, assembler, timeout=timeout, **explicit_timeout)
            return real(
                access, ids, controlled if controlled is not None else assembler,
                timeout=clock.timeout, **explicit_timeout,
            )

        monkeypatch.setattr(composition, "EngagementGraph", construct)


async def _run_block_gate(
    pg_admin, pg_template, tmp_path, monkeypatch, evaluation_config, capsys,
    *, recorded_read: str = "normal", restore_read: str = "normal",
    recorded_extra: str = "", legacy_authority_url: str | None = None,
) -> SimpleNamespace:
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    controls = _GraphReadControls(monkeypatch)
    name = "t_snap_eq_" + uuid4().hex + "_eval"
    before_ms = int(time.time() * 1000) - 600_000
    recorded_dir = tmp_path / "recorded"
    recorded_dir.mkdir()
    recorded_config = recorded_dir / "config.toml"
    # The recorded in-force config differs from today's template — the
    # deployment moved on since T — so a subject composed from the template
    # instead of this file asks a workspace the recording does not know.
    recorded_config.write_text(re.sub(
        r'workspace_id = "[^"]*"',
        'workspace_id = "recorded-workspace"',
        evaluation_config.read_text(), count=1))
    (recorded_dir / "policy.toml").write_text(POLICY)
    (recorded_dir / "identity.toml").write_text(IDENTITY)

    with (
        _eval_database(pg_admin, pg_template, name.removesuffix("_eval")),
        _eval_database(pg_admin, pg_template, name) as url,
    ):
        cfg = build_config(SubjectSpec(
            database_url=url, workdir=tmp_path / "declared", room=ROOM,
            config=recorded_config, policy=POLICY, identity=IDENTITY))
        services_path = tmp_path / "services.json"
        services_path.write_text(json.dumps(_services(cfg)))
        recording = RecordedServices.load(services_path)

        tag = NormalizedMessage(
            platform=ROOM[0], conversation_id=ROOM[1],
            conversation_type="group", sender_id="+852111",
            sender_name="Miles", timestamp=before_ms,
            body="@nora which day were we deciding?", raw={})
        async with recording.open(url, redis=True) as environment:
            controls.default_mode = recorded_read
            live = await obtain(SubjectSpec(
                database_url=url, workdir=tmp_path / "live", room=ROOM,
                config=recorded_config,
                now=datetime.fromtimestamp(before_ms / 1000, tz=UTC),
                overrides={}, policy=POLICY, identity=IDENTITY,
                environment=environment,
                graph_read_timeout_seconds=snap.OFFLINE_GRAPH_READ_TIMEOUT_SECONDS,
            ))
            controls.default_mode = "normal"
            try:
                await live.deps.audit.append(message=NormalizedMessage(
                    platform=ROOM[0], conversation_id=ROOM[1],
                    conversation_type="group", sender_id="+852111",
                    sender_name="Miles", timestamp=before_ms - 60_000,
                    body="still deciding between friday and saturday",
                    raw={}), person_id="miles_novak")
                tag_id = await live.deps.audit.append(
                    message=tag, person_id="miles_novak")
                engine = create_sql_engine(url)
                try:
                    # The room's open position is a graph claim now — what the
                    # turn's `standing` carries (design/cognition/
                    # context.md's migration table).
                    await _graph_seed(engine, live.unit, ROOM[1], at_ms=before_ms)
                    # The deployment's own start records what it loaded; a
                    # snapshot at --at names these loads or refuses.
                    async with engine.connect() as conn:
                        clock = (await conn.execute(
                            sa.text("SELECT clock_timestamp()"))).scalar_one()
                    at = clock + timedelta(seconds=60)
                    loaded_at = at - timedelta(seconds=30)
                    revisions = SqlRevisionStore(engine)
                    for file, path in (
                            ("config.toml", recorded_config),
                            ("policy.toml", recorded_dir / "policy.toml"),
                            ("identity.toml", recorded_dir / "identity.toml")):
                        content = path.read_text(encoding="utf-8")
                        if file == "config.toml":
                            content += recorded_extra
                        await revisions.record_config(
                            file=file, path=str(path), content=content,
                            loaded_at=loaded_at, hostname="generated-host")
                finally:
                    await engine.dispose()
                now = datetime.fromtimestamp(before_ms / 1000, tz=UTC)
                recorded = await render_tag_blocks(
                    live, message=tag, now=now, row_id=tag_id)
            finally:
                await _close(live)
        prefill_text = "\n".join(recorded.values())

        monkeypatch.setattr(
            snap, "sandbox_as_of",
            functools.partial(sandbox_as_of, template=pg_template))
        args = SimpleNamespace(
            source=url, at=at.isoformat(), message_id=tag_id,
            prefill_text=prefill_text, services=str(services_path),
            workdir=str(tmp_path / "snap"), set=[])
        controls.default_mode = restore_read
        if legacy_authority_url is not None:
            await seed_legacy_hidden_message(legacy_authority_url, tag_id)
        monkeypatch.setenv("NORA_EVAL_REVOCATION_AUTHORITY_URL", legacy_authority_url or url)
        rc = await snap._main(args)
        controls.default_mode = "normal"
        out, err = capsys.readouterr()
        return SimpleNamespace(
            rc=rc, out=out, err=err, controls=controls, recorded=recorded)


def _compared_line(out: str) -> str:
    return next(line for line in out.splitlines() if line.startswith("compared:"))


async def test_the_block_gate_runs_the_migrated_path_end_to_end(
    pg_admin, pg_template, tmp_path, monkeypatch, evaluation_config, capsys,
) -> None:
    result = await _run_block_gate(
        pg_admin, pg_template, tmp_path, monkeypatch, evaluation_config, capsys)
    out = result.out
    assert result.rc == 0, out
    assert "transcript" in result.recorded
    compared = _compared_line(out)
    assert "(none)" not in compared
    # The seeded room position must be among the compared blocks: a
    # transcript-only comparison cannot pass this gate.
    assert "standing" in compared
    assert "EQUAL" in out.splitlines()[-1]

    # Canonical evidence: the run started and settled inside
    # `RunEvidence`, and the render dispatched no model call at all.
    root = os.environ["NORA_EVAL_EXCHANGES"]
    newest = Path(max(
        (os.path.join(root, d) for d in os.listdir(root)),
        key=os.path.getmtime))
    events = read_events(newest)
    kinds = {e.get("kind") for e in events}
    assert "run_started" in kinds
    assert "run_finished" in kinds
    assert "nora.model.request" not in {e.get("name") for e in events}


async def test_the_block_gate_refuses_a_legacy_revoked_message(
    pg_admin, pg_template, empty_pg_url, tmp_path, monkeypatch, evaluation_config, capsys,
) -> None:
    result = await _run_block_gate(
        pg_admin, pg_template, tmp_path, monkeypatch, evaluation_config, capsys,
        legacy_authority_url=empty_pg_url,
    )
    assert "restored " in result.out
    assert result.rc == 2
    assert "is not held at --at" in result.err
    assert "compared:" not in result.out


@pytest.mark.parametrize("unlisted", [False, True], ids=["retired", "unlisted"])
async def test_the_block_gate_only_drops_named_historical_settings(
    unlisted, pg_admin, pg_template, tmp_path, monkeypatch, evaluation_config, capsys,
) -> None:
    extra = '\n[honcho]\nbase_url = "http://generated.invalid"\n'
    if unlisted:
        extra += '\n[unlisted]\nlabel = "generated-private-value"\n'
    result = await _run_block_gate(
        pg_admin, pg_template, tmp_path, monkeypatch, evaluation_config, capsys,
        recorded_extra=extra)
    if unlisted:
        assert result.rc == 2
        assert result.err == "recorded subject refused: unlisted\n"
        assert "compared:" not in result.out
    else:
        assert result.rc == 0, result.err
        assert "standing" in _compared_line(result.out)
        assert result.out.splitlines()[-1] == "EQUAL"


@pytest.mark.parametrize("leg", ("recorded", "restore"))
async def test_a_slow_graph_read_finishes_within_the_offline_deadline(
    leg, pg_admin, pg_template, tmp_path, monkeypatch, evaluation_config, capsys,
) -> None:
    result = await _run_block_gate(
        pg_admin, pg_template, tmp_path, monkeypatch, evaluation_config, capsys,
        recorded_read="slow" if leg == "recorded" else "normal",
        restore_read="slow" if leg == "restore" else "normal")
    assert result.rc == 0, result.out
    compared = _compared_line(result.out)
    assert "standing" in compared
    assert "UNAVAILABLE" not in result.out
    assert "EQUAL" in result.out.splitlines()[-1]
    assert len(result.controls.assemblers) == 2
    assert result.controls.timeout_seconds == [
        snap.OFFLINE_GRAPH_READ_TIMEOUT_SECONDS,
        snap.OFFLINE_GRAPH_READ_TIMEOUT_SECONDS,
    ]
    expected = (_SLOW_READ_SECONDS if leg == "recorded" else 0.0,
                _SLOW_READ_SECONDS if leg == "restore" else 0.0)
    assert tuple(control.advanced_seconds for control in result.controls.assemblers) == expected


async def test_a_never_resolving_restore_read_fails_the_gate(
    pg_admin, pg_template, tmp_path, monkeypatch, evaluation_config, capsys,
) -> None:
    result = await _run_block_gate(
        pg_admin, pg_template, tmp_path, monkeypatch, evaluation_config, capsys,
        restore_read="never")
    assert result.rc != 0, result.out
    assert re.search(
        r"UNAVAILABLE: .*standing\(restore: graph_read_timeout\)", result.out)
    assert "NOT EQUAL" in result.out.splitlines()[-1]
    assert len(result.controls.assemblers) == 2
    assert result.controls.assemblers[0].advanced_seconds == 0.0
    assert (result.controls.assemblers[1].advanced_seconds
            > snap.OFFLINE_GRAPH_READ_TIMEOUT_SECONDS)
