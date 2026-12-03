"""Collector pipeline and SigNoz provisioning contracts."""
from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
RULES = yaml.safe_load((ROOT / "deploy/signoz/alerts/rules.yaml").read_text())["rules"]
INGESTER = yaml.safe_load(
    (ROOT / "deploy/signoz/deployment/ingester/ingester.yaml").read_text())
APP_COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
COMPOSE = yaml.safe_load(
    (ROOT / "deploy/signoz/deployment/compose.yaml").read_text())


def test_hashed_custom_identifiers_have_emitters():
    privacy = INGESTER["processors"]["transform/privacy"]["trace_statements"][0]["statements"]
    keys = set(re.findall(r'SHA256\(String\(attributes\["([^"]+)"\]', "\n".join(privacy)))
    semconv = {"user.id", "user.name", "gen_ai.conversation.id", "messaging.message.id"}
    runtimes = ("nora", "deploy/instagram-bridge/internal", "deploy/whatsapp-bridge")
    stdout_sinks = {"logging.py", "observability.go", "obs.js"}
    keys_in_source = set()
    for runtime, extension in zip(runtimes, ("py", "go", "js"), strict=True):
        for path in (ROOT / runtime).rglob(f"*.{extension}"):
            if "node_modules" in path.parts or path.name in stdout_sinks:
                continue
            if not path.name.endswith("_test.go"):
                keys_in_source.update(re.findall(r"""["']([\w.]+)["']""", path.read_text()))
    assert keys - semconv <= keys_in_source


def test_bridge_identifier_keys_are_hashed():
    privacy = INGESTER["processors"]["transform/privacy"]
    logs = "\n".join(privacy["log_statements"][-1]["statements"])
    spans = "\n".join(privacy["trace_statements"][1]["statements"])
    go = (ROOT / "deploy/instagram-bridge/internal/observability/identifiers.go").read_text()
    js = (ROOT / "deploy/whatsapp-bridge/obs.js").read_text()
    go_keys = set(re.findall(r'\b\w+Key\s*=\s*"([^"]+)"', go))
    declaration = js.partition("const logIdentifier =")[2].partition("{")[2].partition("}")[0]
    js_keys = set(re.findall(r"'([\w.]+)'", declaration))
    assert go_keys and js_keys
    hashed_keys = r'SHA256\(String\(attributes\["([^"]+)"\]'
    assert go_keys <= set(re.findall(hashed_keys, spans))
    assert go_keys | js_keys <= set(re.findall(hashed_keys, logs))


def test_ingester_receives_every_signal_over_otlp():
    assert set(INGESTER["receivers"]) == {"otlp"}
    assert set(INGESTER["receivers"]["otlp"]["protocols"]) == {"grpc", "http"}
    service = INGESTER["service"]
    for signal in ("traces", "logs", "metrics"):
        pipeline = service["pipelines"][signal]
        assert pipeline["receivers"] == ["otlp"]
        assert "resource/deployment" in pipeline["processors"]
    assert INGESTER["processors"]["resource/deployment"]["attributes"] == [{
        "key": "deployment.environment.name",
        "action": "insert",
        "value": "${env:NORA_DEPLOYMENT_ENVIRONMENT}",
    }]
    dimensions = INGESTER["processors"]["signozspanmetrics/delta"]["dimensions"]
    assert "deployment.environment.name" in {dimension["name"] for dimension in dimensions}
    reader, = service["telemetry"]["metrics"]["readers"]
    assert reader["periodic"]["exporter"]["otlp"] == {
        "protocol": "grpc", "endpoint": "127.0.0.1:4317", "insecure": True,
    }


def test_tail_policy_keeps_errors_generations_and_late_spans():
    sampling = INGESTER["processors"]["tail_sampling"]
    assert sampling["decision_wait"] == "300s"
    assert sampling["decision_cache"] == {
        "sampled_cache_size": 100000, "non_sampled_cache_size": 100000,
    }
    policies = {p["type"]: p[p["type"]] for p in sampling["policies"]}
    assert policies == {
        "status_code": {"status_codes": ["ERROR"]},
        "ottl_condition": {
            "error_mode": "propagate", "span": ['attributes["gen_ai.operation.name"] != nil'],
        },
        "latency": {"threshold_ms": 30000},
        "probabilistic": {"sampling_percentage": 10},
    }
    assert len(sampling["policies"]) == len(policies)
    trace_processors = INGESTER["service"]["pipelines"]["traces"]["processors"]
    assert trace_processors.index("signozspanmetrics/delta") < trace_processors.index(
        "tail_sampling",
    )


def test_deployed_strands_spans_have_readable_model_agent_and_tool_contents(monkeypatch):
    """Exercise the actual SDK using the deployed environment, not a flag assertion."""
    import json

    import strands.telemetry.tracer as st
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from strands.agent.agent_result import AgentResult
    from strands.telemetry.metrics import EventLoopMetrics

    env = dict(v.split("=", 1) for v in APP_COMPOSE["services"]["nora"].get("environment", []))
    monkeypatch.setenv("OTEL_SEMCONV_STABILITY_OPT_IN",
                       env.get("OTEL_SEMCONV_STABILITY_OPT_IN", ""))
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(st.trace_api, "get_tracer_provider", lambda: provider)
    tracer = st.Tracer()
    messages = [{"role": "user", "content": [{"text": "synthetic input"}]}]
    answer = {"role": "assistant", "content": [{"text": "synthetic output"}]}
    agent = tracer.start_agent_span(messages=messages, agent_name="synthetic")
    model = tracer.start_model_invoke_span(
        messages=messages, model_id="synthetic-model", parent_span=agent,
        system_prompt="synthetic system instructions")
    tracer.end_model_invoke_span(
        model, answer, {"inputTokens": 7, "outputTokens": 3, "totalTokens": 10},
        {"latencyMs": 1}, "end_turn")
    tool = tracer.start_tool_call_span(
        {"name": "synthetic_tool", "toolUseId": "synthetic-call", "input": {"value": 4}},
        parent_span=agent)
    tracer.end_tool_call_span(tool, {
        "toolUseId": "synthetic-call", "status": "success",
        "content": [{"text": "synthetic tool result"}],
    })
    tracer.end_agent_span(agent, AgentResult(
        stop_reason="end_turn", message=answer, metrics=EventLoopMetrics(), state={}))
    spans = {s.name: s for s in exporter.get_finished_spans()}
    for name in ("chat", "invoke_agent synthetic", "execute_tool synthetic_tool"):
        attrs = spans[name].attributes
        assert attrs.get("gen_ai.input.messages"), name
        assert attrs.get("gen_ai.output.messages"), name
        assert json.loads(attrs["gen_ai.input.messages"])
        assert json.loads(attrs["gen_ai.output.messages"])
    model_attrs = spans["chat"].attributes
    assert json.loads(model_attrs["gen_ai.system_instructions"])[0]["content"] == (
        "synthetic system instructions")
    assert model_attrs["gen_ai.usage.input_tokens"] == 7
    assert model_attrs["gen_ai.usage.output_tokens"] == 3
    tool_attrs = spans["execute_tool synthetic_tool"].attributes
    assert json.loads(tool_attrs["gen_ai.input.messages"])[0]["parts"][0]["arguments"] == {
        "value": 4}
    assert "synthetic tool result" in tool_attrs["gen_ai.output.messages"]
    assert spans["chat"].parent.span_id == agent.get_span_context().span_id
    provider.shutdown()

_FOR = re.compile(r"for (\d+)m")
def _comparisons_without_bool(query: str) -> list[str]:
    """PromQL comparisons OUTSIDE label selectors — `{x!="y"}` is a matcher,
    not a filter. Every real comparison must carry `bool`."""
    scrubbed = re.sub(r"\{[^}]*\}", "", query)
    return re.findall(r"[!<>=]=?", scrubbed)


def _by_name(name: str) -> dict:
    return next(r for r in RULES if r["name"] == name)


def test_every_rule_declares_its_hold_or_is_a_page():
    """`for Nm` -> all_the_times + matching window + min_points covering the
    whole window (60s eval step); `for 0m`/no-for -> `last`. The only
    exception is the logs-based probe rule, whose intent is page-on-any."""
    for rule in RULES:
        port = rule["port"]
        hold = _FOR.search(port)
        if rule["name"] == "SessionProbeAlert":
            assert rule["match"] == "at_least_once"
            continue
        if hold is None or hold.group(1) == "0":
            assert rule["match"] == "last", rule["name"]
            assert rule["window"] == "1m", rule["name"]
            continue
        minutes = int(hold.group(1))
        assert rule["match"] == "all_the_times", rule["name"]
        assert rule["window"] == f"{minutes}m", rule["name"]
        # window-seconds/60 + 1 — the full-window coverage `for` enforces.
        assert rule["min_points"] == minutes + 1, rule["name"]


def test_no_query_filters_its_own_condition():
    """A comparison inside the query (without `bool`), a bare `unless`/`and`
    set op, or a bare `absent()` produces a series that exists ONLY while
    bad — one bad point fires, and the last bad point keeps firing after
    recovery. Every compound query must emit an unfiltered 0/1."""
    for rule in RULES:
        if rule.get("signal") == "logs":
            continue  # clickhouse_sql, not promql
        query = rule["query"]
        assert " unless " not in query, rule["name"]
        assert " and " not in query, rule["name"]
        if "absent_over_time(" in query:
            assert "or vector(0)" in query, rule["name"]
        for hit in _comparisons_without_bool(query):
            # Every comparison must carry `bool` — a filtered series is the
            # exact defect under test.
            assert re.search(r"[!<>=]=?\s*bool", query), (
                f"{rule['name']}: comparison {hit!r} without bool")


def test_annotations_never_use_dotted_label_access():
    """`{{ $labels.service.name }}` renders EMPTY — the measured bug; the
    working form for dotted names is `{{ index $labels "service.name" }}`."""
    for rule in RULES:
        for field in ("summary", "description"):
            text = rule.get(field) or ""
            assert not re.search(r"\$labels\.[A-Za-z_]+\.", text), (
                f"{rule['name']}.{field}: dotted label access")


def test_min_points_lands_on_the_rule_condition():
    """The API field placement — condition.requireMinPoints +
    requiredNumPoints, not a threshold field (PostableRule v2alpha1)."""
    import scripts.signoz_provision as prov

    rule = {
        "query": "up", "op": "equal", "target": 0,
        "match": "all_the_times", "window": "5m", "min_points": 6,
        "severity": "critical",
    }
    payload = prov._rule_payload("X", rule, {}, "nora-alerts")
    condition = payload["condition"]
    assert condition["requireMinPoints"] is True
    assert condition["requiredNumPoints"] == 6
    # A `for 0m` rule carries no point requirement.
    rule.pop("min_points")
    rule["match"] = "last"
    payload = prov._rule_payload("X", rule, {}, "nora-alerts")
    assert "requireMinPoints" not in payload["condition"]


def test_the_declared_matches_are_the_backends_five():
    """`min`/`max` look plausible but the pinned threshold evaluator does
    not implement them — the closed set exists so a typo fails HERE."""
    import scripts.signoz_provision as prov

    assert {
        "at_least_once", "all_the_times", "on_average", "in_total",
        "last",
    } == prov._MATCHES


def test_provisioning_refuses_to_upsert_rules_after_an_unreadable_listing(tmp_path, monkeypatch):
    import io
    import json
    import sys

    import scripts.signoz_provision as provision

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SIGNOZ_API_KEY", "synthetic-api-key")
    monkeypatch.delenv("NORA_ALERT_WEBHOOK", raising=False)
    rules = ROOT / "deploy/signoz/alerts/rules.yaml"
    monkeypatch.setattr(sys, "argv", ["signoz_provision", "--rules", str(rules)])
    attempted = []

    def backend(request, *, timeout):
        call = request.get_method(), request.selector
        attempted.append(call)
        payload = {
            ("GET", "/api/v1/channels"): {"data": [{"name": "nora-alerts", "id": "synthetic"}]},
            ("GET", "/api/v2/rules"): {"data": {"unexpected": []}},
        }[call]
        return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(provision.urllib.request, "urlopen", backend)
    assert provision.main() == 2
    assert attempted == [("GET", "/api/v1/channels"), ("GET", "/api/v2/rules")]


def test_cache_keys_are_normalized_only_on_model_leaves():
    """The SDK emits `cache_read_input_tokens`/`cache_write_input_tokens`;
    the UI and signozllmpricing read the DOTTED keys. The aliases must fire
    on leaves and stay off the invoke_agent parent, whose flat usage was
    already moved to gen_ai.agent.usage.* — a second copy would double the
    totals."""
    statements = []
    for stmt in INGESTER["processors"]["transform/normalize_llm"][
            "trace_statements"]:
        statements += stmt["statements"]

    def finds(src: str, dst: str, guard: str) -> bool:
        return any(
            f'set(attributes["{dst}"], attributes["{src}"])' in s
            and guard in s
            for s in statements)

    leaf = 'attributes["gen_ai.operation.name"] != "invoke_agent"'
    assert finds("gen_ai.usage.cache_read_input_tokens",
                 "gen_ai.usage.cache_read.input_tokens", leaf)
    assert finds("gen_ai.usage.cache_write_input_tokens",
                 "gen_ai.usage.cache_creation.input_tokens", leaf)
    agent = 'attributes["gen_ai.operation.name"] == "invoke_agent"'
    # The agent parent keeps its usage under the agent.* namespace — and the
    # FLAT keys are gone from gen_ai.usage.* so nothing reads them twice.
    assert finds("gen_ai.usage.cache_write_input_tokens",
                 "gen_ai.agent.usage.cache_write_input_tokens", agent)
    assert any(
        'delete_key(attributes, "gen_ai.usage.cache_write_input_tokens")' in s
        and agent in s
        for s in statements)


def test_clickhouse_authentication_requires_the_private_password():
    path = ROOT / "deploy/signoz/deployment/telemetrystore/clickhouse/config-0-0.yaml"
    config = yaml.safe_load(path.read_text())
    assert config["users"]["default"]["password"] == {"@from_env": "SIGNOZ_CLICKHOUSE_PASSWORD"}
    for name in ("ingester", "signoz-signoz-0", "signoz-telemetrystore-migrator",
                 "signoz-telemetrystore-clickhouse-0-0"):
        environment = COMPOSE["services"][name]["environment"]
        assert any("${SIGNOZ_CLICKHOUSE_PASSWORD:?" in entry for entry in environment)
    for exporter in ("clickhouselogsexporter", "clickhousetraces", "metadataexporter",
                     "signozclickhousemeter", "signozclickhousemetrics"):
        assert any("${env:SIGNOZ_CLICKHOUSE_PASSWORD}" in str(value)
                   for value in INGESTER["exporters"][exporter].values())
