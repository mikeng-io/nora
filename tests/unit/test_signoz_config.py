"""The SigNoz deployment config, as declared — the parts whose semantics
invisible tests cannot see but a typo silently breaks:

* `deploy/signoz/alerts/rules.yaml` — the `for: Nm` hold maps to
  `all_the_times` + `min_points` over an UNFILTERED 0/1 series; `for: 0m`
  maps to `last`. A comparison baked into the query produces a filtered
  series that fires on one bad point and never recovers — the defect the
  independent review found, and the reason every rule here is checked by
  name rather than by shape alone.
* `deploy/signoz/deployment/ingester/ingester.yaml` — the collector-side
  cache-key normalization (SDK flat keys → UI dotted keys on model leaves
  only, agent aggregates excluded), the one canonical log source
  (journald CONTAINER_TAG matches, no unscoped filelog) and the native
  severity promotion for declared structured `level`s.
* `deploy/signoz/docker-compose.signoz.yaml` — the owned bridge producers
  carry journald tags matching the receiver's match list.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
RULES = yaml.safe_load((ROOT / "deploy/signoz/alerts/rules.yaml").read_text())["rules"]
INGESTER = yaml.safe_load(
    (ROOT / "deploy/signoz/deployment/ingester/ingester.yaml").read_text())
OVERLAY = yaml.safe_load(
    (ROOT / "deploy/signoz/docker-compose.signoz.yaml").read_text())
COMPOSE = yaml.safe_load(
    (ROOT / "deploy/signoz/deployment/compose.yaml").read_text())
_OWNED_LOG_PRODUCERS = {
    "nora", "presence", "analytics", "bridge-projection",
    "signal-bridge", "discord-bridge", "whatsapp-bridge", "instagram-bridge",
}


def test_bridge_producer_scrapes_use_the_effective_api_bearer():
    jobs = {job["job_name"]: job for job in
            INGESTER["receivers"]["prometheus/nora"]["config"]["scrape_configs"]}
    for platform, port in (("signal", 18090), ("discord", 18093),
                           ("whatsapp", 18081), ("instagram", 18082)):
        job = jobs[platform + "-bridge"]
        assert job["metrics_path"] == "/metrics"
        assert job["authorization"] == {
            "type": "Bearer", "credentials": "${env:NORA_BRIDGE_API_TOKEN}"}
        assert job["static_configs"] == [{"targets": [f"{platform}-bridge:{port}"]}]
    assert "NORA_BRIDGE_API_TOKEN=${NORA_BRIDGE_API_TOKEN:-${NORA_BRIDGE_TOKEN:-}}" in (
        COMPOSE["services"]["ingester"]["environment"])
    assert jobs["bridge-projection"]["static_configs"] == [
        {"targets": ["bridge-projection:8091"]}]
    assert "signoz" in OVERLAY["services"]["bridge-projection"]["networks"]


def test_deployed_strands_spans_have_readable_model_agent_and_tool_contents(monkeypatch, request):
    """Exercise the actual SDK using the deployed environment, not a flag assertion."""
    import json

    import strands.telemetry.tracer as st
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from strands.agent.agent_result import AgentResult
    from strands.telemetry.metrics import EventLoopMetrics

    env = dict(v.split("=", 1) for v in OVERLAY["services"]["nora"].get("environment", []))
    monkeypatch.setenv("OTEL_SEMCONV_STABILITY_OPT_IN",
                       env.get("OTEL_SEMCONV_STABILITY_OPT_IN", ""))
    provider = TracerProvider()
    request.addfinalizer(provider.shutdown)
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
    assert len(RULES) == 25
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
        if "absent(" in query:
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


def test_structured_levels_promote_to_native_severity():
    """The journald chain json-parses `level` into an attribute but only a
    severity_parser promotes it to the FIRST-CLASS fields native filters
    read — without one every row lands as Unspecified(0) and severity
    filters hide real records (collector readback). The operator must run
    after the JSON parse, be confined to records that declared a level, and
    never drop a record it cannot map."""
    ops = INGESTER["receivers"]["journald/nora"]["operators"]
    types = [op["type"] for op in ops]
    sev = next(op for op in ops if op["type"] == "severity_parser")
    assert types.index("severity_parser") > types.index("json_parser")
    assert sev["parse_from"] == "attributes.level"
    # Missing level (unstructured lines, level-less JSON) skips the parse
    # rather than erroring — absent stays absent, never a guessed band.
    assert sev["if"] == "attributes.level != nil"
    # An unmapped level keeps its record; `drop` would lose log lines.
    assert sev.get("on_error", "send") != "drop"
    # The declared set is the app's five stdlib levels (band bases, as
    # nora/obs/logging.py's SEVERITY_NUMBERS emits) plus WARN/FATAL spellings.
    mapping = sev["mapping"]
    assert set(mapping) == {"debug", "info", "warn", "error", "fatal"}

    def words(band: str) -> set[str]:
        declared = mapping[band]
        return {declared} if isinstance(declared, str) else set(declared)

    assert words("debug") == {"DEBUG"}
    assert words("info") == {"INFO"}
    assert words("warn") == {"WARNING", "WARN"}
    assert words("error") == {"ERROR"}
    assert words("fatal") == {"CRITICAL", "FATAL"}


def test_journald_is_the_one_log_source_scoped_to_owned_producers():
    """No filelog receiver: docker json-file logs carry no container name,
    so a glob can never scope them. The journald match list IS the scope —
    every owned producer's tag must be listed, nothing else may be."""
    receivers = INGESTER["receivers"]
    assert not any(name.startswith("filelog") for name in receivers)
    logs = INGESTER["service"]["pipelines"]["logs/containers"]["receivers"]
    assert logs == ["journald/nora"]
    tags = [m["CONTAINER_TAG"] for m in receivers["journald/nora"]["matches"]
            if "CONTAINER_TAG" in m]
    assert set(tags) == _OWNED_LOG_PRODUCERS
    assert any(m.get("SYSLOG_IDENTIFIER") == "nora-session-probe"
               for m in receivers["journald/nora"]["matches"])
    assert {
        "type": "copy", "from": 'attributes["container.name"]',
        "to": 'resource["service.name"]',
    } in receivers["journald/nora"]["operators"]


def test_the_compose_mount_and_overlay_match_the_journald_source():
    """The deployment mounts the journal, not the docker container dir;
    the overlay tags exactly the owned producers the match list names."""
    volumes = COMPOSE["services"]["ingester"]["volumes"]
    assert not any(v.startswith("/var/lib/docker/containers") for v in volumes)
    assert "/var/log/journal:/var/log/journal:ro" in volumes
    tagged = {
        name for name, svc in OVERLAY["services"].items()
        if (svc.get("logging") or {}).get("driver") == "journald"
    }
    assert tagged == _OWNED_LOG_PRODUCERS
    for name in tagged:
        assert OVERLAY["services"][name]["logging"]["options"]["tag"] == name


def test_bridge_cutover_overlay_uses_existing_services_and_reachable_otlp():
    base = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    assert set(OVERLAY["services"]) <= set(base["services"])
    endpoint = "http://signoz-ingester:4318/v1/traces"
    for name in ("signal-bridge", "discord-bridge", "whatsapp-bridge", "instagram-bridge"):
        service = OVERLAY["services"][name]
        assert "signoz" in service["networks"]
        env = dict(entry.split("=", 1) for entry in service.get("environment", []))
        if name == "signal-bridge":
            assert env["NORA_TRACING_ENABLED"] == "true"
            assert env["NORA_TRACING_ENDPOINT"] == endpoint
        elif name != "discord-bridge":
            assert env["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"] == endpoint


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
