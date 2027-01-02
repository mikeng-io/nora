"""`transcript_search` — whole-history attribution through the graph reader."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from nora.agent.egress import scan_identifiers
from nora.agent.room import Room
from nora.agent.tool_deps import (
    MemoryDeps,
    RuntimeDeps,
    ToolCollaborators,
    ToolDeps,
    TurnDeps,
)
from nora.agent.tools import build_tools
from nora.domain.models import TranscriptRow
from nora.obs.metrics import Metrics
from nora.persons import load_persons
from tests.builders import HONG_KONG
from tests.fakes import SinkSender

pytestmark = pytest.mark.anyio

CONV = "g1"
IDENTITY = """
[persons.miles_novak]
first_name = "Miles"
last_name  = "Novak"
aliases = ["Miles"]
[[persons.miles_novak.signal]]
phone = "+85290000101"

[persons.tyler_cortez]
first_name = "Tyler"
last_name  = "Cortez"
aliases = ["阿豹"]
[[persons.tyler_cortez.signal]]
phone = "+85290000102"
"""
def _row(row_id: int, *, sender_id: str, ts: int, body: str, person_name=None,
         sender_name=None, is_nora=False) -> TranscriptRow:
    return TranscriptRow(
        id=row_id, sender_id=sender_id, sender_name=sender_name, ts=ts, body=body,
        is_nora=is_nora, delivery_status="delivered", raw_json=None, person_name=person_name,
    )


WINDOW = (
    _row(1, sender_id="+85290000101", ts=1_000, body="今晚去邊食", person_name="Miles Novak"),
    _row(2, sender_id="+85290000102", ts=2_000, body="收隊先，等陣覆你",
         person_name="Tyler Cortez"),
)
OUT_OF_WINDOW_BODY = "上個禮拜我講過去日本"


class _StoreWithOlderRows:
    def __init__(self) -> None:
        self.calls = []
        self._rows = (
            _row(0, sender_id="+85290000101", ts=500, body=OUT_OF_WINDOW_BODY,
                 person_name="Miles Novak"),
            *WINDOW,
        )

    async def recent(self, *, conversation_id: str, limit: int, as_of_ms=None):
        self.calls.append({"conversation_id": conversation_id, "limit": limit})
        return list(self._rows[-limit:]) if conversation_id == CONV and limit > 0 else []

    async def recent_before(self, *, conversation_id, before_ts, limit, as_of_ms=None):
        rows = await self.recent(conversation_id=conversation_id, limit=len(self._rows),
                                 as_of_ms=as_of_ms)
        bound = min(before_ts, as_of_ms + 1) if as_of_ms is not None else before_ts
        return [row for row in rows if row.ts < bound][-limit:] if limit > 0 else []


class _GraphRetrieval:
    def __init__(self, result: dict) -> None:
        self.result = result
        self.calls = []

    async def transcript_history(self, room, conversation_id, scope, now, words, *, self_name):
        self.calls.append({
            "conversation_id": conversation_id, "scope": scope, "words": words,
            "self_name": self_name,
        })
        return dict(self.result)


def _graph_result(status="ok", hits=(), **extra):
    result = {"status": status, "coverage": "complete", "match_count": len(hits)}
    if hits:
        result["said_by"] = list(hits)
    return {**result, **extra}


@pytest.fixture
def persons(tmp_path):
    path = tmp_path / "identity.toml"
    path.write_text(IDENTITY)
    return load_persons(path)


def _build(persons, *, graph=None, metrics=None, store=None, clock=None):
    metrics = metrics or Metrics()
    store = store if store is not None else _StoreWithOlderRows()
    room = Room(platform="signal", conversation_id=CONV, roster_source=None, persons=persons)
    tools = build_tools(
                deps=ToolDeps(
                    zone=HONG_KONG,
                    turn=TurnDeps(
                        store=store,
                        conversation_id=CONV,
                        conversation_type="group",
                        persons=persons,
                        deliverer=SinkSender(),
                        metrics=metrics,
                        room=room,
                        question="邊個話收隊",
                        context_window=40,
                        transcript=WINDOW,
                    ),
                    collaborators=ToolCollaborators(
                        memory=MemoryDeps(graph_retrieval=graph),
                        runtime=RuntimeDeps(display_name="Nora", clock=clock),
                    ),
                ),
            )
    return {t.tool_name: t for t in tools}, metrics, store


async def _call(tool, **kwargs):
    return await tool._tool_func(**kwargs)


def _statuses(metrics: Metrics) -> dict[str, float]:
    return {
        status: metrics.get("nora_tool_calls_total", tool="transcript_search", status=status)
        for status in ("ok", "partial", "nothing_found", "unavailable")
    }


async def test_transcript_search_names_the_person_who_actually_said_it(persons):
    graph = _GraphRetrieval(_graph_result(hits=[{
        "who": "Tyler Cortez", "line": "收隊先，等陣覆你",
    }]))
    tools, metrics, _ = _build(persons, graph=graph)
    result = await _call(tools["transcript_search"], words="收隊")
    assert result["status"] == "ok"
    assert result["said_by"] == [{"who": "Tyler Cortez", "line": "收隊先，等陣覆你"}]
    assert "Miles Novak" not in str(result)
    assert result["untrusted"] is True
    assert graph.calls[0]["conversation_id"] == CONV
    assert graph.calls[0]["words"] == "收隊"
    assert _statuses(metrics) == {"ok": 1.0, "partial": 0.0, "nothing_found": 0.0,
                                  "unavailable": 0.0}


def test_transcript_search_asks_for_nothing_but_the_words(persons):
    tools, _, _ = _build(persons, graph=_GraphRetrieval(_graph_result()))
    schema = tools["transcript_search"].tool_spec["inputSchema"]["json"]
    assert set(schema["properties"]) == {"words"}
    assert schema["required"] == ["words"]


async def test_empty_words_do_not_match_every_line(persons):
    graph = _GraphRetrieval(_graph_result())
    tools, metrics, _ = _build(persons, graph=graph)
    result = await _call(tools["transcript_search"], words="")
    assert result["status"] == "nothing_found" and result["match_count"] == 0
    assert graph.calls == []
    assert _statuses(metrics)["nothing_found"] == 1.0


async def test_an_identifier_in_the_words_is_not_echoed_back(persons):
    graph = _GraphRetrieval(_graph_result("nothing_found", match_count=0))
    tools, _, _ = _build(persons, graph=graph)
    result = await _call(tools["transcript_search"], words="+85290000101")
    assert result["status"] == "nothing_found"
    assert "asked_about" not in result
    assert scan_identifiers(str(result)) is None


async def test_an_ordinary_phrase_is_echoed_so_two_calls_can_be_told_apart(persons):
    graph = _GraphRetrieval(_graph_result("nothing_found", match_count=0))
    tools, _, _ = _build(persons, graph=graph)
    result = await _call(tools["transcript_search"], words="我請客")
    assert result["asked_about"] == "我請客"


async def test_transcript_search_finds_words_outside_the_rendered_window(persons):
    """The answer is not bounded by the rows rendered into this turn."""
    graph = _GraphRetrieval(_graph_result(hits=[{
        "who": "Miles Novak", "line": OUT_OF_WINDOW_BODY,
    }]))
    tools, _, _ = _build(persons, graph=graph)
    result = await _call(tools["transcript_search"], words=OUT_OF_WINDOW_BODY)
    assert result["status"] == "ok"
    assert result["said_by"] == [{"who": "Miles Novak", "line": OUT_OF_WINDOW_BODY}]
    assert OUT_OF_WINDOW_BODY not in "".join(row.body or "" for row in WINDOW)


async def test_words_nobody_in_the_readable_history_said_are_nothing_found(persons):
    graph = _GraphRetrieval(_graph_result("nothing_found", match_count=0))
    tools, metrics, _ = _build(persons, graph=graph)
    result = await _call(tools["transcript_search"], words="我請客")
    assert result["status"] == "nothing_found"
    assert "said_by" not in result
    assert "did not find" in result["note"]
    assert "never said" in result["note"]
    assert _statuses(metrics)["nothing_found"] == 1.0


async def test_a_bounded_history_scan_is_partial(persons):
    graph = _GraphRetrieval(_graph_result(
        "partial", hits=[{"who": "Tyler Cortez", "line": "收隊先，等陣覆你"}],
        coverage="partial", match_count=None, match_count_at_least=1,
        limit="rows", cause="exact_scan_unfinished",
    ))
    tools, metrics, _ = _build(persons, graph=graph)
    result = await _call(tools["transcript_search"], words="收隊")
    assert result["status"] == "partial"
    assert result["coverage"] == "partial"
    assert result["match_count_at_least"] == 1
    assert result["note"].startswith(
        "There is more than is shown (rows). "
        "Not all of this could be read (exact_scan_unfinished).")
    assert "never that nobody said it" in result["note"]
    assert _statuses(metrics)["partial"] == 1.0


async def test_an_unreadable_history_is_unavailable_never_nothing_found(persons):
    """An unreadable history is not evidence that nobody said it."""
    graph = _GraphRetrieval({"status": "unavailable", "cause": "statement_failed"})
    tools, metrics, _ = _build(persons, graph=graph)
    result = await _call(tools["transcript_search"], words="收隊")
    assert result["status"] == "unavailable"
    assert "said_by" not in result
    assert "couldn't check" in result["note"]
    assert _statuses(metrics)["unavailable"] == 1.0


async def test_an_unwired_graph_reader_is_unavailable(persons):
    tools, metrics, _ = _build(persons, graph=None)
    result = await _call(tools["transcript_search"], words="收隊")
    assert result["status"] == "unavailable"
    assert _statuses(metrics)["unavailable"] == 1.0


async def test_neither_the_words_nor_a_line_reaches_the_collector(persons, exported_spans):
    graph = _GraphRetrieval(_graph_result(hits=[{
        "who": "Tyler Cortez", "line": "收隊先，等陣覆你",
    }]))
    tools, _, _ = _build(persons, graph=graph)
    await _call(tools["transcript_search"], words="收隊")
    for exported in exported_spans.get_finished_spans():
        if exported.name != "tool.transcript_search":
            continue
        rendered = " ".join(str(value) for value in (exported.attributes or {}).values())
        assert "收隊" not in rendered
        assert "等陣覆你" not in rendered
        assert scan_identifiers(rendered) is None


async def test_the_span_records_the_status_and_match_count(persons, exported_spans):
    graph = _GraphRetrieval(_graph_result(hits=[{
        "who": "Tyler Cortez", "line": "收隊先，等陣覆你",
    }]))
    tools, _, _ = _build(persons, graph=graph)
    await _call(tools["transcript_search"], words="收隊")
    spans = [s for s in exported_spans.get_finished_spans() if s.name == "tool.transcript_search"]
    assert len(spans) == 1
    attributes = dict(spans[0].attributes or {})
    assert attributes["nora.tool.status"] == "ok"
    assert attributes["nora.transcript_search.matches"] == 1


async def test_every_non_ok_transcript_search_status_carries_a_note(persons):
    cases = (
        (_GraphRetrieval(_graph_result("nothing_found", match_count=0)), "nothing_found"),
        (_GraphRetrieval({"status": "unavailable"}), "unavailable"),
        (_GraphRetrieval(_graph_result("partial", coverage="partial",
                                       match_count=None, match_count_at_least=0)), "partial"),
    )
    for graph, status in cases:
        tools, _, _ = _build(persons, graph=graph)
        out = await _call(tools["transcript_search"], words="我請客")
        assert out["status"] == status, out
        assert isinstance(out.get("note"), str) and out["note"].strip(), status
        assert "—" not in out["note"] and "–" not in out["note"], status


async def test_transcript_read_still_reaches_the_store(persons):
    """The sibling remains the bounded reader while search delegates history to the graph."""
    graph = _GraphRetrieval(_graph_result("nothing_found", match_count=0))
    tools, _, store = _build(persons, graph=graph)
    missed = await _call(tools["transcript_search"], words=OUT_OF_WINDOW_BODY)
    assert missed["status"] == "nothing_found"
    assert store.calls == [], "transcript_search read the bounded transcript store"
    older = await _call(tools["transcript_read"])
    assert store.calls, "transcript_read did not read the store"
    assert OUT_OF_WINDOW_BODY in [m["body"] for m in older["messages"]]


async def test_transcript_read_says_a_message_was_edited_and_what_it_first_said(persons):
    import dataclasses

    from nora.domain.models import RowEdit

    edited = dataclasses.replace(
        _row(5, sender_id="+85290000101", ts=5_000, body="2 3 4 5 6 7 8",
             person_name="Miles Novak"),
        edit=RowEdit(ts=6_000, was="2 3 4 5 7 8"),
    )
    rows = (*WINDOW, edited)
    clock = lambda: datetime(1970, 1, 1, 1, 0, tzinfo=UTC)  # noqa: E731

    class Store:
        async def recent(self, *, conversation_id, limit, as_of_ms=None):
            return list(rows[-limit:]) if conversation_id == CONV and limit > 0 else []

        async def recent_before(self, *, conversation_id, before_ts, limit, as_of_ms=None):
            return list(rows[-limit:]) if conversation_id == CONV and limit > 0 else []

    tools, _, _ = _build(persons, store=Store(), clock=clock)
    out = await _call(tools["transcript_read"], limit=10)
    last = out["messages"][-1]
    assert last["body"] == "2 3 4 5 6 7 8"
    assert (last["edited"], last["was"]) == ("1970-01-01T08:00+08:00", "2 3 4 5 7 8")
    assert all("edited" not in m and "was" not in m for m in out["messages"][:-1])
    assert "`was`" in out["note"] and "`edited`" in out["note"]
    assert "edited_ts" not in out["note"]

    plain_rows = WINDOW

    class PlainStore:
        async def recent(self, *, conversation_id, limit, as_of_ms=None):
            return list(plain_rows[-limit:]) if conversation_id == CONV and limit > 0 else []

        async def recent_before(self, *, conversation_id, before_ts, limit, as_of_ms=None):
            return list(plain_rows[-limit:]) if conversation_id == CONV and limit > 0 else []

    plain, _, _ = _build(persons, store=PlainStore(), clock=clock)
    unedited = await _call(plain["transcript_read"], limit=10)
    assert unedited["messages"] and "note" not in unedited
