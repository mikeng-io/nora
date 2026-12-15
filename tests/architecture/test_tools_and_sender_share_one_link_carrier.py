"""A sending path that builds tools must hand them the carrier it kept.

The link carry has two halves in two modules, and either alone is silent: `place_read` offering a
url into a `LinkCarry` no `Deliverer` reads, or a `Deliverer` holding an empty carrier, raises, logs
and counts nothing. For every module calling `deliver.build` (the closed set of senders), each
`ToolRegistry.build(...)` call must pass `links=`. AST, not grep: `build` is far too common a name.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NORA = ROOT / "nora"

# Both halves of the pairing, identified by keyword SHAPE.
#
# `deliverer=` alone is not enough and the first cut of this test was wrong for
# assuming it was: `ReplyGuard(...)` and `deliver.check_outcome(...)` both take
# a `deliverer=` too, and both were reported as offenders that cannot possibly
# want a carrier. `room=` is what separates a tools build from those two —
# `ToolRegistry.build`/`.specs` are the only calls in this codebase taking both.
# `audience=` is `deliver.build`'s alone, and has no default precisely so it is
# always present at a call site.
_TOOLS_BUILD_MARKERS = frozenset({"deliverer", "room"})
_DELIVER_BUILD_MARKER = "audience"


def _calls(tree: ast.Module) -> list[ast.Call]:
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call)]


def _keywords(node: ast.Call) -> set[str]:
    return {kw.arg for kw in node.keywords if kw.arg is not None}


def test_every_sending_path_hands_its_tools_the_carrier_it_kept():
    offenders = []
    for path in sorted(NORA.rglob("*.py")):
        tree = ast.parse(path.read_text())
        calls = _calls(tree)
        sends = [c for c in calls if _DELIVER_BUILD_MARKER in _keywords(c)]
        if not sends:
            continue
        for call in calls:
            keywords = _keywords(call)
            if keywords >= _TOOLS_BUILD_MARKERS and "links" not in keywords:
                offenders.append(f"{path.relative_to(ROOT)}:{call.lineno}")
    assert not offenders, (
        "these modules send AND build tools but wired the tools to a link "
        f"carrier the sender never reads, so DEC-89 is inert there: {offenders}. "
        "Pass links=handle.links from the DeliveryHandle you already have."
    )


def test_the_pairing_would_actually_be_detected():
    """The instrument can measure the thing (CLAUDE.md's null-result rule).

    A test that scans for a mistake nobody has made returns an empty list
    whether it works or not. This states what a POSITIVE looks like: the same
    predicate over a module shaped like a sending path with the keyword removed
    must produce an offender — AND must leave the two `deliverer=`-taking calls
    that are not tool builds alone, which is what the first cut got wrong.
    """
    tree = ast.parse(
        "handle = deliver.build(store=s, audience='tag', composer=None)\n"
        "tools = registry.build(store=s, deliverer=handle.deliverer, room=r)\n"
        "guard = ReplyGuard(budgets=b, deliverer=handle.deliverer)\n"
        "ok = deliver.check_outcome(deliverer=handle.deliverer, tag_id=t)\n"
    )
    calls = _calls(tree)
    assert [c for c in calls if _DELIVER_BUILD_MARKER in _keywords(c)]
    bad = [c for c in calls
           if _keywords(c) >= _TOOLS_BUILD_MARKERS and "links" not in _keywords(c)]
    assert len(bad) == 1
