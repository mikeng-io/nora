"""Check the declared callers of delivery, including staged and controlled sends.
A silent ingest test alone cannot rule out extra senders."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
NORA = ROOT / "nora"

# The one module that may reach the wire: `Deliverer.deliver`.
SENDER = "nora/agent/guards.py"
# The one module that may construct a `Deliverer`.
BUILDER = "nora/engagement/stages/deliver.py"
# The eval subject (`nora.subject.circle`) calls `deliver.build` through the
# same audited path; it does NOT construct a `Deliverer` itself.
# The paths that may cause a send. THIS IS THE RULE.
CALLERS = {
    "nora/engagement/pipeline.py",
    # The typed command stage is the tag pipeline's authenticated command branch.
    "nora/engagement/stages/command.py",
    "nora/app/fire.py",
    "nora/app/proactive_fire.py",
    # DEC-212 amends R-1b: a public summons is a third sending path,
    # delivering only through the instagram-bridge's guarded comment write.
    # Its deliverer is a STAGING one (`send_permitted=False`): every guard
    # runs, the text is held, no adapter and no audit store is ever reached,
    # and `tests/architecture/test_the_summons_writes_in_one_place.py` pins
    # the one call that publishes what it held.
    "nora/app/summons.py",
    # DEC-287 amends R-1b: a one-time code is a
    # fourth sending path. A fixed template, no model, into a direct message
    # to somebody in identity.toml only; it goes through `deliver.build` so
    # every guard and the audit-first write still stand between it and the
    # wire (`nora.app.otp`).
    "nora/app/otp.py",
    # What a link's holders are owed in private (`docs/design/identity/linking.md`): a fixed
    # text, no model, to the exact account of the link, claimed once, through `deliver.build`.
    "nora/app/link_notices.py",
    # The circle revision's controlled-state seed amends R-1b again
    # (the circle amendment):
    # a `checked_complete` job overlay states a report was DELIVERED, so the
    # seed puts it there through `deliver.build` — every guard and the
    # audit-first write still stand between the generated text and the wire,
    # which in a subject is what `obtain`'s `landed_signal_sends()` captures.
    # Not a production path: `nora.subject` composes only for callers that
    # are not the deployment, and its Deliverer is still BUILT in the one
    # place.
    "nora/subject/circle.py",
    # A draft its asker approved is sent word for word, with no model between. It goes
    # through `deliver.build` as a relay does, after the room's guards ran on it again.
    "nora/app/draft_send.py",
}


def _sources() -> list[tuple[str, ast.Module]]:
    return [
        (str(p.relative_to(ROOT)), ast.parse(p.read_text()))
        for p in sorted(NORA.rglob("*.py"))
    ]


def _modules_where(sources, predicate) -> set[str]:
    return {
        name
        for name, tree in sources
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and predicate(node)
    }


def _is_port_send(node: ast.Call) -> bool:
    """`something.send(target=..., text=...)` — the `PlatformAdapter.send`
    signature, which the adapter's own `self._sender.send(target, text)`
    delegation (positional, a different port) does not match."""
    if not isinstance(node.func, ast.Attribute) or node.func.attr != "send":
        return False
    return {kw.arg for kw in node.keywords} >= {"target", "text"}


def _is_deliverer_construction(node: ast.Call) -> bool:
    return isinstance(node.func, ast.Name) and node.func.id == "Deliverer"


def _is_deliver_build(node: ast.Call) -> bool:
    return (
        isinstance(node.func, ast.Attribute)
        and node.func.attr == "build"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "deliver"
    )


def test_only_the_tag_path_and_the_fire_path_can_send():
    """R-1b, all three links in one assertion set.

    If this fails on a module you just added, the question is not "how do I
    make the test pass" — it is whether Nora should be able to speak from
    there at all, and if she should, the decision index's R-1 row and this
    file's `CALLERS` are the two places that have to say so.
    """
    sources = _sources()
    delivery = dict(sources)[SENDER]
    assert any(
        isinstance(node, ast.Call)
        and ast.unparse(node.func) == "self._delivery_acts.run"
        and any(isinstance(part, ast.Constant) and part.value == "platform.reply"
                for part in ast.walk(node))
        for node in ast.walk(delivery)
    )
    assert _modules_where(sources, _is_port_send) == {SENDER}, (
        "something other than Deliverer.deliver reaches adapter.send — that "
        "bypasses R-2's latch, R-4, R-6's leak scan, R-18's egress scan and "
        "A9's audit-first write, all five at once"
    )
    assert _modules_where(sources, _is_deliverer_construction) == {BUILDER}, (
        "a second Deliverer construction site — `audience` has no default "
        "there precisely so a new one cannot silently report its failures as "
        "the tag path's"
    )
    assert _modules_where(sources, _is_deliver_build) == CALLERS, (
        "the tag path (including its command stage), fire path, summons, one-time code, "
        "link notice, approved draft and the eval circle seed are the only callers; another "
        "caller of "
        "deliver.build is another way for Nora to speak unprompted"
    )


@pytest.mark.parametrize(("source", "predicate"), [
    ("adapter.send(target=room, text=reply)", _is_port_send),
    ("Deliverer(audit=store)", _is_deliverer_construction),
    ("deliver.build(audit=store)", _is_deliver_build),
])
def test_each_link_detects_an_unapproved_module(source, predicate):
    sources = [
        ("unapproved.py", ast.parse(source)),
        ("transport.py", ast.parse("self._sender.send(target, text)")),
    ]
    assert _modules_where(sources, predicate) == {"unapproved.py"}
