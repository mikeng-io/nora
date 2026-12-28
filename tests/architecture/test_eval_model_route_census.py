"""Keep live plan model enumeration tied to Nora's endpoint call sites."""

import ast
from collections import Counter
from pathlib import Path

NORA = Path(__file__).resolve().parents[2] / "nora"
CALLS = {"endpoint", "route_model", "model_endpoint"}
CENSUS = {
    # Commands the operator runs with the model they name; no subject asks them.
    "app/operator_asking.py": {"asking": 1},
    "app/revise_cli.py": {"revise_claims": 1},
    # Which model a key that was given is tried with; no subject has a custody.
    "app/known_services.py": {"tried_model": 1},
    "app/composition_bridge.py": {"runtime": 1},  # only whether there is one
    "app/composition_runtime.py": {"_model_answers": 1},  # the same, for what Status is told
    "app/composition_agent.py": {"backend": 1},
    "app/composition_dreamer.py": {"_dreamer_runtime": 1},
    "app/composition_lesson_check.py": {"independent_judge_model": 2},
    "app/composition_media.py": {"_describe_models": 1},
    "app/composition_models.py": {
        "lane": 1, "lane.model_client_for": 2, "lane.route_model": 1, "source": 1,
        "runners._auto_runner": 1, "runners": 1,
    },
    "app/composition_wake.py": {"build_wake": 1},
    # Holds a chosen model to what it takes; it asks none.
    "app/model_start.py": {"_specs": 5},
    # Only the name the second model's calls are recorded under.
    "app/set_up_steps_api.py": {"SetUpSteps._second_model": 1},
    "app/subagent_wiring.py": {"build_subagent_backend": 1},
    "computer/wire.py": {"browse": 1},
    "conversation/wire.py": {"reactions": 3},
    "media/wire.py": {"describers": 2},
    # The census itself: its two `endpoint` calls enumerate the routes, they dispatch nothing.
    "subject/model_gateway.py": {"subject_model_names": 2},
    "subject/obtain.py": {"model_endpoint": 1},
    "subject/public_summons.py": {"turn": 2},
    "testing/causal_protocol.py": {
        "CausalProtocol.__init__": 5, "CausalProtocol._other_occasion": 5,
    },
    "voice/wire.py": {"_speech_formatter": 3},
}


def _scope(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> str:
    names = []
    while node in parents:
        node = parents[node]
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.append(node.name)
    return ".".join(reversed(names))


def test_live_plan_censuses_model_route_call_sites():
    observed = {}
    for path in NORA.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if not any(name in text for name in CALLS):
            continue
        tree = ast.parse(text)
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        calls: Counter[str] = Counter()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and (
                (isinstance(node.func, ast.Name) and node.func.id in CALLS)
                or (isinstance(node.func, ast.Attribute) and node.func.attr in CALLS)
            ):
                calls[_scope(node, parents)] += 1
        if calls:
            observed[path.relative_to(NORA).as_posix()] = dict(calls)
    assert observed == CENSUS, "reconcile the route changes with subject_model_names"
