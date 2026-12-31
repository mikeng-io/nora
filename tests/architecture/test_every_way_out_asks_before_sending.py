"""Every way out is on one list, read from the code: who hands something to a platform either asks
Clearance just before it goes, or says why what it sends rests on nothing Nora holds."""

from __future__ import annotations

import ast
import functools
from collections.abc import Iterator
from pathlib import Path

from nora.agent.before_sending import ASKED, FOR_EVERYBODY, RESTS_ON_NOTHING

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
#: Each call by which something can leave an adapter or a bridge. But for those above, they carry
#: what the ways out handed over, or say nothing to anybody. A new one is looked at before it joins.
_IN_THE_PLATFORMS = {
    "nora.platform.bridge.calls": "self._session.request",
    "nora.platform.bridge.intake": "session.post",
    "nora.platform.bridge.projection": "self._reloads.poll",
    "nora.platform.discord.adapter": "self._reactor.react self._sender.send",
    "nora.platform.discord.bridge_app":
        "bridge._reactor.react bridge._sender.send message.edit",
    "nora.platform.discord.bridge_control":
        "self._delegate.poll self._delegate.react self._delegate.vote",
    "nora.platform.discord.command_acts": "interaction.followup.send message.edit "
        "interaction.response.edit_message interaction.response.send_message",
    "nora.platform.discord.music_notify": "channel.send",
    "nora.platform.discord.poll_action": "bridge._sender.poll",
    "nora.platform.discord.react": "session.request",
    "nora.platform.discord.send": "session.post",
    "nora.platform.signal.adapter": "self._reactor.react self._sender.send",
    "nora.platform.signal.consent": "self._sender.send",
    "nora.platform.signal.directory": "client.call",
    "nora.platform.signal.media": "self._rpc.call",
    "nora.platform.signal.poll": "self._rpc_client.call",
    "nora.platform.signal.react": "self._rpc_client.call",
    "nora.platform.signal.rpc": "session.post",
    "nora.platform.signal.send": "self.send",
    "nora.platform.telegram.bot_api": "session.post",
    "nora.platform.telegram.bridge": "self.api.call",
    "nora.platform.telegram.send": "self._api.call",
    "deploy.signal-bridge.wrapper": "s.post self._reactor.react self._sender.send",
}
_SENDS = {"send", "send_message", "send_file", "reply", "edit", "edit_message", "react",
          "add_reaction", "poll", "vote", "call", "post", "request"}
#: What each that asks hands over as its permit, and the call that puts the question.
_PERMITS = {
    "nora.engagement.pipeline": ("again.allowed", "partial(self._sending.here, "),
    "nora.app.fire": ("state.permit.allowed", "state.permit = asked_by("),
    "nora.app.proactive_fire": ("admission.allowed", "partial(self._sending.here, "),
    "nora.app.draft_send": ("_take", "self._relay.say_approved("),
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
    assert sorted(_ways_out()) == sorted((*ASKED, *RESTS_ON_NOTHING, *FOR_EVERYBODY))


def test_who_asks_hands_the_question_to_every_delivery_it_builds() -> None:
    trees = dict(_modules())
    for module, built in _ways_out().items():
        given = [ast.unparse(k.value) for call in built for k in call.keywords
                 if k.arg == "send_permitted"]
        if module in ASKED:
            assert built and len(given) == len(built), module
            permit, asks = _PERMITS[module]
            assert set(given) == {permit} and asks in ast.unparse(trees[module]), module
        else:
            assert set(given) <= {"False"}, f"{module} asks, so it belongs to those who ask"


def test_nothing_else_beside_a_platform_sends() -> None:
    """Each call by which words, a mark or a poll can leave a bridge or an adapter, by its name."""
    found: dict[str, set[str]] = {}
    for module, tree in (*_modules(_PLATFORMS), *_modules("deploy/")):
        if module.startswith("deploy.") and "-bridge." not in module:
            continue
        for name, _ in _calls(tree):
            if "." in name and name.rpartition(".")[2] in _SENDS:
                found.setdefault(module, set()).add(name)
    assert found == {module: set(names.split()) for module, names in _IN_THE_PLATFORMS.items()}
    assert FROM_THE_PLATFORM.keys() <= found.keys()
