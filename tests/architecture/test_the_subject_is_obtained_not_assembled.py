"""`nora.subject` is the ONE way the graph is obtained, and it cannot be assembled.

In one sentence: different evaluation suites, different
input, ONE Nora. A suite that composes its own graph measures something the
deployment does not send.

WHAT THIS FILE HOLDS, and what it deliberately does not. It cannot check that a
suite measures Nora — no test can, and pretending otherwise is the failure this
bundle is about, one layer up. It checks three things a machine CAN decide:

1. the layer's direction — `nora.app` may not reach `nora.subject`;
2. `SubjectSpec` names only seams, never a collaborator;
3. the seam list only grows by decision — pinned in BOTH directions, so a field
   added without arguing it reddens here.
"""
from __future__ import annotations

import ast
import dataclasses
from pathlib import Path

from nora.subject import SubjectSpec

ROOT = Path(__file__).resolve().parents[2]

#: Everything a caller may state because it is NOT Nora, pinned both ways: adding a name claims something
#: stopped being part of her, and a builder with a parameter per caller ends with each forgetting a different thing.
#: `now` is the world reaching her, as a message is; nine components already take an injectable `clock`.

#: `room` keeps cases on separate transcripts: the gate reads the newest 40 rows, the Dreamer the OLDEST 64,
#: so a shared room grades a case on others' messages and its own input may never reach the adaptor.
#: `circle` is the controlled state of the world around her (a boundary absent, degraded or held).

#: `signal_rpc_url` is the draw-owned `sendReaction` endpoint, so the real `SignalReactor` meets the outage.
#: `config` is the `config.toml` in force at the case's instant (None: the deployment's eval rebuild), part of
#: the moment measured; mutating a module global around an `await` was the same claim by the wrong owner.
_SEAMS = frozenset({
    "database_url", "workdir", "overrides", "identity", "policy", "now", "room",
    # A journey declares its starting instant or holds the same clock that
    # composition passes to the subject, as described in evaluation-subject.md.
    "start", "semantic_clock",
    # A content comparison's graph-read allowance is a measurement condition,
    # never a turn or journey input.
    "graph_read_timeout_seconds",
    # `circle`/`signal_rpc_url` state what the OUTSIDE WORLD does (argued in
    # docs/engineering/evaluation-subject.md): which controlled absence a case
    # presents and where the transport would reach — input, not collaborators.
    "circle", "signal_rpc_url",
    # `environment` states WHICH RECORDED SERVICES the case's world answers
    # through — the boundary her real adapters reach, bound per case the way
    # `signal_rpc_url` is: input, not a collaborator.
    "environment",
    # `config` states which settings were in force at the case's instant
    # (argued above): input, not a collaborator.
    "config",
})


def test_the_spec_names_only_seams() -> None:
    fields = {f.name for f in dataclasses.fields(SubjectSpec)}
    assert fields == _SEAMS, (
        f"SubjectSpec changed: {sorted(fields ^ _SEAMS)}. A new field is a claim "
        "that something has stopped being part of Nora — argue it in "
        "docs/engineering/evaluation-subject.md and amend this list, or find "
        "another way. Every one of build_offline_pipeline's 21 parameters was "
        "added for a good local reason."
    )


def _subject_spec_field_users(field: str) -> set[Path]:
    users = set()
    for area in ("evals", "nora", "scripts", "tests"):
        for path in (ROOT / area).rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                if isinstance(node.func, ast.Name):
                    called = node.func.id
                elif isinstance(node.func, ast.Attribute):
                    called = node.func.attr
                else:
                    continue
                if called == "SubjectSpec" and any(
                        keyword.arg == field for keyword in node.keywords):
                    users.add(path.relative_to(ROOT))
    return users


def _names(path: Path, field: str) -> bool:
    # A constructor, `replace(spec, ...)`, `**{...}` or `setattr` each spells it one of these ways.
    return any(
        (isinstance(node, ast.keyword) and node.arg == field)
        or (isinstance(node, ast.Attribute) and node.attr == field)
        or (isinstance(node, ast.Constant) and node.value == field)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))))


def test_eval_turns_and_journeys_never_set_the_graph_read_deadline() -> None:
    """Only the offline snapshot comparisons can set their own deadline."""
    assert not {
        path.relative_to(ROOT) for path in (ROOT / "evals").rglob("*.py")
        if _names(path, "graph_read_timeout_seconds")
    }, "an eval turn or journey measures her real budget and must never set it"
    assert _subject_spec_field_users("graph_read_timeout_seconds") == {
        Path("scripts/snapshot_block_equivalence.py"),
        Path("tests/integration/test_snapshot_block_equivalence.py"),
        Path("tests/integration/test_snapshot_renders_the_recorded_blocks.py"),
    }, (
        "graph_read_timeout_seconds is a content comparison's measurement "
        "condition. An eval turn or journey measures her real budget and "
        "must never set it."
    )


def test_the_application_cannot_reach_the_subject() -> None:
    """The layer's whole point, held here as well as in `pyproject.toml`.

    `lint-imports` enforces it too. This exists because a reader lands on the
    code, and because that contract is one edit away from being reordered by
    somebody who does not know what the ordering was for."""
    offenders = []
    for path in (ROOT / "nora" / "app").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            mods = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                mods = [node.module]
            for m in mods:
                if m == "nora.subject" or m.startswith("nora.subject."):
                    offenders.append(f"{path.relative_to(ROOT)}: {m}")
    assert not offenders, (
        f"nora/app reaches nora.subject: {offenders}. The direction is the "
        "property: the application must not learn it is being measured."
    )


def test_obtain_is_the_only_thing_that_composes() -> None:
    """A second way to COMPOSE is a second Nora, which is the whole finding.

    Stated as "returns a `Dependencies`" rather than "is the only public name".
    Pinning the whole `__all__` would measure spelling instead of the property:
    the finding is ASSEMBLIES, not exported names (`know()`, which writes rows
    into stores the subject already has, is a legitimate export).
    """
    import inspect

    import nora.subject as pkg
    from nora.app.composition import Dependencies

    composers = set()
    for name in pkg.__all__:
        obj = getattr(pkg, name)
        if not callable(obj) or inspect.isclass(obj):
            continue
        ret = inspect.signature(obj).return_annotation
        if "Subject" in str(ret) or ret is Dependencies:
            composers.add(name)
    assert composers == {"obtain"}, (
        f"more than one name in nora.subject returns a composed Nora: "
        f"{sorted(composers)}. A second composer is a second assembly, which is "
        "the defect this package exists to end."
    )
