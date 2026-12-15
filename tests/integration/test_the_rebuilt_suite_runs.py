"""The offline runner must report an outage on a call and grade an unaddressed line as silent."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from strands_evals import Case
from strands_evals.types.evaluation import EvaluationData

from evals.backbone import (
    ERROR,
    NORA_ERROR,
    NORA_TOKEN,
    PASS,
    MeetsGrader,
    Spec,
    state_of,
)
from nora.subject import Knowledge, NoteSeed
from tests.sandbox_fixtures import embed_graph_source, offline_drive, seed_source

_NO_PROVIDER = {"llm.base_url": "http://127.0.0.1:9/v1"}


def test_route_traces_stay_out_of_the_next_subject(monkeypatch, pytestconfig, capfd):
    from scripts import pytest_gate

    tests = Path(__file__).resolve().parents[1]
    manifest = tests / "fixtures" / "trace_export_isolation.replay"
    _, generation = pytestconfig.stash[pytest_gate._LEASE]
    monkeypatch.setenv("_NORA_PYTEST_GENERATION", generation)
    # A full batch wakes the SDK worker when the route queues its first span.
    monkeypatch.setenv("OTEL_BSP_MAX_EXPORT_BATCH_SIZE", "1")
    monkeypatch.chdir(tests.parent)
    exit_code = pytest_gate.main(["--replay", str(manifest)])
    output = capfd.readouterr()
    assert exit_code == 0, output.out + output.err

_HISTORY = Knowledge(
    transcript=("when is the next Raft update?", "anyway 聽日 lunch 食咩"),  # type: ignore[arg-type]
    standing="The room asked about the Raft update and nobody answered.",
    notes=(NoteSeed(
        title="Raft update", description="whether the update has a date",
        body="nobody knows the date yet", uncertainty="open",
        closing_condition="a date is named", anchor_date=20260901,
    ),),
)


async def _graded(
    *, entry: str, expect: str, clean_pg_url: str, pg_template: str, tmp_path: Any,
    input: str, metadata: dict[str, Any] | None = None,
) -> tuple[Any, dict[str, Any]]:
    source = await seed_source(
        clean_pg_url, tmp_path, _HISTORY, template=pg_template,
    )
    case = Case(
        name=f"probe/{entry}", input=input,
        metadata={"expect": expect, "snapshot": source.snapshot, **(metadata or {})},
    )
    spec = Spec(
        source_url=source.url, revocation_authority_url=source.url,
        entry=entry, overrides=_NO_PROVIDER,
        policy=source.policy, identity=source.identity, template=source.template,
    )
    result = await offline_drive(case, spec)
    data = EvaluationData(
        input=input, actual_output=result["output"],
        actual_environment_state=result["environment_state"], metadata={"expect": expect},
    )
    [out] = MeetsGrader().evaluate(data)
    return out, {
        "error": state_of(data, NORA_ERROR), "token": state_of(data, NORA_TOKEN),
    }


@pytest.mark.asyncio
async def test_a_run_with_no_model_reports_error_not_a_verdict(
    clean_pg_url, pg_template, tmp_path, monkeypatch,
) -> None:
    """The model outage affects only the addressed message."""
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    out, state = await _graded(
        entry="tag", expect="reply", clean_pg_url=clean_pg_url, pg_template=pg_template,
        tmp_path=tmp_path / "called", input="@nora when is the next Raft update?",
        metadata={"mention": True},
    )
    assert out.label == ERROR
    assert state["error"] and "could not obtain the subject" not in state["error"]

    out, state = await _graded(
        entry="tag", expect="silence", clean_pg_url=clean_pg_url, pg_template=pg_template,
        tmp_path=tmp_path / "tag", input="anyway what time is lunch",
    )
    assert out.label == PASS, f"an untagged line engaged her or errored: {out.reason} {state}"


@pytest.mark.asyncio
async def test_a_graph_surface_sandbox_is_indexed_from_the_sources_vectors(
    clean_pg_url, pg_template, tmp_path, monkeypatch, capsys,
) -> None:
    """The graph arm builds each sandbox's index and adopts the source's
    vectors through the SNAPSHOT path, which renumbers every row: matched on
    the embedded input, the sandbox holds every vector it owes. A source
    holding none refuses the draw: ERROR, never a lexical run graded."""
    from nora.subject import GraphIndexRefusedError

    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    source = await seed_source(clean_pg_url, tmp_path, _HISTORY, template=pg_template)
    case = Case(name="probe/graph", input="anyway what time is lunch",
                metadata={"expect": "silence", "snapshot": source.snapshot})
    spec = Spec(
        source_url=source.url, revocation_authority_url=source.url,
        entry="tag", overrides=_NO_PROVIDER,
        policy=source.policy, identity=source.identity, template=source.template,
    )
    # `_drive` raises; `nora_task` turns it into the draw's ERROR.
    import sqlalchemy as sa

    from nora.infra.sql import create_sql_engine
    from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH

    engine = create_sql_engine(source.url)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.delete(GRAPH_SEARCH))
    finally:
        await engine.dispose()
    with pytest.raises(GraphIndexRefusedError, match="under its floor"):
        await offline_drive(case, spec)

    embedded = await embed_graph_source(source.url)
    assert embedded, "positive control: the source owes and holds vectors"
    capsys.readouterr()
    result = await offline_drive(case, spec)
    data = EvaluationData(input="", actual_output=result["output"],
                          actual_environment_state=result["environment_state"])
    assert state_of(data, NORA_ERROR) is None or "memory index" not in str(
        state_of(data, NORA_ERROR))
    line = capsys.readouterr().out
    assert "probe/graph: graph search index:" in line and "0 owed" in line, line
    assert "coverage 1.000" in line, line
    # Not vacuous: nothing owed and nothing held would also read 1.000.
    held = int(line.split("graph search index: ")[1].split(" with a vector")[0])
    assert held >= len(_HISTORY.transcript), line
