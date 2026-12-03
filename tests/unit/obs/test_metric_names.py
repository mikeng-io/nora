"""The service metric vocabulary as declared in production code."""

from __future__ import annotations

import ast
import importlib.util
import re
from pathlib import Path
from typing import get_args

from nora.domain.outcomes import Outcome

ROOT = Path(__file__).resolve().parents[3]
_EXCLUDED = {"whatsapp-bridge", "instagram-bridge", "signoz"}
INSTRUMENTS = {
    "create_counter": "add",
    "create_gauge": "set",
    "create_histogram": "record",
    "create_up_down_counter": "add",
    "create_observable_counter": None,
    "create_observable_up_down_counter": None,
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
    for root in ("nora", "deploy", "evals"):
        for path in sorted((ROOT / root).rglob("*.py")):
            relative = path.relative_to(ROOT)
            if _EXCLUDED.intersection(relative.parts) or relative.parts[:2] == ("nora", "testing"):
                continue
            module = ".".join(relative.with_suffix("").parts).removesuffix(".__init__")
            yield module, ast.parse(path.read_text(), filename=str(path))


def _parents(tree):
    return {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}


def _callback_registration(module, call, parents):
    statement = parents[call]
    if not isinstance(statement, ast.Expr):
        return False
    function = parents[statement]
    return (
        module == "nora.app.heartbeat"
        and isinstance(function, ast.FunctionDef)
        and function.name == "publish_tick_age"
        and isinstance(parents[function], ast.Module)
        and call.func.attr == "create_observable_gauge"
        and isinstance(call.func.value, ast.Call)
        and ast.unparse(call.func.value) == "get_meter(__name__)"
        and call.args and ast.unparse(call.args[0]) == "'nora.heartbeat.last.tick.age'"
        and any(k.arg == "callbacks" and ast.unparse(k.value) == "[observe]" for k in call.keywords)
    )


def declared_instruments():
    for module, tree in production_modules():
        parents = _parents(tree)
        for call in ast.walk(tree):
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and call.func.attr in INSTRUMENTS):
                continue
            statement = parents[call]
            variable = ""
            where = (module, call.lineno, ast.unparse(call))
            if isinstance(statement, ast.Assign | ast.AnnAssign):
                assert parents[statement] is tree and statement.value is call, where
                targets = (statement.targets if isinstance(statement, ast.Assign)
                           else [statement.target])
                assert len(targets) == 1 and isinstance(targets[0], ast.Name), where
                variable = targets[0].id
            else:
                assert _callback_registration(module, call, parents), where
            name = call.args[0] if call.args else next(
                (arg.value for arg in call.keywords if arg.arg == "name"), None,
            )
            assert isinstance(name, ast.Constant) and isinstance(name.value, str), where
            yield module, variable, name.value, INSTRUMENTS[call.func.attr]


def instrument_bindings(module, tree, by_module):
    local = {variable: (module, variable) for variable in by_module.get(module, ())}
    namespaces = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for name in node.names:
                if name.asname is not None:
                    namespaces[name.asname] = name.name
        elif isinstance(node, ast.ImportFrom):
            source = node.module or ""
            if node.level:
                package = module.rpartition(".")[0]
                if ROOT.joinpath(*module.split("."), "__init__.py").is_file():
                    package = module
                source = importlib.util.resolve_name("." * node.level + source, package)
            for name in node.names:
                alias = name.asname or name.name
                if name.name in by_module.get(source, ()):
                    local[alias] = source, name.name
                else:
                    namespaces[alias] = f"{source}.{name.name}"
    return local, namespaces


def instrument_key(receiver, local, namespaces):
    if isinstance(receiver, ast.Name):
        return local.get(receiver.id)
    if isinstance(receiver, ast.Attribute) and isinstance(receiver.value, ast.Name):
        origin = namespaces.get(receiver.value.id)
        if origin is not None:
            return origin, receiver.attr
    return None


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


_OUTCOME_COUNTERS = {
    "nora.agent.recall",
    "nora.bridge.inspections",
    "nora.computer.calls",
    "nora.dream.run.outcomes",
    "nora.dream.sample",
    "nora.media.comprehension",
    "nora.media.join.outcomes",
    "nora.memory.feed.outcomes",
    "nora.memory.graph.batches",
    "nora.presence.place.reads",
    "nora.presence.reads",
    "nora.reminders.created",
    "nora.speech.transcriptions",
    "nora.sticker.descriptions",
}


def _scope(node, parents):
    while not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Module):
        node = parents[node]
    return node


def _attribute_dicts(value, parents, module, tree):
    if isinstance(value, ast.Dict):
        yield value
    elif isinstance(value, ast.Name):
        scope = _scope(value, parents)
        for assignment in ast.walk(scope):
            if (_scope(assignment, parents) is scope and isinstance(assignment, ast.Assign)
                    and isinstance(assignment.value, ast.Dict)
                    and any(isinstance(t, ast.Name) and t.id == value.id
                            for t in assignment.targets)):
                yield assignment.value
    elif (module == "nora.app.computer_metrics" and isinstance(value, ast.Call)
          and isinstance(value.func, ast.Name) and value.func.id == "_call_attributes"):
        (helper,) = [n for n in tree.body
                     if isinstance(n, ast.FunctionDef) and n.name == "_call_attributes"]
        for node in ast.walk(helper):
            if isinstance(node, ast.Return):
                assert isinstance(node.value, ast.Dict), (module, node.lineno)
                yield node.value


def _valid_outcome(value, parents, bindings):
    if isinstance(value, ast.Constant):
        return value.value in get_args(Outcome)
    if isinstance(value, ast.IfExp):
        return all(_valid_outcome(v, parents, bindings) for v in (value.body, value.orelse))
    if isinstance(value, ast.Name):
        scope = _scope(value, parents)
        for node in ast.walk(scope):
            if _scope(node, parents) is not scope:
                continue
            if isinstance(node, ast.arg):
                target = node.arg
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                target = node.target.id
            else:
                continue
            annotation = node.annotation
            if (target == value.id and isinstance(annotation, ast.Name)
                    and bindings.get(annotation.id) == "nora.domain.outcomes.Outcome"):
                return True
    return False


def test_three_state_counters_use_outcome(recorded_metrics):
    declared = {}
    by_module = {}
    for module, variable, name, method in declared_instruments():
        if method is not None:
            declared[module, variable] = name
            by_module.setdefault(module, set()).add(variable)

    recorded = set()
    for module, tree in production_modules():
        parents = _parents(tree)
        local, bindings = instrument_bindings(module, tree, by_module)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            name = declared.get(instrument_key(node.func.value, local, bindings))
            if name is None:
                continue
            attributes = next((k.value for k in node.keywords if k.arg == "attributes"),
                              node.args[1] if len(node.args) > 1 else None)
            dictionaries = list(_attribute_dicts(attributes, parents, module, tree))
            where = (name, module, node.lineno)
            if attributes is not None or name in _OUTCOME_COUNTERS:
                assert dictionaries, where
            for attrs in dictionaries:
                assert all(isinstance(k, ast.Constant) and isinstance(k.value, str)
                           for k in attrs.keys), where
                labels = {k.value: v for k, v in zip(attrs.keys, attrs.values, strict=True)}
                if name in _OUTCOME_COUNTERS:
                    assert "outcome" in labels and not labels.keys() & {"status", "result"}, where
                if "outcome" in labels:
                    value = labels["outcome"]
                    assert _valid_outcome(value, parents, bindings), (*where, ast.unparse(value))
                    recorded.add(name)
    assert recorded == _OUTCOME_COUNTERS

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
