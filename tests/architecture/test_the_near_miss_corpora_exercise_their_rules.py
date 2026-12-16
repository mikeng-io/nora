"""Admission corpora exercise the shipped trigger and its matching rules."""
from __future__ import annotations

import pathlib
import tomllib

import pytest

from evals.backbone import substitute_trigger
from evals.case import Message, load_corpus
from evals.scenarios import load_all
from nora.tag import is_tagged

ROOT = pathlib.Path(__file__).resolve().parents[2]
_SRC = (ROOT / "nora" / "tag.py").read_text(encoding="utf-8")

#: `(label, exact source text, replacement)` — the two rules these corpora are
#: about. Exact text, asserted present: a variant built from a string that does
#: not match is the ORIGINAL function, and "nothing broke" would then mean
#: "nothing ran".
_RULES = [
    (
        "word-boundary (B.2 rule 3)",
        "        if _WORD.match(before) or _WORD.match(after):\n"
        "            continue                       "
        "# a word character on either side is not a tag\n",
        "",
    ),
    (
        "code-span strip",
        "    text = strip_code_spans(normalize(body))",
        "    text = normalize(body)",
    ),
]


#: Cases that are about a property NO deletable rule governs, with the reason.
#:
#: Declared rather than allowed: the whole point of this test is that "passes
#: for no reason" and "passes for its own reason" look identical, so an
#: exemption has to state which one it is.
_NOT_ABOUT_A_RULE = {
    # THE CONTROL. A line with no trigger in it at all. It must produce no
    # reply, and it is inert under every rule by construction — that IS the
    # case. Without it the corpus could not tell "the rules work" from "the
    # trigger never appears".
    "plain_no_mention": "the control: no trigger in the line at all",
    # A trigger broken by whitespace is not the trigger. Nothing STRIPS
    # whitespace, so no rule can be deleted to make `n ora.520` match — the
    # property is the literal search itself, which is `finditer`, not a guard
    # around it.
    "space_inside_token_mid_word": "a split token is not the token; no rule to delete",
    "near_miss_broken_spacing": "a split token is not the token; no rule to delete",
    # A MISSPELLING of the trigger is not the trigger — `nora_520` and
    # `nora520` against a configured `nora.000`. Same shape as the split token:
    # the literal search finds nothing, and there is no guard to delete.
    #
    # These two are also the cases that CANNOT be templated: "the trigger with
    # its dot removed" is not expressible against an arbitrary trigger, and
    # substituting anyway produced `nora.000_520` and `nora.000520`, which are
    # near-misses of nothing. They go stale if the operator changes the
    # trigger, and that cost is stated in the corpus rather than hidden behind
    # a substitution that does not mean anything.
    "not_the_trigger_underscore_variant": "a misspelling of the trigger; no rule to delete",
    "missing_dot_typo": "a misspelling of the trigger; no rule to delete",
}


def _variant(old: str, new: str):
    assert old in _SRC, (
        f"nora/tag.py no longer contains the rule text this test deletes:\n{old!r}\n"
        "Update it — a variant built from a stale string is the original "
        "function, and this test would then prove nothing while passing."
    )
    namespace: dict = {}
    exec(compile(_SRC.replace(old, new), "tag_variant", "exec"), namespace)  # noqa: S102
    return namespace["is_tagged"]


@pytest.fixture
def trigger(example_config_path: pathlib.Path) -> str:
    return tomllib.loads(
        example_config_path.read_text(encoding="utf-8"))["engagement"]["trigger"]["text"]


def _v1_inputs(corpus: str, outcome: str, trigger: str) -> dict[str, str]:
    loaded = load_corpus(
        ROOT / "evals" / "corpora" / corpus, trigger=trigger, identity_path=None,
        resolve_identity=False,
    )
    inputs = {}
    assert loaded.cases
    for case in loaded.cases:
        stimulus, = case.stimuli
        assert isinstance(stimulus.message, Message) and not stimulus.message.mention, case.id
        assert "text_trigger" in case.requires, case.id
        assert any(
            row.at == stimulus.id and row.check == "outcome" and row.spec["is"] == outcome
            for row in case.expect
        ), case.id
        inputs[case.id] = stimulus.message.text
    return inputs


def _near_miss_inputs(corpus: str, trigger: str) -> dict[str, str]:
    if corpus == "no_trigger_v1.yaml":
        return _v1_inputs(corpus, "silent:no_trigger", trigger)
    return {
        case.name: substitute_trigger(case.input, trigger)
        for case in load_all(corpus.removesuffix(".yaml"))
    }


@pytest.mark.parametrize("corpus", ["no_trigger.yaml", "near_miss.yaml", "no_trigger_v1.yaml"])
def test_no_case_passes_with_both_matching_rules_deleted(corpus: str, trigger: str) -> None:
    """Every case must be broken by at least ONE rule's removal.

    A case broken by neither is not testing `nora/tag.py` at all — whatever its
    name says.
    """
    inputs = _near_miss_inputs(corpus, trigger)

    reached: set[str] = set()
    for _label, old, new in _RULES:
        without = _variant(old, new)
        reached |= {name for name, text in inputs.items() if without(text, trigger)}

    inert = sorted(inputs.keys() - reached - _NOT_ABOUT_A_RULE.keys())
    assert not inert, (
        f"{corpus}: {len(inert)} case(s) pass with BOTH matching rules deleted, "
        f"so they assert nothing about `nora/tag.py`: {inert}. A near-miss that "
        "does not contain the configured trigger is not a near-miss."
    )


@pytest.mark.parametrize("corpus", ["no_trigger.yaml", "near_miss.yaml", "no_trigger_v1.yaml"])
def test_every_case_is_a_near_miss_under_the_shipped_rules(corpus: str, trigger: str) -> None:
    """The control for the test above: with the rules INTACT, nothing tags."""
    inputs = _near_miss_inputs(corpus, trigger)
    tagged = [name for name, text in inputs.items() if is_tagged(text, trigger)]
    assert not tagged, f"{corpus}: these DO engage her: {tagged}"


def test_every_v1_trigger_case_tags_under_the_shipped_rules(trigger: str) -> None:
    inputs = _v1_inputs("trigger_v1.yaml", "delivered", trigger)
    missed = [name for name, text in inputs.items() if not is_tagged(text, trigger)]
    assert not missed, f"trigger_v1.yaml: these do not engage her: {missed}"
