"""The named judge rubrics and the calibration families each one is gated by."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from evals.calibrate import REQUIRED_FAMILIES

REGISTRY = Path(__file__).with_suffix(".yaml")


@dataclass(frozen=True, slots=True)
class Rubric:
    text: str
    gates: tuple[str, ...]


def parse_rubrics(document: Any) -> dict[str, Rubric]:
    """Validate a registry document, refusing an unknown gate."""
    if not isinstance(document, dict):
        raise ValueError("rubric registry must be a mapping")
    rubrics = {}
    for name, row in document.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("rubric name must be a non-empty string")
        if not isinstance(row, dict) or row.keys() != {"text", "gates"}:
            raise ValueError("rubric requires exactly text and gates")
        text, gates = row["text"], row["gates"]
        if not isinstance(text, str) or not text.strip():
            raise ValueError("rubric text must be a non-empty string")
        if not isinstance(gates, list) or not all(isinstance(gate, str) for gate in gates):
            raise ValueError("rubric gates must be a list of family names")
        if set(gates) - set(REQUIRED_FAMILIES):
            raise ValueError("rubric gate is not a calibration family")
        rubrics[name] = Rubric(text, tuple(gates))
    return rubrics


def load_rubrics(path: Path = REGISTRY) -> dict[str, Rubric]:
    """Read the registry file."""
    return parse_rubrics(yaml.safe_load(path.read_text(encoding="utf-8")) or {})


def rubric_for(rubrics: Mapping[str, Rubric], name: str) -> Rubric:
    """The named rubric, or a refusal."""
    if name not in rubrics:
        raise ValueError("unknown rubric")
    return rubrics[name]
