"""A version-one eval case is proven: a named test per check kind it uses, and one per case
that declares a world or a seed, or whose expectations are all judged
(docs/engineering/evaluation-coverage.md, «The case lifecycle»)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

from evals.case import Case, load_corpus
from nora.domain.models import PersonRef
from tests.architecture.test_decision_index_tests_exist import _qualified_names

ROOT = Path(__file__).resolve().parents[2]
CORPORA = ROOT / "evals" / "corpora"
PROOFS = ROOT / "evals" / "proofs.yaml"
IDENTITY = ROOT / "identity.example.toml"
SELF = "tests/architecture/test_eval_cases_are_proven.py::test_every_v1_case_is_proven"


def per_case_reason(case: Case) -> str | None:
    """Why a case needs a proof of its own, or None when its check kinds' proofs suffice."""
    world = case.world
    if world.bindings or world.endpoints or world.transports or world.handles:
        return "declares a world"
    if case.seed:
        return "declares a seed"
    if case.expect and all(row.judge is not None for row in case.expect):
        return "is judged throughout"
    return None


def v1_cases(corpora: Path, identity: Path) -> tuple[list[Case], list[str]]:
    """The cases of each version-one corpus under `corpora`, and a problem per failing one."""
    cases: list[Case] = []
    problems: list[str] = []
    for path in sorted(corpora.glob("*.yaml")):
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(document, dict) or type(document.get("schema_version")) is not int:
            continue
        if document["schema_version"] != 1:
            continue
        try:
            corpus = load_corpus(
                path, trigger="nora", identity_path=identity,
                default_member=lambda _: PersonRef(person_id="member", name="Member"),
            )
        except (ValueError, KeyError) as error:
            problems.append(f"{path.name}: the corpus does not load: {error}")
        else:
            cases.extend(corpus.cases)
    return cases, problems


def missing_node(node: str, root: Path) -> str | None:
    """None when `path::test` or `path::Class::test` names a test that exists."""
    path, _, name = node.partition("::")
    if not name or not (root / path).is_file():
        return f"{node}: names no test file or no test"
    if name not in _qualified_names(root / path):
        return f"{node}: no such test"
    return None


def proof_nodes(entry: Any, label: str) -> tuple[list[str], list[str]]:
    if not isinstance(entry, list) or not entry or not all(isinstance(x, str) for x in entry):
        return [], [f"{label}: a proof is a non-empty list of test node ids"]
    return entry, []


def problems(
    corpora: Path, proofs: Mapping[str, Any], root: Path, identity: Path = IDENTITY
) -> list[str]:
    """One message per unproven check kind, unproven case, missing test or unloadable corpus."""
    cases, found = v1_cases(corpora, identity)
    kinds = proofs.get("check_kinds") or {}
    by_case = proofs.get("cases") or {}
    used = {row.check: case.id for case in cases for row in case.expect if row.check}
    for kind, case_id in sorted(used.items()):
        if kind not in kinds:
            found.append(f"check kind {kind!r} (used by {case_id}) has no proof in check_kinds")
    for case in cases:
        if (reason := per_case_reason(case)) and case.id not in by_case:
            found.append(f"case {case.id} {reason} and has no proof in cases")
    named: list[tuple[str, str]] = []
    for table, label in ((kinds, "check_kinds"), (by_case, "cases")):
        for key, entry in table.items():
            nodes, errors = proof_nodes(entry, f"{label}.{key}")
            found.extend(errors)
            named.extend((f"{label}.{key}", node) for node in nodes)
    found.extend(
        f"{where}: {problem}" for where, node in named if (problem := missing_node(node, root))
    )
    return found


def test_every_v1_case_is_proven() -> None:
    proofs = yaml.safe_load(PROOFS.read_text(encoding="utf-8"))
    assert set(proofs) == {"check_kinds", "cases"}
    assert problems(CORPORA, proofs, ROOT) == []


# ---- the gate fails when a proof is missing: each case below is generated, never a real one

_BASE = {"platform": "signal", "conversation_id": "room-a", "before_ms": 1}


def _case(name: str, expect: list[dict], **extra: Any) -> dict:
    return {
        "id": name, "version": 1, "anchor": _BASE,
        "stimuli": [{"id": "s1", "message": {"text": "hello", "mention": True}}],
        "expect": expect, **extra,
    }


_OUTCOME = {"at": "s1", "check": "outcome", "is": "delivered"}
_TOOLS = {"at": "s1", "check": "tools", "any": ["send_reply"]}
_JUDGE = {"at": "s1", "judge": "warm", "note": "n"}
_BOUND = {
    "bindings": {"web.search": "svc"},
    "endpoints": {"svc": [{"method": "GET", "path": "/x", "response": {"status": 200}}]},
}
_COUNTERFACTUAL = {"varies": "the clock", "why": "generated"}
_PROOF = {"check_kinds": {"outcome": [SELF], "tools": [SELF]}, "cases": {}}


def _write(directory: Path, *cases: dict, version: int = 1) -> Path:
    document = {"schema_version": version, "corpus": "generated",
                "defaults": {"k": 3, "bind": "pass_k"}, "cases": list(cases)}
    (directory / "generated.yaml").write_text(yaml.safe_dump(document), encoding="utf-8")
    return directory


def _without(proofs: Mapping[str, Any], **drop: Any) -> dict[str, Any]:
    return {**proofs, **drop}


def test_an_empty_v1_set_and_a_legacy_corpus_pass(tmp_path: Path) -> None:
    assert problems(tmp_path, _PROOF, ROOT) == []
    (tmp_path / "legacy.yaml").write_text("- id: old\n", encoding="utf-8")
    _write(tmp_path, _case("c", [_OUTCOME]), version=2)
    assert problems(tmp_path, _PROOF, ROOT) == []


def test_a_case_with_proven_check_kinds_and_no_per_case_trigger_passes(tmp_path: Path) -> None:
    _write(tmp_path, _case("plain", [_OUTCOME, _TOOLS]))
    assert problems(tmp_path, _PROOF, ROOT) == []


@pytest.mark.parametrize("kind", ["outcome", "tools"])
def test_a_check_kind_without_proof_turns_the_gate_red(tmp_path: Path, kind: str) -> None:
    _write(tmp_path, _case("plain", [_OUTCOME, _TOOLS]))
    kinds = {k: v for k, v in _PROOF["check_kinds"].items() if k != kind}
    [message] = problems(tmp_path, _without(_PROOF, check_kinds=kinds), ROOT)
    assert f"check kind {kind!r}" in message


@pytest.mark.parametrize(
    "case, reason",
    [
        (_case("bound", [_OUTCOME], world=_BOUND), "declares a world"),
        (_case("handled", [_OUTCOME], world={"handles": {"a": "b"}}), "declares a world"),
        (_case("transported", [_OUTCOME], world={"transports": {"a": "b"}}), "declares a world"),
        (_case("seeded", [_OUTCOME], seed={"k": "v"}, counterfactual=_COUNTERFACTUAL),
         "declares a seed"),
        (_case("judged", [_JUDGE, dict(_JUDGE, note="m")]), "is judged throughout"),
    ],
    ids=["bindings", "handles", "transports", "seed", "judge-only"],
)
def test_a_per_case_trigger_without_its_proof_turns_the_gate_red(
    tmp_path: Path, case: dict, reason: str
) -> None:
    _write(tmp_path, case)
    [message] = problems(tmp_path, _PROOF, ROOT)
    assert message == f"case {case['id']} {reason} and has no proof in cases"
    proven = _without(_PROOF, cases={case["id"]: [SELF]})
    assert problems(tmp_path, proven, ROOT) == []


def test_a_check_beside_a_judge_is_not_judged_throughout(tmp_path: Path) -> None:
    _write(tmp_path, _case("mixed", [_OUTCOME, _JUDGE]))
    assert problems(tmp_path, _PROOF, ROOT) == []


@pytest.mark.parametrize(
    "node",
    [
        "tests/architecture/test_eval_cases_are_proven.py::test_no_such_test",
        "tests/architecture/test_no_such_file.py::test_every_v1_case_is_proven",
        "tests/architecture/test_eval_cases_are_proven.py",
    ],
)
def test_a_proof_that_names_a_missing_test_turns_the_gate_red(tmp_path: Path, node: str) -> None:
    [message] = problems(tmp_path, _without(_PROOF, check_kinds={"outcome": [node]}), ROOT)
    assert message.startswith(f"check_kinds.outcome: {node}")


def test_a_v1_corpus_that_does_not_load_is_a_problem_not_a_skip(tmp_path: Path) -> None:
    _write(tmp_path, {"id": "broken"})
    [message] = problems(tmp_path, _PROOF, ROOT)
    assert message.startswith("generated.yaml: the corpus does not load")
