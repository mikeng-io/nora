"""graph_commit publishes what its parser admits, and a refusal names the field to repair."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from nora.agent.ports import adapt
from nora.agent.toolkit.spec import _spec
from nora.memory.adapters.tools.intentions import _make_graph_commit
from nora.memory.domain.admission import Refusal
from nora.memory.domain.intention_operations import parse_intention_operation
from nora.obs.metrics import Metrics
from tests.tool_view import _wake_specs
from tests.unit.test_cognitive_graph_admission import PASS

_PERSON = "person-a"
_WHEN = "2099-01-01T00:00:00+00:00"
_ANSWER = {
    "form": "identity_event",
    "value": {"identity_id": _PERSON, "platform": "signal", "room": "group"},
}
_SAYS = {
    "kind": "condition", "form": "identity_event",
    "value": {"identity_id": _PERSON, "platform": "signal", "room": "group", "text": "ready"},
}
#: A valid value for every field an open or revise may publish.
_VALUES: dict[str, object] = {
    "content": "Ask once more if the venue answer does not come.", "form": "achieve",
    "condition": _ANSWER, "drop_when": {"form": "deadline", "value": _WHEN},
    "deadline": _WHEN, "review_time": _WHEN, "delivery": "choose_moment", "trigger": _SAYS,
    "owner": "nora", "owed_to": _PERSON, "rests_on": ["claim-1"],
    "serves": ["intention-parent"], "citations": ["item-1"], "base": "intention-base",
    "rooms": ["signal:group"],
    "about": [{"target": "entity-topic", "reasoning": "deduced", "confidence": "high"}],
}


def _operation(op: str, *, drop: tuple[str, ...] = (), **changes: object) -> dict:
    keys = ("content", "form", "condition", "deadline", "delivery", "trigger", "owner",
            "owed_to", "citations", *(("rooms",) if op == "open" else ("base",)))
    return {"op": op, **{key: _VALUES[key] for key in keys if key not in drop}, **changes}


@pytest.mark.parametrize(("raw", "field"), (
    pytest.param(_operation("open", rooms=["signal:elsewhere"]), "condition.value.room",
                 id="condition-room-is-not-the-delivery-room"),
    pytest.param(_operation("open", trigger={**_SAYS, "value": _ANSWER["value"]}),
                 "trigger.value.text", id="said-trigger-without-text"),
    pytest.param(_operation("open", trigger={k: v for k, v in _SAYS.items() if k != "kind"}),
                 "trigger.kind", id="trigger-without-kind"),
    pytest.param(_operation("open", trigger={"kind": "condition", "form": "deadline",
                                             "value": {"at": _WHEN}}),
                 "trigger.form", id="trigger-with-a-closing-form"),
    pytest.param(_operation("open", trigger={"kind": "condition", "form": "predicate",
                                             "value": {"graph_id": "aggregate-1"}}),
                 "trigger.value.path", id="predicate-trigger-without-path"),
    pytest.param(_operation("open", trigger={"kind": "time", "at": "soon", "zone": "UTC"}),
                 "trigger.at", id="time-trigger-without-an-instant"),
    pytest.param(_operation("revise", drop=("content",)), "content",
                 id="revise-without-content"),
    pytest.param(_operation("revise", rooms=["signal:group"]), "rooms",
                 id="revise-with-rooms"),
))
def test_a_refusal_names_the_field_to_repair(raw: dict, field: str) -> None:
    assert parse_intention_operation(raw, PASS) == Refusal("invalid_field", field)


def _engagement_schema() -> dict:
    tool = adapt(_spec("graph_commit", _make_graph_commit(SimpleNamespace(
        intention_admission=None, metrics=Metrics(),
    ))))
    return tool.tool_spec["inputSchema"]["json"]


@pytest.mark.parametrize(("schema", "operations", "occasion"), (
    pytest.param(lambda: _wake_specs()["graph_commit"]["inputSchema"]["json"],
                 ("WakeOpenOperation", "WakeReviseOperation"), "wake", id="wake"),
    pytest.param(_engagement_schema, ("OpenOperation", "ReviseOperation"), "called",
                 id="engagement"),
))
def test_every_published_open_and_revise_field_is_admitted(schema, operations, occasion) -> None:
    """The parser is admission's field gate: what the schema publishes passes it."""
    definitions = schema()["$defs"]
    for name in operations:
        published = definitions[name]
        assert published["additionalProperties"] is False, name
        op = published["properties"]["op"]["const"]
        raw = {key: _VALUES[key] for key in published["properties"] if key != "op"}
        parsed = parse_intention_operation({"op": op, **raw}, replace(PASS, occasion=occasion))
        assert not isinstance(parsed, Refusal), (name, parsed)
    assert "rooms" not in definitions[operations[1]]["properties"]
