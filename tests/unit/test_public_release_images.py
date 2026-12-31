"""What a release publishes for people who run Nora themselves, beside a host's pinned digests:
Telegram's bridge, off until asked for, images for arm64, public tags, and a fork's own registry."""

# ruff: noqa: F811 — importing a pytest fixture and then naming it as a test
# parameter is how a fixture is used.

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests.unit.test_release_deployment import (
    ROOT,
    images,
    load,
    publisher_source,  # noqa: F401 — used by name
    source,
)

TAG = "v7.11.0"


@pytest.fixture
def released(publisher_source, monkeypatch):
    """The checkout of a published release, and each Docker command in place of a registry."""
    bundle, state, git = publisher_source
    git("checkout", "--detach", state["released"])
    git("update-ref", "refs/remotes/origin/master", state["released"])
    asked, plain_api, plain_run, plain_execute = [], bundle.api, bundle.run, subprocess.run
    state.update(latest=TAG, kinds=["amd64", "arm64"], commit=state["released"])

    def api(repository, path, body=None):
        return {"tag_name": state["latest"]} if path == "releases/latest" else plain_api(
            repository, path, body)

    def run(*command):
        if command[0] != "docker":
            return plain_run(*command)
        asked.append(command)
        return json.dumps({"manifests": [
            {"platform": {"architecture": kind}} for kind in state["kinds"]]})

    def execute(command, **kwargs):
        if command[:3] != ["docker", "buildx", "build"]:
            return plain_execute(command, **kwargs)
        asked.append(tuple(command))
        Path(command[command.index("--metadata-file") + 1]).write_text(
            json.dumps({"containerimage.digest": "sha256:" + "c" * 64}))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(bundle, "api", api)
    monkeypatch.setattr(bundle, "run", run)
    monkeypatch.setattr(subprocess, "run", execute)

    def main(operation, *more):
        monkeypatch.setattr(sys, "argv", [
            "release_bundle.py", operation, "--version", TAG, "--source", state["commit"], *more])
        bundle.main()

    return bundle, state, asked, main


def receipts(bundle, commit, *, without=""):
    for part, digest in (("", "a"), ("arm64", "b")):
        folder = Path("release-output") / part
        folder.mkdir(parents=True, exist_ok=True)
        for name in bundle.MULTI_ARCH if part else bundle.BUILDS:
            if f"{part}/{name}" != without:
                (folder / f"{name}.json").write_text(json.dumps({
                    "selection": {"commit": commit, "version": TAG, "channel": "release"},
                    "artifact": {"image": f"{bundle.REGISTRY}{name}@sha256:" + digest * 64}}))


def test_telegram_is_released_behind_its_profile_and_changes_nothing_a_host_runs():
    bundle = load("release_bundle")
    model = source()
    compose, manifest = bundle.render(model, images(bundle), "v8.1.0", "b" * 40)
    bridge = compose["services"].pop("telegram-bridge")
    assert bridge["profiles"] == ["telegram"] and "build" not in bridge
    assert bridge["image"] == images(bundle)["telegram-bridge"]
    assert "telegram-bridge" not in load("komodo_deploy").expected_images(manifest)
    # The host's services, networks and volumes are the root model's.
    assert set(compose["services"]) == set(model["services"])
    assert all(compose[part] == model[part] for part in ("networks", "volumes"))
    # Once somebody opts in, those it talks to know it already; until then each value is empty.
    added = {name: set(compose["services"][name]["environment"])
             - set(model["services"][name]["environment"])
             for name in ("nora", "bridge-projection")}
    assert "TELEGRAM_BRIDGE_CREDENTIAL=${TELEGRAM_BRIDGE_CREDENTIAL:-}" in added["nora"]
    assert all(":-" in entry for entries in added.values() for entry in entries)
    waits = compose["services"]["nora"]["depends_on"].pop("telegram-bridge")
    assert waits["required"] is False
    assert compose["services"]["nora"]["depends_on"] == model["services"]["nora"]["depends_on"]


def test_a_release_from_before_telegram_was_built_can_still_be_followed():
    bundle = load("release_bundle")
    _, previous = bundle.render(source(), images(bundle), "v8.0.0", "b" * 40)
    previous["artifacts"] = {
        name: {"name": name, "image": image, "version": "v8.0.0", "commit": "b" * 40,
               "channel": "release", "inputs": {"external": {} if name != "signal-bridge" else {
                   f"deploy/signal-cli/signal-cli-0.14.7.tar.gz{end}": "d" * 64
                   for end in ("", ".asc")}}}
        for name, image in images(bundle).items() if name != "telegram-bridge"}
    bundle.validate_manifest(previous, previous=True)
    with pytest.raises(ValueError, match="incomplete artifact"):
        bundle.validate_manifest(previous)


def test_only_a_release_selects_arm64_and_never_what_cannot_run_on_it(released):
    bundle, *_ = released
    selected = bundle.select("mikeng-io/nora", "release", TAG, "")
    assert selected["matrix"] == list(bundle.BUILDS)
    assert set(selected["arm64"]) == {
        "nora", "portal", "http-egress", "bridge-projection", "discord-bridge", "telegram-bridge",
        "whatsapp-bridge", "instagram-bridge"}


def test_an_arm64_image_has_a_tag_and_a_cache_of_its_own(released):
    bundle, _, asked, main = released
    main("build", "--image", "telegram-bridge", "--platform", "linux/arm64")
    command = asked[-1]
    assert command[command.index("--platform") + 1] == "linux/arm64"
    assert command[command.index("-t") + 1] == f"{bundle.REGISTRY}telegram-bridge:{TAG}-arm64"
    assert command[command.index("--cache-from") + 1].endswith(":buildcache-linux-arm64")
    with pytest.raises(ValueError, match="not published for linux/arm64"):
        main("build", "--image", "signal-bridge", "--platform", "linux/arm64")


@pytest.mark.parametrize("newest", [True, False])
def test_public_tags_join_both_kinds_and_only_the_newest_release_is_latest(released, newest):
    bundle, state, asked, main = released
    state["latest"] = TAG if newest else "v7.12.0"
    receipts(bundle, state["commit"])
    main("tags")
    made = {command[4].split(":")[0].removeprefix(f"--tag={bundle.REGISTRY}"): command[4:]
            for command in asked if command[3] == "create"}
    assert set(made) == set(bundle.BUILDS)
    tags = [TAG, "latest"] if newest else [TAG]
    for name, words in made.items():
        prefix = f"{bundle.REGISTRY}{name}"
        digests = "ab" if name in bundle.MULTI_ARCH else "a"
        assert list(words) == [*(f"--tag={prefix}:{tag}" for tag in tags),
                               *(f"{prefix}@sha256:" + digest * 64 for digest in digests)]


def test_no_tag_is_moved_while_an_image_is_missing_and_a_half_made_one_is_told(released):
    bundle, state, asked, main = released
    receipts(bundle, state["commit"], without="arm64/portal")
    with pytest.raises(FileNotFoundError):
        main("tags")
    assert asked == []
    receipts(bundle, state["commit"])
    state["kinds"] = ["amd64"]
    with pytest.raises(ValueError, match="lacks an architecture"):
        main("tags")


def test_a_fork_publishes_under_its_own_name_and_never_under_ours(monkeypatch):
    fork = "example/nora"
    with pytest.raises(ValueError, match="its own NORA_IMAGE_REGISTRY"):
        load("release_bundle").require_publisher(fork)
    monkeypatch.setenv("NORA_IMAGE_REGISTRY", "ghcr.io/example/nora-")
    bundle = load("release_bundle")
    bundle.require_publisher(fork)
    pins = {name: image.replace("mikeng-io", "example") for name, image in images(bundle).items()}
    compose, manifest = bundle.render(source(), pins, "v8.1.0", "b" * 40)
    bundle.validate_manifest(manifest)
    assert compose["services"]["nora"]["image"].startswith("ghcr.io/example/nora-nora@sha256:")
    with pytest.raises(ValueError, match="invalid image digest"):  # ours are foreign to it
        bundle.render(source(), images(bundle), "v8.1.0", "b" * 40)
    monkeypatch.setenv("NORA_IMAGE_REGISTRY", "not a registry")
    with pytest.raises(ValueError, match="beginning of an image name"):
        load("release_bundle").require_publisher(fork)


def test_a_hosts_release_waits_for_nothing_that_only_the_public_images_need():
    jobs = yaml.safe_load((ROOT / ".github/workflows/release-images.yml").read_text())["jobs"]
    assert jobs["promote"]["needs"] == ["prepare", "build"]
    assert set(jobs["public-tags"]["needs"]) == {"prepare", "build", "arm64", "promote"}
    assert jobs["arm64"]["runs-on"].endswith("-arm")
    assert jobs["arm64"]["steps"] == jobs["build"]["steps"]
    assert (jobs["build"]["env"]["PLATFORM"], jobs["arm64"]["env"]["PLATFORM"]) == (
        "linux/amd64", "linux/arm64")
    for name in ("arm64", "public-tags"):
        assert jobs[name]["if"].endswith("channel == 'release'")
