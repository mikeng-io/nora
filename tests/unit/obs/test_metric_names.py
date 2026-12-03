"""The service metric vocabulary as declared in production code."""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
_EXCLUDED = {"whatsapp-bridge", "instagram-bridge", "signoz"}
INSTRUMENTS = {
    "create_counter": "add",
    "create_gauge": "set",
    "create_histogram": "record",
    "create_up_down_counter": "add",
    "create_observable_gauge": None,
}

# Existing operation spans supply these RED measurements.
SPAN_RED = {
    "nora.llm.latency": "GenAI agent invocation",
    "nora.llm.stop.reason": "GenAI agent invocation",
    "nora.overhead": "turn with GenAI children",
    "nora.dream.run": "Dreamer adaptor pass",
    "nora.debrief": "debrief",
    "nora.speech.format.duration": "GenAI chat",
    "nora.relevance.gate.duration": "relevance_gate",
    "nora.relevance.gate.errors": "relevance_gate",
    "nora.bridge.stage": "process or settle stream",
    "nora.media.comprehension.duration": "media.comprehend",
}


def production_modules():
    for root in ("nora", "deploy"):
        for path in sorted((ROOT / root).rglob("*.py")):
            relative = path.relative_to(ROOT)
            if _EXCLUDED.intersection(relative.parts) or relative.parts[:2] == ("nora", "testing"):
                continue
            module = ".".join(relative.with_suffix("").parts)
            yield module, ast.parse(path.read_text(), filename=str(path))


def declared_instruments():
    for module, tree in production_modules():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Assign | ast.Expr) or not isinstance(node.value, ast.Call):
                continue
            fn = node.value.func
            if not isinstance(fn, ast.Attribute) or fn.attr not in INSTRUMENTS:
                continue
            method = INSTRUMENTS[fn.attr]
            variable = ""
            if isinstance(node, ast.Assign):
                (target,) = node.targets
                assert isinstance(target, ast.Name), (module, node.lineno)
                variable = target.id
            else:
                assert method is None, (module, node.lineno)
            assert node.value.args and isinstance(node.value.args[0], ast.Constant)
            yield module, variable, node.value.args[0].value, method


def test_every_instrument_name_follows_the_contract():
    declarations = list(declared_instruments())
    names = [name for _, _, name, _ in declarations]
    assert "nora.silent.failures" in names
    assert all(re.fullmatch(r"nora(?:\.[a-z][a-z0-9]*){2,}", name) for name in names), [
        name for name in names if not re.fullmatch(r"nora(?:\.[a-z][a-z0-9]*){2,}", name)
    ]
    assert len(names) == len(set(names))


def test_no_instrument_duplicates_span_red():
    active = {name for _, _, name, _ in declared_instruments()}
    assert active
    operations = {
        "nora." + node.args[0].value.replace("_", ".").replace(":", ".")
        for _, tree in production_modules()
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"start_as_current_span", "start_span"}
        and node.args and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    }
    duplicates = active & SPAN_RED.keys()
    for suffix in (".requests", ".errors", ".duration"):
        duplicates |= {name for name in active if name.endswith(suffix)
                       and name.removesuffix(suffix) in operations}
    assert not duplicates, sorted(duplicates)


_RENAMED_OUTCOME_COUNTERS = {
    "nora.agent.reactions",
    "nora.agent.recall",
    "nora.agent.replies",
    "nora.bridge.inspections",
    "nora.computer.calls",
    "nora.dream.run.outcomes",
    "nora.dream.sample",
    "nora.media.comprehension",
    "nora.media.custody",
    "nora.media.fetch",
    "nora.media.join.outcomes",
    "nora.memory.search",
    "nora.presence.place.reads",
    "nora.presence.reads",
    "nora.reminders.created",
    "nora.room.lookups",
    "nora.speech.transcriptions",
    "nora.sticker.descriptions",
    "nora.tool.calls",
}


def test_three_state_counters_use_outcome(recorded_metrics):
    declared = {
        (module, variable): name for module, variable, name, method in declared_instruments()
        if method == "add" and name in _RENAMED_OUTCOME_COUNTERS
    }
    recorded = {"nora.computer.calls"}
    for module, tree in production_modules():
        imports = {
            alias.asname or alias.name: instrument
            for statement in ast.walk(tree) if isinstance(statement, ast.ImportFrom)
            for alias in statement.names
            if (instrument := declared.get((statement.module, alias.name))) is not None
        }
        assigned_dicts = {
            target.id: statement.value
            for statement in ast.walk(tree)
            if isinstance(statement, ast.Assign) and isinstance(statement.value, ast.Dict)
            for target in statement.targets if isinstance(target, ast.Name)
        }
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "add" and isinstance(node.func.value, ast.Name)):
                continue
            variable = node.func.value.id
            name = declared.get((module, variable), imports.get(variable))
            if name is None or name == "nora.computer.calls":
                continue
            attrs = node.args[1]
            if isinstance(attrs, ast.Name):
                attrs = assigned_dicts.get(attrs.id)
            assert isinstance(attrs, ast.Dict), (name, node.lineno)
            keys = {key.value for key in attrs.keys if isinstance(key, ast.Constant)}
            assert "outcome" in keys and not keys & {"status", "result"}, (name, node.lineno)
            recorded.add(name)
    assert recorded == _RENAMED_OUTCOME_COUNTERS

    from nora.app.computer_metrics import ComputerMetrics

    observer = ComputerMetrics(audit_tools=frozenset())
    for outcome in ("ok", "nothing_found", "unavailable"):
        observer.call("read", outcome, True)
    points = [
        (dict(labels), value)
        for (name, labels), value in recorded_metrics.snapshot().items()
        if name == "nora.computer.calls"
    ]
    assert len(points) == 3
    assert {labels["outcome"] for labels, _ in points} == {"ok", "nothing_found", "unavailable"}
    assert all(labels.keys() == {"op", "outcome"} and value == 1 for labels, value in points)
