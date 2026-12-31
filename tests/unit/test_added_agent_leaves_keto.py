"""An added agent goes from a release with Keto to one without it, and back: what is run, and that
what the earlier one had goes only once the agent is well on the new one."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.instance import files, model
from scripts.instance import release as release_module
from scripts.instance.record import Agent, Installation
from tests.unit.earlier_release import give_keto

ROOT = Path(__file__).resolve().parents[2]
ORY = ("kratos", "hydra")


def _release(home: Installation, *, keto: bool) -> release_module.Release:
    """A release with the parts that every agent has, as far as the order of its steps needs."""
    parts = {name: {"image": name} for name in (
        "nora", "public-door", "portal", "portal-relay", "portal-issuer", "kratos-migrate",
        "hydra-migrate")}
    ory = {name: {"image": name, "healthcheck": {"test": []}} for name in ORY}
    told = {"services": parts, "x-nora-ory": {"services": {"kratos": ory["kratos"]}},
            "x-nora-portal": {"services": {}}, "x-nora-portal-issuer": {"services": {}},
            "x-nora-issuer": {"services": {"hydra": ory["hydra"]}}}
    made = object.__new__(release_module.Release)
    made.home, made.model = home, give_keto(told) if keto else told
    return made


@pytest.fixture
def agent(tmp_path: Path) -> Agent:
    home = Installation(root=tmp_path, project="nora", compose=ROOT / "docker-compose.yml",
                        control=tmp_path / "control", manifest={"version": "v1", "commit": "c"})
    made = Agent(home=home, name="tim", address="https://tim.example", port=1, metrics_port=2,
                 subnet="10.213.0.0/24", step="up")
    made.save()
    (made.folder / "config.toml").write_text("")
    return made


@pytest.fixture
def steps(agent: Agent, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, tuple[str, ...]]]:
    """Every Docker command by its step, over networks that are kept as Docker keeps them."""
    ran: list[tuple[str, tuple[str, ...]]] = []
    networks = {"nora-tim-keto-read"}

    def docker(*words: str, step: str, **_: Any) -> str:
        ran.append((step, words))
        if words[:2] == ("network", "create"):
            networks.add(words[-1])
        if words[:2] == ("network", "rm"):
            networks.remove(words[-1])
        return ""

    for module in (model, release_module):
        monkeypatch.setattr(module, "docker", docker)
        monkeypatch.setattr(module, "labelled", lambda *_: sorted(networks))
        monkeypatch.setattr(module, "inspect", lambda _kind, *names: [{"Id": n} for n in names])
    monkeypatch.setattr(model, "server", lambda *_: None)
    seed = model.seed_file(agent)
    seed.parent.mkdir()
    seed.write_text("")
    for name in ("write_seed", "let_nora_read"):
        monkeypatch.setattr(files, name, lambda *_: None)
    monkeypatch.setattr(files, "secrets_of", lambda _: {"NORA_OWNER_DATABASE_URL": "generated"})
    monkeypatch.setattr(release_module, "_check", lambda *_: None)
    monkeypatch.setattr(release_module, "migrate", lambda *_, **__: None)
    monkeypatch.setattr(release_module, "Postgres", lambda _: SimpleNamespace(
        close_all=lambda: None, let_the_reader_read=lambda _: None))
    monkeypatch.setattr(release_module, "_verifier", lambda: SimpleNamespace(
        clear_unstarted=lambda *_: None,
        verify_services=lambda _, images, **__: ran.append(("verified", tuple(images)))))
    return ran


def test_a_release_without_keto_ends_the_earlier_one_and_frees_its_network(agent, steps):
    release_module.bring_up(agent, _release(agent.home, keto=False))
    names = [step for step, _ in steps]
    ran = dict(steps)
    # Compose itself removes what its file has no more, and the network goes once nobody is on it.
    assert "--remove-orphans" in ran["start"] and "keto" not in ran["start"]
    assert names[names.index("start"):] == ["start", "verified", "remove a network"]
    assert ran["remove a network"] == ("network", "rm", "nora-tim-keto-read")
    assert not {"keto-migrate", "make network keto-read"} & set(names)
    assert "keto" not in json.loads(
        (agent.folder / ".made" / "compose.json").read_text())["services"]


def test_going_back_to_a_release_with_keto_brings_it_back(agent, steps):
    release_module.bring_up(agent, _release(agent.home, keto=False))
    steps.clear()
    release_module.bring_up(agent, _release(agent.home, keto=True))
    names, ran = [step for step, _ in steps], dict(steps)
    assert names.index("make network keto-read") < names.index("keto-migrate") < names.index(
        "start")
    assert "keto" in ran["start"] and "keto" in ran["verified"]
    assert "remove a network" not in names
