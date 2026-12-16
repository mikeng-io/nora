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
from scripts.check_contribution_content import CORPUS_PATH, V1_CORPUS
from tests.architecture.test_decision_index_tests_exist import _qualified_names

ROOT = Path(__file__).resolve().parents[2]
CORPORA = ROOT / "evals" / "corpora"
PROOFS = ROOT / "evals" / "proofs.yaml"
SELF = "tests/architecture/test_eval_cases_are_proven.py::test_every_v1_case_is_proven"


def per_case_reason(case: Case) -> str | None:
    """Why a case needs a proof of its own, or None when its check kinds' proofs suffice."""
    world = case.world
    if (world.bindings or world.endpoints or world.transports or world.handles or world.actions
            or world.urls is not None):
        return "declares a world"
    if case.seed is not None:
        return "declares a seed"
    if case.expect and all(row.judge is not None for row in case.expect):
        return "is judged throughout"
    return None


def v1_cases(corpora: Path) -> tuple[list[Case], list[str]]:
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
                path, trigger="nora", identity_path=None, resolve_identity=False,
            )
        except (ValueError, KeyError) as error:
            problems.append(f"{path.name}: the corpus does not load: {error}")
        else:
            cases.extend(corpus.cases)
    return cases, problems


def missing_node(node: str, root: Path) -> str | None:
    """None when the test and any explicitly declared parameter id exist."""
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


def form_problems(corpora: Path) -> list[str]:
    """Corpora the PR review check can read: a safe name, and `schema_version: 1` written the
    one way its regex matches. The check cannot parse YAML, so any other spelling of version
    one would reach master with no cross-vendor review."""
    found: list[str] = []
    for path in sorted(corpora.iterdir()):
        if not CORPUS_PATH.fullmatch(f"evals/corpora/{path.name}"):
            found.append(f"{path.name}: a corpus file name is [a-z0-9_]+.yaml")
            continue
        try:
            text = path.read_text(encoding="utf-8")
            document = yaml.safe_load(text)
        except (UnicodeDecodeError, yaml.YAMLError) as error:
            found.append(f"{path.name}: the corpus does not parse: {error}")
            continue
        version = document.get("schema_version") if isinstance(document, dict) else None
        if type(version) is int and version == 1 and not V1_CORPUS.search(text):
            found.append(f"{path.name}: write `schema_version: 1` in canonical block form")
    return found


def problems(
    corpora: Path, proofs: Mapping[str, Any], root: Path
) -> list[str]:
    """One message per unproven check kind, unproven case, missing test or unloadable corpus."""
    cases, found = v1_cases(corpora)
    found.extend(form_problems(corpora))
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
_TOOLS = {"at": "s1", "check": "tools", "any": ["message_send"]}
_JUDGE = {"at": "s1", "judge": "warm", "note": "n"}
_BOUND = {
    "bindings": {"web.search": "svc"},
    "endpoints": {"svc": [{"method": "GET", "path": "/x", "response": {"status": 200}}]},
}
_COUNTERFACTUAL = {"varies": "the clock", "why": "generated"}
_PROOF = {"check_kinds": {"outcome": [SELF], "tools": [SELF]}, "cases": {}}


def _write(directory: Path, *cases: dict, version: int = 1) -> Path:
    document = {"schema_version": version, "corpus": "generated",
                "defaults": {"k": 3, "bind": "pass@k"}, "cases": list(cases)}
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
        (_case("urls", [_OUTCOME], world={"urls": {}}), "declares a world"),
        (_case("action", [_OUTCOME], world={"actions": {"signal": {"react": "uncertain"}}}),
         "declares a world"),
        (_case("seeded", [_OUTCOME], seed={"compute_jobs": [{"state": "running"}]},
               counterfactual=_COUNTERFACTUAL),
         "declares a seed"),
        (_case("judged", [_JUDGE, dict(_JUDGE, note="m")]), "is judged throughout"),
    ],
    ids=["bindings", "handles", "transports", "urls", "actions", "seed", "judge-only"],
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


def test_seed_proof_names_a_test_under_the_case_id(tmp_path: Path) -> None:
    _write(tmp_path, _case("generated-seed", [_OUTCOME], counterfactual=_COUNTERFACTUAL,
                           seed={"compute_jobs": [{"state": "running"}]}))
    test = ("tests/integration/subject/test_eval_seed.py::"
            "test_seeded_running_job_reports_firing")
    assert problems(tmp_path, _without(_PROOF, cases={"generated-seed": [test]}), ROOT) == []
    assert problems(tmp_path, _without(_PROOF, cases={"compute_jobs": [test]}), ROOT) == [
        "case generated-seed declares a seed and has no proof in cases",
    ]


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


_CANONICAL = "schema_version: 1\ncorpus: x\ndefaults: {k: 3, bind: pass@k}\ncases: []\n"
_ESCAPES = {
    "quoted key": '"schema_version": 1\ncorpus: x\ndefaults: {k: 3, bind: pass@k}\ncases: []\n',
    "flow mapping": "{schema_version: 1, corpus: x, defaults: {k: 3, bind: pass@k}, cases: []}\n",
    "json mapping": '{"schema_version": 1, "corpus": "x", "defaults": {"k": 3, "bind": "pass@k"},'
                    ' "cases": []}\n',
    "indented top level": "  schema_version: 1\n  corpus: x\n  defaults: {k: 3, bind: pass@k}\n"
                          "  cases: []\n",
    "signed one": _CANONICAL.replace(": 1", ": +1", 1),
    "zero-padded one": _CANONICAL.replace(": 1", ": 01", 1),
    "hex one": _CANONICAL.replace(": 1", ": 0x1", 1),
    "tagged one": _CANONICAL.replace(": 1", ": !!int 1", 1),
    "byte-order mark": "\ufeff" + _CANONICAL,
}


def test_the_canonical_form_is_one_the_review_check_matches_and_the_loader_reads(
    tmp_path: Path,
) -> None:
    (tmp_path / "generated.yaml").write_text(_CANONICAL, encoding="utf-8")
    assert V1_CORPUS.search(_CANONICAL)
    assert form_problems(tmp_path) == []
    cases, found = v1_cases(tmp_path)
    assert (cases, found) == ([], [])


@pytest.mark.parametrize("form", sorted(_ESCAPES))
def test_a_v1_corpus_the_review_check_cannot_match_turns_the_gate_red(
    tmp_path: Path, form: str
) -> None:
    text = _ESCAPES[form]
    assert yaml.safe_load(text)["schema_version"] == 1, "the form must be one YAML reads as v1"
    assert not V1_CORPUS.search(text)
    (tmp_path / "generated.yaml").write_text(text, encoding="utf-8")
    assert form_problems(tmp_path) == [
        "generated.yaml: write `schema_version: 1` in canonical block form"
    ]
    assert problems(tmp_path, _PROOF, ROOT)


@pytest.mark.parametrize("name", ["x y.yaml", "Upper.yaml", "x.yml", "x%41.yaml", "notes.md"])
def test_an_unusual_corpus_file_name_turns_the_gate_red(tmp_path: Path, name: str) -> None:
    (tmp_path / name).write_text("- id: legacy\n", encoding="utf-8")
    assert form_problems(tmp_path) == [f"{name}: a corpus file name is [a-z0-9_]+.yaml"]


def test_a_legacy_corpus_may_spell_its_version_any_way(tmp_path: Path) -> None:
    legacy = _ESCAPES["quoted key"].replace(": 1", ": 2")
    (tmp_path / "legacy.yaml").write_text(legacy, encoding="utf-8")
    assert form_problems(tmp_path) == []


def test_a_world_proof_requires_a_declared_case_parameter(tmp_path: Path) -> None:
    _write(tmp_path, _case("generated-giphy", [_OUTCOME], world=_BOUND))
    test = ("tests/integration/subject/test_eval_runner.py::"
            "test_each_declared_world_serves_its_case_and_is_required")
    assert problems(tmp_path, _without(_PROOF, cases={"generated-giphy": [
        f"{test}[generated-giphy]",
    ]}), ROOT) == []
    [message] = problems(tmp_path, _without(_PROOF, cases={"generated-giphy": [
        f"{test}[generated-absent]",
    ]}), ROOT)
    assert message.endswith("[generated-absent]: no such test")
