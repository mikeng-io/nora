# ruff: noqa: C408
import pytest

from evals.projection_schema import EvidenceItem, Projection


def item(citation="sp:one", text="generated evidence"):
    return EvidenceItem(citation, text)


def projection(**changes):
    values = dict(
        scope=(item("sp:scope", "scope"),), stimulus=item("sp:stimulus", "stimulus"),
        shown=(item("sp:shown", "shown"),), facts=(item("db:fact", "fact"),),
        did=(item("bnd:did", "did"),), happened=(item("bnd:happened", "happened"),),
        outcome=item("bnd:outcome", "outcome"), final=item("sp:final", "final"),
        earlier=(item("ref:earlier", "earlier"),))
    values.update(changes)
    return Projection(**values)


def test_every_emitted_id_is_prefixed_and_the_set_is_exact():
    p = projection()
    assert p.emitted_ids == {
        "sp:scope", "sp:stimulus", "sp:shown", "db:fact", "bnd:did",
        "bnd:happened", "bnd:outcome", "sp:final", "ref:earlier"}
    for citation in p.emitted_ids:
        assert citation.startswith(("sp:", "db:", "bnd:", "ref:"))


def test_unprefixed_or_impersonating_ids_are_refused():
    with pytest.raises(ValueError):
        EvidenceItem("sys:sp:one", "not evidence")
    with pytest.raises(ValueError):
        EvidenceItem("plain", "not evidence")
    with pytest.raises(ValueError):
        EvidenceItem("sp:two words", "not evidence")


def test_from_mapping_round_trips_and_refuses_missing_parts():
    p = projection()
    raw = {
        "scope": [{"citation": "sp:scope", "text": "scope"}],
        "stimulus": {"citation": "sp:stimulus", "text": "stimulus"},
        "shown": [{"citation": "sp:shown", "text": "shown"}],
        "facts": [{"citation": "db:fact", "text": "fact"}],
        "did": [{"citation": "bnd:did", "text": "did"}],
        "happened": [{"citation": "bnd:happened", "text": "happened"}],
        "outcome": {"citation": "bnd:outcome", "text": "outcome"},
        "final": {"citation": "sp:final", "text": "final"},
        "earlier": [{"citation": "ref:earlier", "text": "earlier"}],
    }
    assert Projection.from_mapping(raw) == p
    del raw["did"]
    with pytest.raises(ValueError):
        Projection.from_mapping(raw)



def test_delivery_and_silence_are_typed_fields_and_outcome_may_be_missing():
    delivery = EvidenceItem(
        "bnd:outcome", "", fields=(("type", "delivery"), ("state", "rejected")))
    silence = EvidenceItem(
        "bnd:silence", "", fields=(("type", "silence"), ("reason", "no_reply_needed")))
    assert delivery.fields == (("type", "delivery"), ("state", "rejected"))
    assert silence.fields == (("type", "silence"), ("reason", "no_reply_needed"))
    p = projection(outcome=None)
    assert "bnd:outcome" not in p.emitted_ids


def test_mapping_carries_typed_fields_time_and_rejects_bad_field_names():
    raw = {
        "citation": "bnd:outcome", "text": "", "at_ms": 42,
        "fields": {"type": "delivery", "state": "delivered"},
    }
    base = {
        "scope": [], "stimulus": None, "shown": [], "facts": [], "did": [],
        "happened": [], "outcome": raw, "final": {"citation": "sp:f", "text": "final"},
        "earlier": [],
    }
    built = Projection.from_mapping(base)
    assert built.outcome is not None and built.outcome.at_ms == 42
    assert built.outcome.fields == (("type", "delivery"), ("state", "delivered"))
    raw["fields"] = {"part": "outcome"}
    with pytest.raises(ValueError):
        Projection.from_mapping(base)
    with pytest.raises(ValueError):
        EvidenceItem("sp:trailing ", "not evidence")
