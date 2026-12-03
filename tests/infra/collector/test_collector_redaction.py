"""Read the pinned collector's file export after sending synthetic OTLP."""

import hashlib
import json
import logging
import time
from pathlib import Path
from uuid import uuid4

import requests
import yaml
from testcontainers.core.container import DockerContainer
from testcontainers.core.image import DockerImage
from testcontainers.core.wait_strategies import ExecWaitStrategy, LogMessageWaitStrategy

ROOT = Path(__file__).resolve().parents[3]
SIGNOZ = ROOT / "deploy/signoz"
PHONE = "+" + "1202" + "555" + "0199"
KEY = "sk-proj-" + "synthetic" * 3
SAFE = "synthetic-positive-control"
IDENTIFIERS = {
    "user.id": 1842,
    "user.name": "synthetic-platform-user",
    "gen_ai.conversation.id": "synthetic-conversation",
    "messaging.message.id": "synthetic-message",
    "account.id": "synthetic-account",
    "discord.guild.id": "synthetic-guild",
    "discord.channel.id": "synthetic-channel",
    "discord.channel.fallback.id": "synthetic-fallback",
    "instagram.fbid": "synthetic-messaging-user",
}
SENSITIVE = {
    "geo.latitude": 12.5,
    "geo.longitude": 34.5,
    "coordinates": "12.5, 34.5",
    "db.password": "synthetic-db-credential",
    "http.request.header.authorization": "synthetic-header",
    "service.api_key": KEY,
}


def _file_config(path: Path) -> None:
    config = yaml.safe_load((SIGNOZ / "deployment/ingester/ingester.yaml").read_text())
    processors = config["processors"]
    signals = ("traces", "logs", "metrics")
    service = config["service"]
    service["extensions"] = []
    service["telemetry"]["metrics"]["readers"][0]["periodic"]["interval"] = 1000
    pipelines = service["pipelines"]
    # Bound the production sampler's wait for this synthetic trace.
    processors["tail_sampling"]["decision_wait"] = "1s"
    processors["batch"]["timeout"] = "100ms"
    for signal in signals:
        pipeline = pipelines[signal]
        pipeline["processors"] = [
            name for name in pipeline["processors"] if name != "signozspanmetrics/delta"
        ]
        pipeline["exporters"] = [f"file/{signal}"]
    service["pipelines"] = {signal: pipelines[signal] for signal in signals}
    active = {name for pipeline in service["pipelines"].values() for name in pipeline["processors"]}
    config["processors"] = {name: processors[name] for name in active}
    config["exporters"] = {
        f"file/{signal}": {
            "path": f"/var/lib/otelcol/storage/{signal}.json", "flush_interval": "100ms",
        }
        for signal in signals
    }
    del config["connectors"], config["extensions"]
    path.write_text(yaml.safe_dump(config))
    path.chmod(0o644)


def _attr(key, value):
    otlp_type = {str: "stringValue", float: "doubleValue", int: "intValue"}[type(value)]
    return {"key": key, "value": {otlp_type: str(value) if type(value) is int else value}}


def _send_canaries(endpoint: str):
    attrs = [_attr(k, v) for k, v in {
        **IDENTIFIERS, **SENSITIVE, "test.marker": SAFE,
        "test.note": f"callback {PHONE} with credential {KEY}",
    }.items()]
    resource = {"attributes": [_attr("service.name", "synthetic-source")]}
    ids = {"traceId": uuid4().hex, "spanId": uuid4().hex[:16]}
    now = time.time_ns()
    span = {
        **ids, "name": "synthetic-span", "attributes": attrs,
        "startTimeUnixNano": str(now), "endTimeUnixNano": str(now + 1),
        "status": {"code": 2},
    }
    record = logging.makeLogRecord({
        "msg": "tag start (tag_id=%s person_id=%s doctrine_sha256=%s doctrine_versions=%s)",
        "args": (SAFE, "synthetic-person", "synthetic-doctrine", ()),
        "gen_ai.conversation.id": IDENTIFIERS["gen_ai.conversation.id"],
        "user.id": IDENTIFIERS["user.id"],
    })
    log = {
        **ids, "timeUnixNano": str(now), "severityNumber": 17,
        "attributes": attrs, "body": {"stringValue": f"{SAFE}: {PHONE} or {KEY}"},
    }
    tag_log = {**log, "body": {"stringValue": record.getMessage()}}
    for signal, body in {
        "traces": {"resourceSpans": [{"resource": resource, "scopeSpans": [{"spans": [span]}]}]},
        "logs": {"resourceLogs": [{
            "resource": resource, "scopeLogs": [{"logRecords": [log, tag_log]}],
        }]},
    }.items():
        response = requests.post(f"{endpoint}/v1/{signal}", json=body, timeout=5)
        response.raise_for_status()
        assert not response.json().get("partialSuccess"), response.text
    return ids


def _export(container, signal, marker):
    path = f"/var/lib/otelcol/storage/{signal}.json"
    ExecWaitStrategy(["grep", "-Fq", marker, path]).with_startup_timeout(15).wait_until_ready(
        container,
    )
    rc, output = container.exec(["cat", path])
    assert rc == 0
    return [json.loads(line) for line in output.splitlines()]


def test_identifiers_hashed_and_coordinates_removed(tmp_path):
    config = tmp_path / "collector.yaml"
    _file_config(config)
    with (
        DockerImage(SIGNOZ / "collector", tag=f"nora-collector-test:{uuid4().hex}",
                    network_mode="host") as image,
        DockerContainer(str(image))
        .with_volume_mapping(str(config), "/collector.yaml", mode="ro")
        .with_env("NORA_DEPLOYMENT_ENVIRONMENT", "synthetic")
        .with_exposed_ports(4318)
        .with_command("--config=/collector.yaml")
        .waiting_for(LogMessageWaitStrategy("Everything is ready").with_startup_timeout(15))
        as collector,
    ):
        endpoint = f"http://{collector.get_container_host_ip()}:{collector.get_exposed_port(4318)}"
        ids = _send_canaries(endpoint)
        traces, = _export(collector, "traces", SAFE)
        logs, = _export(collector, "logs", SAFE)
        metrics = _export(collector, "metrics", "otelcol_process_uptime")

    trace = traces["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    log, tag_log = logs["resourceLogs"][0]["scopeLogs"][0]["logRecords"]
    for row in (trace, log, tag_log):
        assert {key: row[key] for key in ids} == ids
        attrs = {kv["key"]: kv["value"] for kv in row["attributes"]}
        for key, value in IDENTIFIERS.items():
            assert attrs[key] == {"stringValue": hashlib.sha256(str(value).encode()).hexdigest()}
        assert SENSITIVE.keys().isdisjoint(attrs)
        assert attrs["test.marker"] == {"stringValue": SAFE}
        assert attrs["test.note"]["stringValue"].startswith("callback ")
        assert PHONE not in attrs["test.note"]["stringValue"]
        assert KEY not in attrs["test.note"]["stringValue"]
    assert SAFE in log["body"]["stringValue"]
    assert PHONE not in log["body"]["stringValue"]
    assert KEY not in log["body"]["stringValue"]
    tag_body = tag_log["body"]["stringValue"]
    assert tag_body.startswith(f"tag start (tag_id={SAFE} ")
    assert all(str(value) not in tag_body for value in IDENTIFIERS.values())
    assert log["severityNumber"] == 17
    assert any(
        _attr("service.name", "signoz-ingester") in batch["resource"]["attributes"]
        and any(metric["name"] == "otelcol_process_uptime"
                for scope in batch["scopeMetrics"] for metric in scope["metrics"])
        for export in metrics for batch in export["resourceMetrics"]
    )
