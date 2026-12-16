"""CI image inputs resolve to a committed digest in the GHCR mirror."""

import re
from pathlib import Path

import pytest
import yaml

from scripts.ci_images import PREFIX, image_for_ci, pinned
from scripts.release_bundle import BUILDS

ROOT = Path(__file__).resolve().parents[2]
COMPOSE_PREFIX = "${NORA_CI_IMAGE_PREFIX:-}"
BUILD_PREFIX = "${NORA_CI_IMAGE_PREFIX}"
HUB_HOSTS = {"docker.io", "registry-1.docker.io", "index.docker.io", "registry.hub.docker.com"}


def on_docker_hub(image: str) -> bool:
    host, slash, _ = image.partition("/")
    return not slash or host in HUB_HOSTS or ("." not in host and ":" not in host)


def test_redis_mirror_matches_deployed_digest():
    services = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"]
    assert pinned("redis:7.4-alpine") == services["redis"]["image"]


def test_ci_fixtures_use_the_inventory_and_keep_their_local_reference(monkeypatch):
    image = (ROOT / "deploy/postgres/image").read_text().strip()
    monkeypatch.delenv("NORA_CI_IMAGE_PREFIX", raising=False)
    assert image_for_ci(image) == image
    monkeypatch.setenv("NORA_CI_IMAGE_PREFIX", PREFIX)
    assert image_for_ci(image) == PREFIX + image
    with pytest.raises(ValueError, match="exact pin"):
        image_for_ci(image.split("@")[0] + "@sha256:" + "0" * 64)
    with pytest.raises(
        ValueError, match=r"\.github/ci-images\.txt, then dispatch Mirror CI images"
    ):
        image_for_ci("unlisted:latest")


@pytest.mark.parametrize("path", (
    "deploy/ory/compose.yaml",
    "deploy/otel-queue-fixture/docker-compose.yml",
))
def test_ci_compose_services_route_hub_images_through_the_mirror(path):
    services = yaml.safe_load((ROOT / path).read_text())["services"]
    refs = [service["image"] for service in services.values() if "image" in service]
    assert refs
    for ref in refs:
        image = ref.removeprefix(COMPOSE_PREFIX)
        if on_docker_hub(image) or ref.startswith(COMPOSE_PREFIX):
            assert ref.startswith(COMPOSE_PREFIX), f"{path} would pull {ref} directly"
            assert image == pinned(image), f"{path}: pin {image} by digest"


def dockerfile_images(path: str):
    stages = {"scratch"}
    for line in (ROOT / path).read_text().splitlines():
        if match := re.match(r"FROM\s+(?:--\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?", line, re.I):
            image, stage = match.groups()
            if image.lower() not in stages:
                yield image
            if stage:
                stages.add(stage.lower())
        elif match := re.match(r"COPY .*?--from=(\S+)", line, re.I):
            image = match[1]
            if image.lower() not in stages and not image.isdecimal():
                yield image
        elif match := re.match(r"#\s*syntax\s*=\s*(\S+)", line, re.I):
            yield match[1]


def test_build_inputs_from_docker_hub_have_mirror_pins():
    fixture_recipes = {
        "deploy/http-egress/Dockerfile",
        "deploy/otel-queue-fixture/langfuse-sink/Dockerfile",
        "tests/fixtures/download-egress/Dockerfile",
    }
    for path in sorted(fixture_recipes | {recipe for _, recipe in BUILDS.values()}):
        images = list(dockerfile_images(path))
        assert images, path
        for ref in images:
            image = ref.removeprefix(BUILD_PREFIX)
            if on_docker_hub(image):
                pinned(image)
                if path in fixture_recipes:
                    assert ref.startswith(BUILD_PREFIX), f"{path} would pull {ref} directly"


def test_workflow_containers_use_explicit_non_hub_registries():
    workflows = list((ROOT / ".github/workflows").glob("*.y*ml"))
    actions = list((ROOT / ".github/actions").rglob("action.y*ml"))
    assert workflows and actions
    for path in workflows + actions:
        config = yaml.safe_load(path.read_text())
        for owner in config["jobs"].values() if "jobs" in config else [config["runs"]]:
            refs = [owner.get("container"), *owner.get("services", {}).values()]
            if owner.get("using") == "docker" and owner["image"].startswith("docker://"):
                refs.append(owner["image"].removeprefix("docker://"))
            for step in owner.get("steps", []):
                direct_pull = re.search(
                    r"\bdocker[ \t]+(?:(?:image|container)[ \t]+)?(?:pull|run|create)\b",
                    step.get("run", ""),
                )
                assert not direct_pull, f"{path}: use a CI mirror ref for direct Docker pulls"
                uses = step.get("uses", "")
                if uses.startswith("docker://"):
                    refs.append(uses.removeprefix("docker://"))
            for ref in filter(None, refs):
                image = ref["image"] if isinstance(ref, dict) else ref
                assert not on_docker_hub(image), f"{path}: {image} bypasses the mirror"
                if image.startswith(PREFIX):
                    pinned(image.removeprefix(PREFIX))
