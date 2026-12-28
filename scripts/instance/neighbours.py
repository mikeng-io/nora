"""Tell each agent of the others: a marked block at the end of its `config.toml`, which its public
door reads as it starts. A name and an address, and nothing else of another agent."""

from __future__ import annotations

import tomllib
from pathlib import Path

from . import files
from .docker import docker, server
from .record import Agent, Installation, RefusedError, write_private

_BEGIN = "# --- the other agents here, written by `nora instance` ---"
_END = "# --- end of the other agents ---"


def called(agent: Agent) -> str:
    """By the seed, which its operator may have changed, or else by the name it has at the host."""
    try:
        return files.check_called(files.name_in_seed(agent))
    except RefusedError:
        return agent.name


def tell_all(home: Installation, image: str) -> list[str]:
    """Write who else is here into every agent's settings, and answer what has to be restarted by
    hand: a first agent whose door this program did not start."""
    wanted = [agent for agent in home.agents() if agent.step == "up" and agent.wanted == "up"]
    everyone = {agent.name: (called(agent), agent.address) for agent in wanted}
    first = files.toml(home.root / "config.toml").get("api", {}).get("public", {})
    has_door = first.get("enabled") is True and "portal_origin" in first
    if has_door:
        everyone["nora"] = ("Nora", first["portal_origin"])
    for agent in wanted:
        others = {name: told for name, told in everyone.items() if name != agent.name}
        if _write(image, agent.folder / "config.toml", others):
            _restart(agent.project)
    others = {name: told for name, told in everyone.items() if name != "nora"}
    if has_door and _write(image, home.root / "config.toml", others) and not _restart(home.project):
        return ["the first agent's public door"]
    return []


def own_part(text: str) -> str:
    """The settings without the block that this program keeps."""
    before, begun, rest = text.partition(_BEGIN)
    return before.rstrip("\n") + "\n" + rest.partition(_END)[2].lstrip("\n") if begun else text


def _accepted(image: str, path: Path, text: str) -> None:
    """Have the release itself read a file before it takes the place of the one that runs."""
    tried = path.with_name(".config.toml.tried")
    write_private(tried, text)
    owner = tried.stat()
    try:
        files.in_image(image, "-m", "nora", "config", "validate", "--config", "/tmp/config.toml",  # noqa: S108
                       step=f"check the new settings in {path.parent}; the old ones stay",
                       options=("--user", f"{owner.st_uid}:{owner.st_gid}", "-v",
                                f"{tried}:/tmp/config.toml:ro"))
    finally:
        tried.unlink()


def _restart(project: str) -> bool:
    door = server(project, "public-door")
    if door:
        docker("restart", "-t", "20", door, step="restart a public door")
    return door is not None


def _write(image: str, path: Path, others: dict[str, tuple[str, str]]) -> bool:
    """Rewrite the block in the same file, for a container holds the file and not its name."""
    if not path.exists():
        return False
    text = path.read_text()
    own = own_part(text)
    block = "".join(
        f"\n[api.instances.{name}]\nname = {files.in_toml(shown)}\nurl = {files.in_toml(url)}\n"
        for name, (shown, url) in sorted(others.items()))
    new = f"{own.rstrip()}\n\n{_BEGIN}\n{block}\n{_END}\n" if others else own
    if new == text:
        return False
    told = tomllib.loads(own)
    if others:
        told.setdefault("api", {})["instances"] = {
            name: {"name": shown, "url": url} for name, (shown, url) in others.items()}
    _accepted(image, path, new)
    files.replace_settings(path, new, told, in_place=True)
    return True
