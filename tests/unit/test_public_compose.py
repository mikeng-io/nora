"""The Compose file for a computer of one's own: a profile starts what it names and no more, and
the file keeps in step with the root model, which it repeats and must not disturb."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts.komodo_deploy import Issuer
from scripts.release_bundle import BUILDS, MULTI_ARCH, SERVICE_ARTIFACT, released_services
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


#: Made up, for what `.env.example` leaves empty.
MADE_UP = dict.fromkeys(("POSTGRES_PASSWORD", "NORA_BRIDGE_TOKEN", "NORA_BRIDGE_CORRELATION_KEY",
                         "RUSTFS_ROOT_USER", "RUSTFS_ROOT_PASSWORD"), "ab" * 32)


def asked(*command: str, profiles: tuple[str, ...] = (), **env: str
          ) -> subprocess.CompletedProcess[str]:
    chosen = [word for profile in profiles for word in ("--profile", profile)]
    # Nothing of this machine's own settings: a COMPOSE_PROFILES of its would add services.
    clean = {name: os.environ[name] for name in ("PATH", "HOME") if name in os.environ}
    return subprocess.run(  # noqa: S603 -- fixed Compose CLI
        ["docker", "compose", "-f", str(PUBLIC), "--env-file",
         str(PUBLIC.with_name(".env.example")), *chosen, *command],
        env={**clean, **env}, capture_output=True, text=True, check=False)


def compose(*command: str, profiles: tuple[str, ...] = (), **env: str) -> str:
    done = asked(*command, profiles=profiles, **MADE_UP, **env)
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
@pytest.mark.parametrize("empty", MADE_UP)
def test_an_unfilled_example_starts_nothing(empty):
    refused = asked("config", "--quiet", **{**MADE_UP, empty: ""})
    assert refused.returncode != 0 and f"set {empty} in .env" in refused.stderr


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
    kinds = {name: one.get("platform") for name, one in services.items()
             if name in SERVICE_ARTIFACT}
    assert {SERVICE_ARTIFACT[name] for name in kinds} == set(BUILDS)
    assert kinds == {name: None if SERVICE_ARTIFACT[name] in MULTI_ARCH else "linux/amd64"
                     for name in kinds}


def test_each_service_is_started_as_on_a_release_host():
    """Several share an image, which starts none of them by itself."""
    ours, theirs = written()["services"], released_services(root())
    words = ("entrypoint", "command", "working_dir")
    shared = {name for name, image in SERVICE_ARTIFACT.items() if image in ("bridge", "voice")}
    assert shared <= set(ours) & set(theirs)
    for name in shared:
        assert all(word in ours[name] for word in words), name
        assert [ours[name][word] for word in words] == [theirs[name][word] for word in words], name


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


def test_a_service_may_take_no_more_of_the_computer_than_on_a_release_host():
    theirs, ours = released_services(root()), written()["services"]
    model = root()
    for part in ("x-nora-ory", "x-nora-issuer", "x-nora-portal-issuer"):
        for name, one in model[part]["services"].items():
            theirs[name] = {**one, **theirs.get(name, {})}
    limits = {name: {limit: one[limit] for limit in ("mem_limit", "pids_limit") if limit in one}
              for name, one in theirs.items() if name in ours}
    assert limits["public-door"] == {"mem_limit": "2g", "pids_limit": 512}  # they are found
    assert {name: {limit: ours[name].get(limit) for limit in one}
            for name, one in limits.items()} == limits


def test_orys_files_are_the_root_models_word_for_word():
    model = root()
    theirs = {**model["x-nora-ory"]["configs"], **model["x-nora-issuer"]["configs"]}
    assert written()["configs"] == theirs
    for part in ("x-nora-ory", "x-nora-issuer"):
        for name, one in model[part]["services"].items():
            if "image" in one:
                assert written()["services"][name]["image"] == one["image"], name


def test_the_issuer_is_told_the_same_addresses_as_on_a_release_host():
    told = {name: value.replace("${NORA_PORTAL_HOST:-nora.example}", "nora.example")
            for name, value in written()["services"]["hydra"]["environment"].items()
            if name.startswith(("URLS_", "WEBFINGER_"))}
    assert told == Issuer("https://nora.example", "https://nora.example").environment()


def test_the_root_model_keeps_its_project_and_its_clock_where_the_host_names_none():
    assert "name" not in root() and written()["name"] == "nora-public"
    text = (ROOT / "docker-compose.yml").read_text()
    clocks = set(re.findall(r"^ *(?:- )?TZ[=:] ?(\S+)", text, re.M))
    assert clocks == {"${TZ:-Asia/Hong_Kong}"}
    assert {one["environment"]["TZ"] for one in written()["services"].values()
            if "TZ" in one.get("environment", {})} == {"${TZ:-UTC}"}
