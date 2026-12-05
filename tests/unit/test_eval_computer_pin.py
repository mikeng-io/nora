from __future__ import annotations

import pytest
from pydantic import ValidationError

from nora.config import ComputerConfig, ComputerScopedConfig


def test_no_config_path_sets_the_eval_pin():
    scope = "e7a1c0de" + "a" * 24
    for parent, update in [
        (ComputerConfig, {"eval_computer": scope}),
        (ComputerScopedConfig, {"eval_computer": scope}),
        (ComputerConfig, {"scoped": {"eval_computer": scope}}),
    ]:
        with pytest.raises(ValidationError, match="extra_forbidden"):
            parent.model_validate(update)
