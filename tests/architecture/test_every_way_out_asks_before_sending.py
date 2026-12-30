"""Every way out is on one list, read from the code: who hands something to a platform either asks
Clearance just before it goes, or says why what it sends rests on nothing Nora holds."""

from __future__ import annotations

import ast
import functools
from collections.abc import Iterator
from pathlib import Path

from nora.agent.before_sending import ASKED, RESTS_ON_NOTHING

ROOT = Path(__file__).resolve().parents[2]
#: Never part of a running Nora: stand-ins, and the subject of an eval.
_NOT_RUNNING = ("nora/testing/", "nora/subject/")
#: The port and what carries it to a platform. What the bridges say by themselves is below.
_PLATFORMS = "nora/platform/"
#: The guarded sender, which every builder of a delivery hands its question to.
_DELIVERER = {"nora.agent.guards", "nora.agent.poll_acts"}
_BUILDS = {"nora.engagement.stages.deliver"}
_ACTS = {"send", "react", "poll", "vote"}

#: What a platform's own process says without Nora, none of it from anything she holds.
FROM_THE_PLATFORM = {
    "nora.platform.discord.music_notify": "what the player plays",
    "nora.platform.discord.command_acts": "the answer to a command of the player",
    "nora.platform.signal.consent": "the question whether an account is linked",
}


@functools.cache
def _modules(under: str = "nora/") -> tuple[tuple[str, ast.Module], ...]:
    return tuple(_read(under))


def _read(under: str) -> Iterator[tuple[str, ast.Module]]:
    for path in sorted((ROOT / under).rglob("*.py")):
        name = path.relative_to(ROOT).as_posix()
        if not name.startswith(_NOT_RUNNING):
            yield name.removesuffix(".py").replace("/", "."), ast.parse(path.read_text())


def _calls(tree: ast.AST) -> Iterator[tuple[str, ast.Call]]:
    """Each call by the name it is made by, which begins with `?` on the result of another."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            names, func = list[str](), node.func
            while isinstance(func, ast.Attribute):
                names.append(func.attr)
                func = func.value
            begins = func.id if isinstance(func, ast.Name) else "?"
            yield ".".join((begins, *reversed(names))), node


def _taken_from_an_adapter(tree: ast.Module) -> set[str]:
    """The names in a module that stand for an act of an adapter, as `react = adapter.react`."""
    return {
        target.id for node in ast.walk(tree) if isinstance(node, ast.Assign | ast.AnnAssign)
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        if isinstance(target, ast.Name) and target.id in _ACTS and node.value is not None
        and "adapter" in ast.unparse(node.value)}


def _reaches_the_port(name: str, call: ast.Call) -> bool:
    """A call of the outbound port: by its `target`, or on something that is an adapter."""
    owner, _, act = name.rpartition(".")
    return bool(owner) and act in _ACTS and (
        "adapter" in owner or any(k.arg == "target" for k in call.keywords))


def _ways_out() -> dict[str, list[ast.Call]]:
    """Each module that builds a delivery or calls the port itself, with those it builds."""
    found: dict[str, list[ast.Call]] = {}
    for module, tree in _modules():
        if module.startswith("nora.platform.") or module in _DELIVERER | _BUILDS:
            continue
        taken = _taken_from_an_adapter(tree)
        for name, call in _calls(tree):
            if name in ("deliver.build", "Deliverer"):
                found.setdefault(module, []).append(call)
            elif name in taken or _reaches_the_port(name, call):
                found.setdefault(module, [])
    return found


def test_every_way_out_is_on_the_list_and_nothing_else_is() -> None:
    assert set(_ways_out()) == ASKED | RESTS_ON_NOTHING.keys()
    assert not ASKED & RESTS_ON_NOTHING.keys()


def test_who_asks_hands_the_question_to_every_delivery_it_builds() -> None:
    for module, built in _ways_out().items():
        given = [ast.unparse(k.value) for call in built for k in call.keywords
                 if k.arg == "send_permitted"]
        if module in ASKED:
            assert built and len(given) == len(built), module
            assert not {"True", "False"} & set(given), module
        else:
            assert set(given) <= {"False"}, f"{module} asks, so it belongs to those who ask"


def test_what_a_platform_says_by_itself_is_on_the_list_too() -> None:
    """A send that no request of Nora's caused, found by who it is handed to."""
    found = set()
    for module, tree in _modules(_PLATFORMS):
        for name, _ in _calls(tree):
            if name in ("channel.send", "interaction.followup.send") or (
                    name == "self._sender.send" and module.endswith(".consent")):
                found.add(module)
    assert found == FROM_THE_PLATFORM.keys()
