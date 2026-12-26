"""Every renderer names a speaker the same way, and none of them names one by id.

The label is the `identity.toml` name, not the self-set one. A renderer falling back to
`sender_id` turns nothing red, gives one person a third name and leaks an E.164/ACI into the
prompt, outside the Deliverer's egress checks. Renderers are DISCOVERED, since a per-consumer
test misses a forgotten one."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from nora.domain.blocks import speaker_name
from tests.architecture.source_scan import trees

ROOT = Path(__file__).resolve().parents[2]

#: The chain every speaker label ends in. `"unknown"` rather than
#: `Persons.sanitize_unmapped` ("852…678") because other renderers already use
#: it and the point of DEC-80 is ONE name space — moving all of them to the
#: sanitized form is a live option, but having both in use is the thing that is
#: never right.
_FALLBACK = "unknown"

def _speaker_chains() -> dict[tuple[str, str], str]:
    """Every `speaker_name(row.person_name, …)` and `row.person_name or …`, by (file, function)."""
    found: dict[tuple[str, str], str] = {}
    for rel, tree in trees("person_name"):
        found.update(_chains_in(tree, rel))
    return found


def _chains_in(tree: ast.Module, rel: str) -> dict[tuple[str, str], str]:
    found: dict[tuple[str, str], str] = {}
    for fn in (n for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)):
        for node in ast.walk(fn):
            if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
                parts = [ast.unparse(v) for v in node.values]
            elif isinstance(node, ast.Call) and ast.unparse(node.func).endswith("speaker_name"):
                fallback = next((k.value for k in node.keywords if k.arg == "unknown"),
                                ast.Constant(_FALLBACK))
                parts = [ast.unparse(v) for v in (*node.args, fallback)]
            else:
                continue
            if not any(p.endswith(".person_name") for p in parts):
                continue
            found[(rel, fn.name)] = " or ".join(parts)
    return found


def _wrong_fallback(chains: dict[tuple[str, str], str]) -> dict[tuple[str, str], str]:
    return {
        site: chain for site, chain in chains.items()
        if not chain.rstrip().endswith(f"'{_FALLBACK}'")
    }


def test_no_renderer_names_a_speaker_by_their_platform_id():
    """The R-18 half. A `sender_id` at the end of this chain is a phone number
    or an ACI reaching whatever the renderer feeds, which may be a model
    provider."""
    leaks = {
        site: chain for site, chain in _speaker_chains().items()
        if "sender_id" in chain
    }
    assert not leaks, (
        "a speaker label ends in a raw platform identifier — use "
        f'`or "{_FALLBACK}"`:\n'
        + "\n".join(f"  {f}  in {fn}()  {c}" for (f, fn), c in sorted(leaks.items()))
    )


def test_every_speaker_label_ends_in_the_same_fallback():
    """The DEC-80 half, which is the one a leak test alone would not catch: two
    renderers could both avoid `sender_id` and still disagree, which is exactly
    the two-name-spaces prompt the decision was made about."""
    assert speaker_name() == _FALLBACK, "a call without `unknown=` is read as ending in it"
    wrong = _wrong_fallback(_speaker_chains())
    assert not wrong, (
        f'every speaker label ends `or "{_FALLBACK}"`. These do not; change '
        "them (there is no list of sites that may end elsewhere):\n"
        + "\n".join(f"  {f}  in {fn}()  {c}" for (f, fn), c in sorted(wrong.items()))
    )


def test_a_speaker_label_with_another_fallback_is_caught():
    """Positive control: a synthetic renderer whose chain ends in the raw
    platform id is discovered and is wrong; one ending in the fallback is not."""
    bad = ast.parse("def f(row):\n    return row.person_name or row.sender_id\n")
    good = ast.parse("def f(row):\n    return row.person_name or 'unknown'\n")
    assert _wrong_fallback(_chains_in(bad, "nora/scratch.py")) == {
        ("nora/scratch.py", "f"): "row.person_name or row.sender_id"
    }
    assert _wrong_fallback(_chains_in(good, "nora/scratch.py")) == {}


@pytest.mark.parametrize(("call", "chain", "right"), [
    ("row.person_name, row.sender_name", "row.person_name or row.sender_name or 'unknown'", True),
    ("row.person_name, unknown='?'", "row.person_name or '?'", False),
    ("row.person_name, unknown=row.sender_id", "row.person_name or row.sender_id", False),
])
def test_a_call_of_the_shared_helper_is_read_as_the_chain_it_is(call, chain, right):
    tree = ast.parse(f"def f(row):\n    return blocks.speaker_name({call})\n")
    assert (found := _chains_in(tree, "nora/scratch.py")) == {("nora/scratch.py", "f"): chain}
    assert (_wrong_fallback(found) == {}) is right


def _prefers_another(chains: dict[tuple[str, str], str]) -> dict[tuple[str, str], str]:
    return {site: chain for site, chain in chains.items()
            if not chain.split(" or ")[0].strip().endswith(".person_name")}


def test_the_projection_is_preferred_over_the_profile_name():
    """`person_name` FIRST, always: reversing it resolves, carries no id, and is still the
    spoofable self-set platform name that the roster and `member_list` do not use."""
    turned = ast.parse("def f(row):\n    return speaker_name(row.sender_name, row.person_name)\n")
    assert _prefers_another(_chains_in(turned, "nora/scratch.py"))
    assert not (wrong := _prefers_another(_speaker_chains())), (
        f"these prefer something over the identity name: {wrong}")


#: Modules allowed to render `sender_name` itself, each with the reason. Not the whole blind
#: spot: discovery reads `speaker_name(…)` calls and `or` chains with a `.person_name` part, the
#: backstop below reads `.sender_name` inside an f-string, and any other spelling passes unseen.
_NAMES_A_SPEAKER_ANOTHER_WAY = {
    "nora/obs/determination.py": (
        "reads the projection through `getattr(row, 'person_name', None)` "
        "because `window_from` is duck-typed over anything with the two fields "
        "and this module may import no `nora.*` — so the chain is a call, not "
        "an attribute, and the AST discovery cannot see it. Its fallback is "
        "`None` rather than `\"unknown\"` on purpose: `render_mirror` has always "
        "rendered an unnamed sender as nothing, and it is an operator surface."
    ),
}


def test_no_renderer_names_a_speaker_outside_the_discovered_set():
    """The backstop for what `_speaker_chains` cannot see: a line that renders `sender_name`
    itself. A module may do so only when `_NAMES_A_SPEAKER_ANOTHER_WAY` gives the reason."""
    import ast

    # NO skip list keyed on "this function has a chain somewhere": that binds
    # nothing — `fire._gate_verdict_text` holds the canonical chain AND could
    # render a bare `row.sender_name` on the very next line, and a skip keyed on
    # the chain would wave it through on the strength of the chain above it.
    #
    # What is actually wrong is rendering the RAW attribute into a line, whether
    # or not a correct chain exists nearby. So that is what this looks for, and
    # the only exits are the declared blind spots.
    offenders = {}
    for rel, tree in trees("sender_name"):
        if rel in _NAMES_A_SPEAKER_ANOTHER_WAY:
            continue
        for fn in (n for n in ast.walk(tree)
                   if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)):
            for node in ast.walk(fn):
                if not isinstance(node, ast.JoinedStr):
                    continue
                if any(
                    isinstance(n, ast.Attribute) and n.attr == "sender_name"
                    for part in node.values if isinstance(part, ast.FormattedValue)
                    for n in ast.walk(part)
                ):
                    offenders[f"{rel}::{fn.name}"] = node.lineno
    assert not offenders, (
        "these render a speaker from `sender_name` with no `person_name` chain, "
        "so every assertion in this file skips them. Give them the canonical "
        "chain, or declare them in `_NAMES_A_SPEAKER_ANOTHER_WAY` with a "
        f"reason:\n{offenders}"
    )


def test_every_declared_blind_spot_still_exists():
    """A stale entry is a module this file claims to have classified and has not
    looked at since — the same inverse the exemption list two files over uses."""
    for rel in _NAMES_A_SPEAKER_ANOTHER_WAY:
        assert (ROOT / rel).exists(), f"declared blind spot is gone: {rel}"


def _helper_call_sites() -> set[tuple[str, str]]:
    """Find the shared helpers for speaker names and opaque sender references."""
    found: set[tuple[str, str]] = set()
    for rel, tree in trees("speaker_name", "sender_handle"):
        if rel == "nora/domain/blocks.py":                 # the helper itself
            continue
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if any(
                isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                and n.func.id in {"speaker_name", "sender_handle"}
                for n in ast.walk(fn)
            ):
                found.add((rel, fn.name))
    return found


def test_the_discovered_set_covers_the_renderers_we_know_about():
    """The non-degeneracy guard: every assertion above passes if discovery finds nothing.

    A refactor that renames `person_name` or hides the chains behind a helper would do that
    silently, so pin the surviving transcript and room views by name.
    """
    assert ("nora/domain/blocks.py", "row_speaker") in _speaker_chains()
    chains = set(_speaker_chains()) | _helper_call_sites()
    known = {
        ("nora/agent/prefill.py", "_tag_block"),
        ("nora/agent/prefill.py", "_replying_to_block"),
        ("nora/agent/toolkit/rooms.py", "_speaker"),
        ("nora/language/context_render.py", "transcript_rows"),
    }
    assert known <= chains, (
        f"missing {sorted(known - chains)} from discovered speaker chains ({sorted(chains)}) — "
        "either they moved behind a helper (delete this file, the gate's job is "
        "done) or the detector stopped matching (fix it; the assertions above "
        "are worthless until it does)"
    )
