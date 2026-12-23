"""A model client is built in one of the known places, and each of them is handed the limit."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

NORA = Path(__file__).resolve().parents[2] / "nora"

#: What opens a connection to a model, and the only files that may.
BUILDERS = {
    "AsyncOpenAI": {"agent/factory.py"},
    "OpenAI": set(),
    "DashFreeOpenAIModel": {"agent/structured.py"},
    "ReasoningCarryingOpenAIModel": {"agent/factory.py"},
    "OpenAIModel": set(),
    "BedrockModel": set(),
    "BedrockConnection": {"agent/factory.py"},
    "ConverseModel": {"agent/bedrock.py"},
}
#: AWS's model services, and the file that signs in to one.
AWS_MODELS = {"bedrock-runtime": {"agent/bedrock.py"}, "bedrock-agent-runtime": set(),
              "sagemaker-runtime": set()}
#: Paths of model APIs written out by hand, and the file that owns each.
WIRE_PATHS = {"/embedding": {"infra/embedder.py"}, "/embeddings": set(),
              "/chat/completions": set(), "/responses": set(), "/v1/messages": set()}
#: An evaluation's subject and stand-in servers: they spend from their own run budget, or nothing.
NOT_THE_RUNNING_NORA = ("subject/", "testing/")
#: Every function that builds or hands on a client: each call passes `spending`.
HANDED_ON = {
    "BedrockConnection", "ConverseModel", "DashFreeOpenAIModel", "LlamaEmbedder",
    "_AgentCompletionClient", "_direct_describer_clients", "_speech_formatter",
    "build_structured_model", "configured_graph_context", "connect", "create_client",
    "describers", "gate_client", "lane", "reactions", "speaker",
}
#: Calls that gate a client built elsewhere again, for a run budget; its limit stays on it.
REGATED = {"app/raw_clients.py", "agent/web_browse.py"}


def _calls(tree: ast.AST) -> Iterator[tuple[str, ast.Call]]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            yield name, node


def _is_client_call(name: str, call: ast.Call) -> bool:
    """`connect`, `reactions` and `speaker` are common words; only the model ones count."""
    if name == "connect":
        return any(k.arg == "address" for k in call.keywords)
    if name in ("reactions", "speaker"):
        return isinstance(call.func, ast.Attribute)
    return name in HANDED_ON


def offenders(root: Path = NORA) -> list[str]:
    found = []
    for path in sorted(root.rglob("*.py")):
        where = path.relative_to(root).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for name, call in _calls(tree):
            at = f"{where}:{call.lineno} {name}"
            if name in BUILDERS and where not in BUILDERS[name]:
                found.append(f"{at} builds a model client of its own")
            passed = any(
                k.arg == "spending" and "spending" in ast.dump(k.value) for k in call.keywords
            ) or any("spending" in ast.dump(argument) for argument in call.args)
            regated = name == "gate_client" and where in REGATED
            if (_is_client_call(name, call) and not passed and not regated
                    and not where.startswith(NOT_THE_RUNNING_NORA)):
                found.append(f"{at} drops the spending limit")
        for node in () if where.startswith(NOT_THE_RUNNING_NORA) else ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                for value, homes in {**AWS_MODELS, **WIRE_PATHS}.items():
                    if node.value.endswith(value) and where not in homes:
                        found.append(f"{where}:{node.lineno} calls {value} itself")
    return found


def test_every_model_client_is_handed_the_spending_limit():
    assert offenders() == []


def test_a_client_that_goes_round_the_gate_is_found(tmp_path):
    (tmp_path / "new.py").write_text(
        "a = AsyncOpenAI(api_key=k)\n"
        "b = create_client(base_url=u, api_key=k)\n"
        "c = session.client('bedrock-runtime')\n"
        "d = post(base + '/v1/embeddings')\n"
        "e = create_client(base_url=u, api_key=k, spending=None)\n"
        "f = create_client(base_url=u, api_key=k, spending=spending)\n")
    assert sorted(line.split(" ")[0] for line in offenders(tmp_path)) == [
        "new.py:1", "new.py:2", "new.py:3", "new.py:4", "new.py:5"]
