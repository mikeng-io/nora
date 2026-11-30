"""The rubric registry: names map to a criterion and the calibration families that gate it."""

import pytest
import yaml

from evals.calibrate import REQUIRED_FAMILIES
from evals.rubrics import load_rubrics, parse_rubrics, rubric_for


def _document(**overrides):
    return {"generated": {"text": "Generated criterion.", "gates": ["controls"], **overrides}}


def test_a_rubric_carries_its_text_and_its_gates():
    rubric = parse_rubrics(_document(gates=list(REQUIRED_FAMILIES)))["generated"]
    assert (rubric.text, rubric.gates) == ("Generated criterion.", tuple(REQUIRED_FAMILIES))


def test_an_unknown_gate_is_refused():
    with pytest.raises(ValueError, match="gate is not a calibration family"):
        parse_rubrics(_document(gates=["controls", "generated-family"]))


@pytest.mark.parametrize("row", [
    {"text": "Generated criterion."}, {"gates": []}, {"text": " ", "gates": []},
    {"text": "x", "gates": "controls"}, {"text": "x", "gates": [], "extra": 1},
])
def test_a_malformed_rubric_is_refused(row):
    with pytest.raises(ValueError):
        parse_rubrics({"generated": row})


def test_an_unknown_rubric_is_refused():
    registry = parse_rubrics(_document())
    assert rubric_for(registry, "generated").gates == ("controls",)
    with pytest.raises(ValueError, match="unknown rubric"):
        rubric_for(registry, "missing")


def test_the_registry_file_loads_from_disk(tmp_path):
    path = tmp_path / "rubrics.yaml"
    path.write_text(yaml.safe_dump(_document()), encoding="utf-8")
    assert set(load_rubrics(path)) == {"generated"}
    assert load_rubrics() == {} or all(r.gates for r in load_rubrics().values())
