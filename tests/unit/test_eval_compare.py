"""Compare reads only generated plans and receipts through the CLI."""

from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import replace

import pytest

from evals.__main__ import main
from evals.case import Counterfactual
from evals.compare import compare_main
from evals.outcome import ERROR, PASS, UNKNOWN
from evals.plan import (
    Budget,
    Plan,
    PlannedCorpus,
    PlannedGateway,
    SourceCut,
    SubjectPins,
    canonical_bytes,
    case_version,
)
from evals.projection_schema import EvidenceItem, Projection
from evals.receipt import MEDIA_INPUT_UNREACHABLE, ReceiptDirectory, RecordedTrial
from evals.receipt_integrity import receipt_content_id
from evals.runner import Trial
from evals.runner_sdk import trial_name
from nora.subject.embedder_dependency import EmbedderDependency
from tests.integration.subject.eval_runner_support import case, check, say

LEFT_SHA = "1" * 40
RIGHT_SHA = "2" * 40
LOCK = "3" * 64
CUT = SourceCut(source="generated_eval", alembic_head="revision", watermark_ms=42)
ALPHA = ("alpha", "sample@1")
BETA = ("beta", "sample@1")
QUIET = ("alpha", "quiet@1")


@pytest.fixture
def arm(tmp_path):
    def write(*, sha=LEFT_SHA, fault=None, mixed=(), failed=(), bind="pass@k", missing=(),
              partial=(), unjudged=(), media=(), gateway=None, embedder=None):
        sample = case((say("input"),), (check("input", "outcome", **{"is": "delivered"}),),
                      name="sample")
        quiet = replace(
            case((say("input"),), (check("input", "outcome", **{"is": "silent:no_trigger"}),),
                 name="quiet"),
            counterfactual=Counterfactual("stimulus", "generated variation"),
        )
        by_corpus = {"alpha": [sample, quiet], "beta": [sample]}
        if fault == "case-version":
            by_corpus["alpha"][0] = replace(sample, version=2)
        if fault == "case-corpus":
            by_corpus["beta"].append(by_corpus["alpha"].pop())
        if fault == "corpus-set":
            del by_corpus["beta"]
        plan = Plan(
            schema_version=2, subject_sha=sha,
            subject_pins=SubjectPins(participation=fault == "pins"),
            lock_hash="4" * 64 if fault == "lock" else LOCK,
            source_cut=CUT.model_copy(update={"watermark_ms": 43}) if fault == "source" else CUT,
            budget=Budget(estimated_requests=6, max_requests=8, max_output_tokens=100),
            model_gateway=gateway, restore_check=None, embedder=embedder,
            corpora=[
                PlannedCorpus(corpus=corpus, k=3 if fault == "k" and corpus == "alpha" else 2,
                              cases=sorted(map(case_version, cases)), bind=bind)
                for corpus, cases in by_corpus.items()
            ],
        )
        projection = Projection((), None, (), (), (), (), None, EvidenceItem("sp:final", ""), ())
        passed = Trial(PASS, (projection,))
        errored = Trial(ERROR, error="generated")
        records = []
        for planned in plan.corpora:
            for item in by_corpus[planned.corpus]:
                key = planned.corpus, case_version(item)
                if key in missing:
                    continue
                trial_count = 1 if key in partial else planned.k
                for index in range(1, trial_count + 1):
                    result = errored if key in failed or (key in mixed and index == 2) else passed
                    if key in unjudged:
                        result = Trial(UNKNOWN, (projection,) if index == 1 else (),
                                       unmeasured="judge_unavailable:429")
                    if key in media:
                        result = Trial(UNKNOWN, (projection,), unmeasured=MEDIA_INPUT_UNREACHABLE)
                    records.append(
                        RecordedTrial(trial_name(item, index), planned.corpus, item, result))
        directory = ReceiptDirectory(tmp_path / "evidence")
        stopped = {"reason": "smoke_error", "trial": "sample@1/1"} if missing or partial else None
        directory.write(plan, records, restore_check="not_run", stopped=stopped)
        return directory.path

    return write


def test_compare_verifies_live_plans_without_using_gateway_as_a_comparability_key(arm):
    left = arm()
    right = arm(sha=RIGHT_SHA, gateway=PlannedGateway(
        upstream="http://127.0.0.1:1/v1", models=["generated-judge", "generated-subject"]))
    assert compare_main([str(left), str(right)]) == 0


def test_compare_requires_the_same_embedder_fingerprint(arm, capsys):
    first = EmbedderDependency("generated-fingerprint")
    second = EmbedderDependency("other-fingerprint")
    left = arm(embedder=first)
    assert compare_main([str(left), str(arm(sha=RIGHT_SHA, embedder=first))]) == 0
    assert compare_main([str(left), str(arm(sha=RIGHT_SHA, embedder=second))]) == 2
    assert "embedder fingerprint differs" in capsys.readouterr().err


@pytest.mark.parametrize(("fault", "check_name"), [
    pytest.param("case-version", "corpus-qualified case versions differ", id="case-version"),
    pytest.param("case-corpus", "corpus-qualified case versions differ", id="case-corpus"),
    pytest.param("corpus-set", "corpus k mapping differs", id="corpus-set"),
    pytest.param("k", "corpus k mapping differs", id="k"),
    pytest.param("lock", "lock_hash differs", id="lock"),
    pytest.param("pins", "subject pins differ", id="pins"),
    pytest.param("source", "source_cut differs", id="source"),
])
def test_compare_refuses_incomparable_arms(arm, fault, check_name, capsys):
    left, right = arm(), arm(sha=RIGHT_SHA, fault=fault)
    assert compare_main([str(left), str(right)]) == 2
    assert capsys.readouterr().err == f"refusing to compare: {check_name}\n"


@pytest.mark.parametrize(("fault", "check_name"), [
    pytest.param("missing-plan", "plan.json is missing or unreadable", id="missing-plan"),
    pytest.param("unreadable-plan", "plan.json is missing or unreadable", id="unreadable-plan"),
    pytest.param("malformed-plan", "plan.json is malformed or noncanonical", id="malformed-plan"),
    pytest.param("plan-digest", "plan_digest does not match plan.json", id="plan-digest"),
    pytest.param("subject-sha", "subject_sha does not match plan.json", id="subject-sha"),
    pytest.param("receipt-id", "receipt_id does not match receipt contents", id="receipt-id"),
    pytest.param("missing-receipt", "receipt.json is missing or unreadable", id="missing-receipt"),
    pytest.param("malformed-receipt", "receipt.json is malformed", id="malformed-receipt"),
])
def test_compare_refuses_invalid_arm(arm, fault, check_name, capsys):
    left, right = arm(), arm(sha=RIGHT_SHA)
    plan_path = right / "plan.json"
    receipt_path = right / "receipt.json"
    receipt = json.loads(receipt_path.read_bytes())
    match fault:
        case "missing-plan":
            plan_path.unlink()
        case "unreadable-plan":
            plan_path.unlink()
            plan_path.mkdir()
        case "malformed-plan":
            plan_path.write_bytes(b"{")
            receipt["plan_digest"] = hashlib.sha256(b"{").hexdigest()
        case "plan-digest":
            plan = Plan.read(plan_path.read_bytes())
            plan.budget.max_requests += 1
            plan_path.write_bytes(plan.canonical())
        case "subject-sha":
            receipt["subject_sha"] = LEFT_SHA
        case "receipt-id":
            receipt["trials"][0]["behavior"] = ERROR
        case "missing-receipt":
            receipt_path.unlink()
        case "malformed-receipt":
            receipt_path.write_bytes(b"{")
    if fault in {"malformed-plan", "subject-sha"}:
        receipt["receipt_id"] = receipt_content_id(receipt)
    if fault in {"malformed-plan", "subject-sha", "receipt-id"}:
        receipt_path.write_bytes(canonical_bytes(receipt))
    assert compare_main([str(left), str(right)]) == 2
    assert capsys.readouterr().err == f"refusing to compare right arm ({right}): {check_name}\n"


def test_compare_reports_distinct_shas_statistics_trials_and_groups(arm, capsys, monkeypatch):
    left, right = arm(), arm(sha=RIGHT_SHA)
    monkeypatch.setattr(sys, "argv", ["evals", "compare", str(left), str(right)])
    assert main() == 0
    report = json.loads(capsys.readouterr().out)
    assert report["subject_shas"] == {"left": LEFT_SHA, "right": RIGHT_SHA}
    assert report["disagreements"] == []
    assert report["bind_differences"] == {}
    for group, keys in (("anchored", [ALPHA, BETA]), ("counterfactual", [QUIET])):
        assert [(row["corpus"], row["id"]) for row in report[group]] == keys
        for row in report[group]:
            measured = {
                "pass@k": True, "pass^k": True,
                "trials": {f"{row['id']}/{index}": dict.fromkeys(
                    ("execution", "validity", "behavior"), PASS) for index in (1, 2)},
            }
            assert row["left"] == row["right"] == measured


def test_compare_lists_disagreement_and_reports_bind_difference(arm, capsys):
    left, right = arm(mixed=(QUIET,)), arm(sha=RIGHT_SHA, mixed=(BETA,), failed=(QUIET,),
                                          bind="pass^k")
    assert compare_main([str(left), str(right)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["disagreements"] == [
        {"corpus": corpus, "id": identifier} for corpus, identifier in (QUIET, BETA)
    ]
    assert report["bind_differences"] == {
        name: {"left": "pass@k", "right": "pass^k"} for name in ("alpha", "beta")
    }
    alpha, beta = report["anchored"]
    assert alpha["right"]["trials"]["sample@1/2"]["behavior"] == PASS
    assert beta["right"]["pass@k"] and not beta["right"]["pass^k"]
    quiet, = report["counterfactual"]
    assert quiet["left"]["pass@k"] and not quiet["right"]["pass@k"]
    assert quiet["left"]["pass^k"] is quiet["right"]["pass^k"] is False
    assert beta["right"]["trials"]["sample@1/2"] == {
        "execution": ERROR, "validity": UNKNOWN, "behavior": ERROR,
    }


def test_compare_preserves_missing_measurements_after_an_early_stop(arm, capsys):
    left = arm(missing=(BETA,))
    right = arm(sha=RIGHT_SHA, missing=(BETA, QUIET))
    assert compare_main([str(left), str(right)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert [row["right"] for row in report["counterfactual"]] == [None]
    assert report["unmeasured"] == [{"corpus": "beta", "id": "sample@1",
                                     "left": None, "right": None}]
    assert report["disagreements"] == []


@pytest.mark.parametrize("legacy_receipt", [False, True], ids=["nullable", "legacy"])
def test_compare_excludes_unknown_statistics_from_disagreement(arm, capsys, legacy_receipt):
    left = arm(mixed=(ALPHA,))
    right = arm(sha=RIGHT_SHA, failed=(ALPHA,), missing=(QUIET, BETA), partial=(ALPHA,))
    if legacy_receipt:
        path = right / "receipt.json"
        receipt = json.loads(path.read_bytes())
        receipt["cases"][0]["pass_at_k"] = False
        receipt["receipt_id"] = receipt_content_id(receipt)
        path.write_bytes(canonical_bytes(receipt))

    assert compare_main([str(left), str(right)]) == 0
    report = json.loads(capsys.readouterr().out)
    alpha, _ = report["anchored"]
    assert alpha["left"]["pass@k"] is True and alpha["left"]["pass^k"] is False
    assert set(alpha["right"]["trials"]) == {"sample@1/1"}
    assert alpha["right"]["pass@k"] is None
    assert alpha["right"]["pass^k"] is False
    assert report["disagreements"] == []


@pytest.mark.parametrize("legacy_receipt", [False, True], ids=["nullable", "legacy"])
def test_a_case_its_judge_could_not_judge_is_unmeasured_never_a_regression(
    arm, capsys, legacy_receipt,
):
    left = arm()
    right = arm(sha=RIGHT_SHA, unjudged=(ALPHA,))
    path = right / "receipt.json"
    receipt = json.loads(path.read_bytes())
    [row] = [row for row in receipt["cases"] if (row["corpus"], row["id"]) == ALPHA]
    assert (row["pass_at_k"], row["pass_hat_k"]) == (None, None)
    assert {row["corpus"]: row["bound"] for row in receipt["corpora"]}["alpha"] is None
    if legacy_receipt:
        # An older receipt kept every planned trial row but counted the unjudged ones.
        row["pass_at_k"] = row["pass_hat_k"] = False
        receipt["receipt_id"] = receipt_content_id(receipt)
        path.write_bytes(canonical_bytes(receipt))

    assert compare_main([str(left), str(right)]) == 0
    report = json.loads(capsys.readouterr().out)
    alpha = next(row for row in report["anchored"] if row["corpus"] == "alpha")
    assert alpha["left"]["pass@k"] is alpha["left"]["pass^k"] is True
    assert alpha["right"]["pass@k"] is alpha["right"]["pass^k"] is None
    assert report["disagreements"] == []


@pytest.mark.parametrize("legacy_receipt", [False, True], ids=["nullable", "legacy"])
def test_a_judge_stop_and_a_media_gap_in_one_receipt_are_both_unmeasured(
    arm, capsys, legacy_receipt,
):
    left = arm()
    right = arm(sha=RIGHT_SHA, unjudged=(ALPHA,), media=(BETA,))
    path = right / "receipt.json"
    receipt = json.loads(path.read_bytes())
    reasons = {(row["corpus"], row["id"].rpartition("/")[0]): row.get("validity_reason")
               for row in receipt["trials"]}
    assert reasons[ALPHA] == "judge_unavailable:429"
    assert reasons[BETA] == MEDIA_INPUT_UNREACHABLE
    rows = {(row["corpus"], row["id"]): row for row in receipt["cases"]}
    assert (rows[QUIET]["pass_at_k"], rows[QUIET]["pass_hat_k"]) == (True, True)  # control
    for key in (ALPHA, BETA):
        assert (rows[key]["pass_at_k"], rows[key]["pass_hat_k"]) == (None, None), key
        if legacy_receipt:
            # An older receipt counted the unmeasured trials as failures.
            rows[key]["pass_at_k"] = rows[key]["pass_hat_k"] = False
    if legacy_receipt:
        receipt["receipt_id"] = receipt_content_id(receipt)
        path.write_bytes(canonical_bytes(receipt))

    # Every trial of the media case is unmeasured, and its case row still exists.
    assert compare_main([str(right)]) == 0
    assert capsys.readouterr().out.strip() == "single_arm_no_improvement"
    assert compare_main([str(left), str(right)]) == 0
    report = json.loads(capsys.readouterr().out)
    statistics = {row["corpus"]: (row["right"]["pass@k"], row["right"]["pass^k"])
                  for row in report["anchored"]}
    assert statistics == {"alpha": (None, None), "beta": (None, None)}
    assert report["disagreements"] == []


def test_an_unjudged_trial_in_one_corpus_leaves_the_same_case_elsewhere_measured(arm, capsys):
    left = arm()
    right = arm(sha=RIGHT_SHA, unjudged=(ALPHA,), partial=(BETA,))
    path = right / "receipt.json"
    receipt = json.loads(path.read_bytes())
    # An older receipt stored booleans for the inconclusive one-trial prefix in beta.
    [beta] = [row for row in receipt["cases"] if (row["corpus"], row["id"]) == BETA]
    beta["pass_at_k"] = beta["pass_hat_k"] = True
    receipt["receipt_id"] = receipt_content_id(receipt)
    path.write_bytes(canonical_bytes(receipt))

    assert compare_main([str(left), str(right)]) == 0
    report = json.loads(capsys.readouterr().out)
    rows = {row["corpus"]: row["right"] for row in report["anchored"]}
    assert (rows["alpha"]["pass@k"], rows["alpha"]["pass^k"]) == (None, None)
    assert (rows["beta"]["pass@k"], rows["beta"]["pass^k"]) == (True, None)


@pytest.mark.parametrize(("bind", "failed", "missing", "statistics", "bound"), [
    pytest.param("pass@k", (ALPHA,), (), (None, False), None, id="unknown-any"),
    pytest.param("pass^k", (), (), (True, None), None, id="unknown-all"),
    pytest.param("pass^k", (ALPHA,), (), (None, False), False, id="known-failure"),
    pytest.param("pass^k", (QUIET,), (), (True, None), False, id="false-before-null"),
    pytest.param("majority", (), (), (True, None), None, id="unknown-majority"),
    pytest.param("majority", (ALPHA,), (), (None, False), False, id="impossible-majority"),
    pytest.param("pass@k", (), (ALPHA,), None, None, id="no-trials"),
])
def test_receipt_establishes_only_statistics_supported_by_recorded_trials(
    arm, bind, failed, missing, statistics, bound,
):
    path = arm(bind=bind, failed=failed, missing=missing, partial=(ALPHA,))
    receipt = json.loads((path / "receipt.json").read_bytes())
    assert len([row for row in receipt["trials"] if row["corpus"] == "alpha"
                and row["id"].startswith("sample@1/")]) == (0 if missing else 1)
    measured = [(row["pass_at_k"], row["pass_hat_k"]) for row in receipt["cases"]
                if (row["corpus"], row["id"]) == ALPHA]
    assert measured == ([] if statistics is None else [statistics])
    assert {row["corpus"]: row["bound"] for row in receipt["corpora"]} == {
        "alpha": bound, "beta": True,
    }


def test_compare_verifies_single_arm_before_printing_no_improvement(arm, capsys):
    path = arm()
    assert compare_main([str(path)]) == 0
    assert capsys.readouterr().out == "single_arm_no_improvement\n"
    (path / "plan.json").unlink()
    assert compare_main([str(path)]) == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert "left arm" in output.err and "plan.json is missing or unreadable" in output.err
