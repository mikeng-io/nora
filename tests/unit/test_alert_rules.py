"""Alert selectors refer to the SDK instruments and log fields that feed them."""

import re
from pathlib import Path

import yaml
from opentelemetry.instrumentation.system_metrics import SystemMetricsInstrumentor

from tests.unit.obs.test_metric_names import _OUTCOME_COUNTERS, declared_instruments
from tests.unit.test_compose_otel import DAEMONS, PYTHON_SERVICES

ROOT = Path(__file__).resolve().parents[2]
SIGNOZ = ROOT / "deploy/signoz"
RULES = {
    rule["name"]: rule
    for rule in yaml.safe_load((SIGNOZ / "alerts/rules.yaml").read_text())["rules"]
}
_DECLARATION = re.compile(
    r'\b(?:create_\w+|create[A-Z]\w+|Int64ObservableGauge)\(\s*["\'](nora\.[^"\']+)'
)
_QUOTED_METRIC = re.compile(r'\{\s*"([\w.]+)"\s*[,}]')
_NAME_MATCHER = re.compile(r'__name__\s*!?=\s*"([\w.]+)"')
_BARE_METRIC = re.compile(r'(?<!["\w.])(?:[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+|up|\w+_total)\b')


def test_every_rule_names_a_declared_instrument_or_log_source():
    sources = [
        *(ROOT / "nora").rglob("*.py"),
        *(ROOT / "deploy/whatsapp-bridge").glob("*.js"),
        *(ROOT / "deploy/instagram-bridge/internal").rglob("*.go"),
    ]
    declared = {name for path in sources for name in _DECLARATION.findall(path.read_text())}

    python_bootstrap = (ROOT / "nora/obs/bootstrap.py").read_text()
    assert "SystemMetricsInstrumentor().instrument()" in python_bootstrap
    assert "process.memory.usage" in SystemMetricsInstrumentor()._config
    # Stock instruments from runtime-node and Go runtime's Start.
    node_bootstrap = (ROOT / "deploy/whatsapp-bridge/instrumentation.mjs").read_text()
    assert re.search(r'OTEL_NODE_ENABLED_INSTRUMENTATIONS.*[,\']runtime-node[,\']', node_bootstrap)
    go_bootstrap = (ROOT / "deploy/instagram-bridge/internal/observability/observability.go")
    assert "runtime.Start(runtime.WithMeterProvider(mp))" in go_bootstrap.read_text()
    declared.update(
        ("process.memory.usage", "nodejs.eventloop.utilization", "go.goroutine.count",
         "otelcol_process_uptime")
    )
    ingester = yaml.safe_load((SIGNOZ / "deployment/ingester/ingester.yaml").read_text())
    assert ingester["service"]["telemetry"]["resource"]["service.name"] == "signoz-ingester"
    assert "periodic" in ingester["service"]["telemetry"]["metrics"]["readers"][0]

    for name, rule in RULES.items():
        query = rule["query"]
        if rule.get("signal") == "logs":
            assert name == "SessionProbeAlert"
            source = (ROOT / "nora/infra/social/session_probe/alerts.py").read_text()
            assert 'extra={"alert":' in source
            assert "resources_string['service.name'] = 'nora-session-probe'" in query
            assert "has(attributes_string, 'alert')" in query
            continue
        metrics = set(_QUOTED_METRIC.findall(query)) | set(_NAME_MATCHER.findall(query))
        assert metrics and metrics <= declared, (name, metrics - declared)
        assert not any(metric.endswith("_total") or metric == "up" for metric in metrics), name
        assert not _BARE_METRIC.search(re.sub(r'"[^"]*"', '""', query)), name

    target_down = RULES["TargetDown"]["query"]
    targets = re.findall(
        r'absent_over_time\(\{"([^"]+)", "service.name"="([^"]+)"\}\[5m\]\)', target_down,
    )
    assert len(targets) == len(DAEMONS)
    assert {(metric, name) for metric, name in targets} == {
        *(("process.memory.usage", name) for name in PYTHON_SERVICES),
        ("nodejs.eventloop.utilization", "whatsapp-bridge"),
        ("go.goroutine.count", "instagram-bridge"),
    }
    assert RULES["BridgeSessionDisconnected"]["query"] == (
        '{"nora.bridge.session.state", state="connected"}'
    )
    unavailable = RULES["UnavailableOutcomes"]["query"]
    assert re.search(
        r'label_replace\(\s*\{outcome="unavailable", "service.namespace"="nora", '
        r'__name__!="nora.computer.calls"\}', unavailable,
    )
    counters = {name for _, _, name, method in declared_instruments() if method == "add"}
    assert counters.issuperset(_OUTCOME_COUNTERS)
