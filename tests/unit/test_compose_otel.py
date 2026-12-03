"""The released Compose sends each service's SDK signals to the ingester."""

import hashlib
import json
from pathlib import Path

import yaml

from scripts.release_bundle import BUILDS, REUSE_RECIPES, version_build_args

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
PYTHON_SERVICES = {"nora", "presence", "analytics", "signal-bridge", "discord-bridge",
                   "bridge-projection"}
DAEMONS = PYTHON_SERVICES | {"whatsapp-bridge", "instagram-bridge"}
SEMCONV = "gen_ai_latest_experimental,gen_ai_span_attributes_only,database"


def test_every_service_has_the_otel_block():
    assert COMPOSE["networks"]["signoz"] == {"external": True, "name": "signoz-network"}
    instrumented = set()
    for name, service in COMPOSE["services"].items():
        env = dict(item.split("=", 1) for item in service.get("environment", [])
                   if item.startswith("OTEL_"))
        if env:
            instrumented.add(name)
            assert {"nora", "signoz"} <= set(service["networks"])
            expected = {
                "OTEL_SERVICE_NAME": name,
                "OTEL_EXPORTER_OTLP_ENDPOINT": "http://signoz-ingester:4318",
                "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
            }
            if name in PYTHON_SERVICES:
                expected["OTEL_SEMCONV_STABILITY_OPT_IN"] = SEMCONV
            assert env == expected
        assert service.get("logging", {}).get("driver") != "journald"
    assert instrumented == DAEMONS

    unit = (ROOT / "deploy/session-probe/nora-session-probe.service").read_text()
    assert {line for line in unit.splitlines() if line.startswith("Environment=OTEL_")} == {
        "Environment=OTEL_SERVICE_NAME=nora-session-probe",
        "Environment=OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:14318",
        "Environment=OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf",
        f"Environment=OTEL_SEMCONV_STABILITY_OPT_IN={SEMCONV}",
    }
    command, = [line for line in unit.splitlines() if line.startswith("ExecStart=")]
    assert command.endswith("/deploy/session-probe/entry.py")


def test_every_image_bakes_the_release_version():
    image_services = DAEMONS - {"presence", "analytics"}
    for name in BUILDS:
        args = version_build_args(name, "v7.21.12")
        if name in image_services:
            assert args == ["--build-arg", "NORA_VERSION=v7.21.12"], name
            recipe = (ROOT / BUILDS[name][1]).read_bytes()
            assert 'ARG NORA_VERSION=""' in recipe.decode().splitlines()
            assert (
                "ENV OTEL_RESOURCE_ATTRIBUTES=service.namespace=nora"
                "${NORA_VERSION:+,service.version=${NORA_VERSION}}"
            ) in recipe.decode().splitlines()
            if name != "nora":
                assert REUSE_RECIPES[name] == hashlib.sha256(recipe).hexdigest()
        else:
            assert args == [], name
    for name in ("presence", "analytics"):
        assert COMPOSE["services"][name]["image"] == COMPOSE["services"]["nora"]["image"]


def test_whatsapp_bridge_starts_with_the_instrumentation():
    service = COMPOSE["services"]["whatsapp-bridge"]
    recipe = (ROOT / BUILDS["whatsapp-bridge"][1]).read_text()
    command = service.get("command")
    if command is None:
        command, = (json.loads(line[4:]) for line in recipe.splitlines() if line.startswith("CMD "))
    assert command[:3] == ["node", "--import", "./instrumentation.mjs"]
