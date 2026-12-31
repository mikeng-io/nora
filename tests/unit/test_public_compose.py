"""The Compose file for a computer of one's own: a profile starts what it names and no more, and
the file keeps in step with the root model, which it repeats and must not disturb."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts.release_bundle import BUILDS, MULTI_ARCH, released_services
from tests.unit.test_installed_ory import DOCKER_CLI

ROOT = Path(__file__).resolve().parents[2]
PUBLIC = ROOT / "deploy/public/compose.yaml"
CORE = {"db", "nora"}
PORTAL = {"public-door", "portal", "portal-relay", "portal-issuer", "ory-provision",
          "kratos-migrate", "kratos", "hydra-provision", "hydra-migrate", "hydra"}
#: What the root model gives a service and this file does not, each with its reason.
LEFT_OUT = {
    # Parts that only a release host's wrapper adds.
    "SOCIAL_BRIDGE_CREDENTIAL", "NORA_SOCIAL_WRITE_TOKEN", "NORA_SOCIAL_ACTION_SECRET"}


def compose(*command: str, profiles: tuple[str, ...] = (), **env: str) -> str:
    chosen = [word for profile in profiles for word in ("--profile", profile)]
    # Nothing of this machine's own settings: a COMPOSE_PROFILES of its would add services.
    clean = {name: os.environ[name] for name in ("PATH", "HOME") if name in os.environ}
    done = subprocess.run(  # noqa: S603 -- fixed Compose CLI
        ["docker", "compose", "-f", str(PUBLIC), "--env-file",
         str(PUBLIC.with_name(".env.example")), *chosen, *command],
        env={**clean, **env}, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    return done.stdout


def written() -> dict:
    return yaml.safe_load(PUBLIC.read_text())


def root() -> dict:
    return yaml.safe_load((ROOT / "docker-compose.yml").read_text())


def names(environment: list[str] | dict) -> set[str]:
    return {entry.partition("=")[0] for entry in environment}


@DOCKER_CLI
@pytest.mark.parametrize(("profiles", "added"), [
    ((), set()),
    (("discord",), {"bridge-projection", "discord-bridge"}),
    (("telegram",), {"bridge-projection", "telegram-bridge"}),
    (("whatsapp",), {"bridge-projection", "whatsapp-bridge", "whatsapp-storage"}),
    (("signal",), {"bridge-projection", "signal-bridge"}),
    (("portal",), PORTAL),
    (("discord", "portal"), {"bridge-projection", "discord-bridge"} | PORTAL),
], ids=["none", "discord", "telegram", "whatsapp", "signal", "portal", "discord+portal"])
def test_a_profile_starts_what_it_names_and_nothing_else(profiles, added):
    compose("config", "--quiet", profiles=profiles)
    assert set(compose("config", "--services", profiles=profiles).split()) == CORE | added


@DOCKER_CLI
def test_every_port_is_this_computers_own_and_every_file_of_the_host_is_read_only():
    services = json.loads(compose("config", "--format", "json", profiles=("*",)))["services"]
    assert set(services) == set(written()["services"])
    ports = {name: port["host_ip"] for name, one in services.items()
             for port in one.get("ports", [])}
    assert ports == {"nora": "127.0.0.1", "portal-relay": "127.0.0.1"}
    mounts = [mount for one in services.values() for mount in one.get("volumes", [])]
    binds = [mount for mount in mounts if mount["type"] == "bind"]
    assert binds and all(
        mount["read_only"] and mount["bind"] == {"create_host_path": False} for mount in binds)


@DOCKER_CLI
def test_another_registry_and_release_reach_every_image_of_noras():
    services = json.loads(compose(
        "config", "--format", "json", profiles=("*",),
        NORA_IMAGE_REGISTRY="ghcr.io/example/nora-", NORA_TAG="v1.2.3"))["services"]
    images = {one["image"] for one in services.values()}
    assert {image for image in images if "nora-" in image} == {
        f"ghcr.io/example/nora-{name}:v1.2.3" for name in BUILDS}


def test_only_firecrawl_asks_for_more_than_docker_engine_24():
    model = written()
    isolated = {name for name, network in model["networks"].items()
                if (network or {}).get("driver_opts")}
    assert isolated == {"firecrawl"}
    on_it = {name: one["profiles"] for name, one in model["services"].items()
             if "firecrawl" in one.get("networks", [])}
    assert on_it and all(profiles == ["firecrawl"] for profiles in on_it.values())
    assert "start_interval" not in PUBLIC.read_text()  # Engine 25
    assert not any("build" in one or "container_name" in one for one in model["services"].values())


def test_an_image_of_one_kind_alone_says_so():
    services = written()["services"]
    of_nora = {name: one for name, one in services.items() if name in BUILDS}
    assert set(of_nora) == set(BUILDS)
    assert {name for name, one in of_nora.items() if one.get("platform") == "linux/amd64"
            } == set(BUILDS) - set(MULTI_ARCH)


def test_what_the_root_model_runs_and_tells_its_services_is_here_too():
    ours, model = written()["services"], root()
    theirs = released_services(model)
    assert set(theirs) - {"call-host"} <= set(ours)
    told = {name: names(one.get("environment", [])) for name, one in theirs.items() if name in ours}
    assert {name: missing for name, env in told.items() if (
        missing := env - names(ours[name].get("environment", {})) - LEFT_OUT)} == {}
    for name, one in theirs.items():
        if name in ours and "@sha256:" in one.get("image", "") and name != "firecrawl-relay":
            assert ours[name]["image"] == one["image"], name


def test_orys_files_are_the_root_models_word_for_word():
    model = root()
    theirs = {**model["x-nora-ory"]["configs"], **model["x-nora-issuer"]["configs"]}
    assert written()["configs"] == theirs
    for part in ("x-nora-ory", "x-nora-issuer"):
        for name, one in model[part]["services"].items():
            if "image" in one:
                assert written()["services"][name]["image"] == one["image"], name


def test_the_root_model_keeps_its_own_project_and_takes_its_clock_from_the_host():
    assert "name" not in root() and written()["name"] == "nora-public"
    clocks = {name: dict(entry.split("=", 1) for entry in one["environment"]).get("TZ")
              for name, one in root()["services"].items()
              if isinstance(one.get("environment"), list)}
    assert {name: zone for name, zone in clocks.items() if zone} == dict.fromkeys(
        ("nora", "presence", "analytics"), "${TZ:-UTC}")
