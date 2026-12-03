"""A dream run's room key reaches the agent's spans only under a collector-hashed key."""
import re
from pathlib import Path

import yaml

from nora.agent import factory
from tests.unit.test_dreamer_runtime import _Adaptor, _runtime, _Sink

ROOT = Path(__file__).resolve().parents[3]
INGESTER = yaml.safe_load(
    (ROOT / "deploy/signoz/deployment/ingester/ingester.yaml").read_text())


async def test_the_dream_key_on_agent_spans_is_a_hashed_attribute(monkeypatch):
    statements = INGESTER["processors"]["transform/privacy"]["trace_statements"][1]["statements"]
    hashed = set(re.findall(r'SHA256\(String\(attributes\["([^"]+)"\]', "\n".join(statements)))
    seen: list[dict[str, str]] = []
    runtime, _ = _runtime(monkeypatch, raw='{"observations": []}')
    monkeypatch.setattr(
        factory, "create_dream_agent",
        lambda **kw: seen.append(kw["trace_attributes"]) or object())

    await runtime.run(adaptor=_Adaptor(sink=_Sink()), key="c2lnbmFsLWdyb3Vw", batch=())

    assert seen
    for attributes in seen:
        carriers = {k for k, v in attributes.items() if v == "c2lnbmFsLWdyb3Vw"}
        assert carriers and carriers <= hashed, carriers
