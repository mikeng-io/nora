import ast
import json
from pathlib import Path

from nora.engagement.context import tag_provenance


def test_trace_attributes_carry_the_provenance_fields(tmp_path):
    from nora.doctrine.loader import DoctrineStore
    from nora.domain.models import NormalizedMessage, TagContext
    from tests.test_doctrine_loader import write

    d = tmp_path / "p"
    d.mkdir()
    write(d, "identity.md", name="soul", order=10, body="x")
    doctrine = DoctrineStore(d, canary="C").get()
    msg = NormalizedMessage("signal", "g1", "group", "+1", "Miles", 1, "hi", {})
    attrs = tag_provenance(TagContext("t1", msg, None, (), (), 0.0), doctrine.sha256)
    assert attrs["nora.tag_id"] == "t1"
    assert attrs["gen_ai.conversation.id"] == "g1"
    assert attrs["nora.doctrine_sha256"] == doctrine.sha256


def test_trace_attributes_never_carry_message_content(tmp_path):
    from nora.doctrine.loader import DoctrineStore
    from nora.domain.models import NormalizedMessage, TagContext
    from tests.test_doctrine_loader import write

    d = tmp_path / "p"
    d.mkdir()
    write(d, "identity.md", name="soul", order=10, body="x")
    msg = NormalizedMessage("signal", "g1", "group", "+1", "Miles", 1, "a private thing", {})
    attrs = tag_provenance(TagContext("t1", msg, None, (), (), 0.0),
                             DoctrineStore(d, canary="C").get().sha256)
    assert "a private thing" not in json.dumps(attrs)


_DOMAIN_NAMES = {
    "agent.prefill", "backfill", "bridge.custody", "bridge.deliver", "bridge.register",
    "comprehend", "dream:cognition", "dreamer", "fire",
    "engagement", "engagement.admission", "engagement.debrief", "engagement.deliver",
    "engagement.invoke", "engagement.turn",
    "ingest", "ingest.audit", "ingest.edit_record", "ingest.edit_target",
    "ingest.external_files", "ingest.gate", "ingest.identity", "ingest.media",
    "ingest.memory_feed", "ingest.quote_target", "ingest.scope", "ingest.stimulus",
    "ingest.touch", "profile-spike", "relevance_gate", "subagent", "summons",
    "summons.read_items", "tool.who_said",
}


def test_every_domain_span_name_is_in_the_contract_set():
    root = Path(__file__).resolve().parents[3]
    declared = set()
    for path in (root / "nora").rglob("*.py"):
        source = path.read_text()
        if "start_as_current_span" not in source or path.name == "eval_evidence.py":
            continue
        for node in ast.walk(ast.parse(source)):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "start_as_current_span"):
                name = node.args[0]
                if isinstance(name, ast.JoinedStr):
                    prefix, destination = name.values
                    assert isinstance(prefix, ast.Constant)
                    assert prefix.value in {"send ", "process ", "settle "}
                    assert isinstance(destination, ast.FormattedValue)
                    continue
                assert isinstance(name, ast.Constant) and name.value in _DOMAIN_NAMES, (
                    f"{path.relative_to(root)}:{node.lineno} {ast.unparse(name)}"
                )
                declared.add(name.value)
    assert declared == _DOMAIN_NAMES


async def test_an_idle_dreamer_tick_exports_no_span(recorded_metrics, monkeypatch, exported_spans):
    from tests.unit.test_dreamer_runtime import _Adaptor, _runtime, _Sink

    class Empty(_Adaptor):
        async def inputs(self, *, key, batch):
            return ""

    sink = _Sink()
    runtime, _metrics = _runtime(monkeypatch)
    outcome = await runtime.run(adaptor=Empty(sink=sink), key="g1", batch=())
    assert outcome.status == "nothing_found"
    assert len(sink.commits) == 1
    assert (
        recorded_metrics.get(
            "nora.dream.run.outcomes", adaptor="test-adaptor", outcome="nothing_found"
        )
        == 1
    )
    assert exported_spans.get_finished_spans() == ()


async def test_a_dreamer_tick_with_a_model_call_exports_one_trace(monkeypatch, exported_spans):
    from tests.unit.test_dreamer_runtime import _Adaptor, _runtime, _Sink

    sink = _Sink()
    runtime, _ = _runtime(monkeypatch, raw='{"observations": [{"term": "a"}]}')
    outcome = await runtime.run(adaptor=_Adaptor(sink=sink), key="g1", batch=())
    assert outcome.status == "ok" and outcome.written == 1
    spans = exported_spans.get_finished_spans()
    (root,) = [span for span in spans if span.parent is None]
    assert root.name == "dreamer"
    assert root.attributes["gen_ai.conversation.id"]
    assert root.attributes["nora.outcome"] == "ok"
    assert {span.context.trace_id for span in spans} == {root.context.trace_id}


async def test_a_failing_stage_marks_its_span_error(recorded_metrics, exported_spans):
    from tests.unit.test_ingest_pipeline import (
        test_an_ingest_that_crashes_still_ends_on_its_own_root,
    )

    await test_an_ingest_that_crashes_still_ends_on_its_own_root(recorded_metrics, exported_spans)
    (media,) = [span for span in exported_spans.get_finished_spans()
                if span.name == "ingest.media"]
    assert media.status.status_code.name == "ERROR"
    assert media.attributes["error.type"] == "RuntimeError"
