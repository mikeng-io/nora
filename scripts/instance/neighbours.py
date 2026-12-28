"""Who is here: one file that every agent's public door reads whenever it is asked. It has a name
and an address of each. No agent's settings are written for it, and no door starts anew."""

from __future__ import annotations

import json
import os

from . import files
from .docker import inspect, server
from .record import TOLD, Agent, Installation, RefusedError, write_private


def called(agent: Agent) -> str:
    """By the seed, which its operator may have changed, or else by the name it has at the host."""
    try:
        return files.check_called(files.name_in_seed(agent))
    except RefusedError:
        return agent.name


def tell_all(home: Installation) -> None:
    """Write who runs here. Each door leaves itself out, by its own address."""
    here = {agent.name: {"name": called(agent), "url": agent.address} for agent in home.agents()
            if agent.step == "up" and agent.wanted == "up"}
    first = files.toml(home.root / "config.toml").get("api", {}).get("public", {})
    if first.get("enabled") is True and "portal_origin" in first:
        here["nora"] = {"name": "Nora", "url": first["portal_origin"]}
    if os.path.lexists(home.neighbours):
        _let_the_doors_in(home)  # refuses a link before anything is written through it
    write_private(home.neighbours / "agents.json", json.dumps(here, ensure_ascii=False), mode=0o644)
    _let_the_doors_in(home)


def _let_the_doors_in(home: Installation) -> None:
    """Their user is another than the operator. Root does it here, so it follows no link."""
    try:
        folder = os.open(home.neighbours, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise RefusedError(f"{home.neighbours} is not a folder of its own") from None
    try:
        os.fchmod(folder, 0o755)
    finally:
        os.close(folder)


def read_by_the_first(home: Installation) -> bool:
    """Whether the first agent's door, where one runs, has the file."""
    door = server(home.project, "public-door")
    return door is None or TOLD in {
        mount["Destination"] for mount in inspect("container", door)[0]["Mounts"]}
