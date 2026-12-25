"""`[computer.code_interpreter]`: which computer an installation rents on AWS."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from nora.config import ComputerConfig
from tests.unit.code_interpreter_wire import ARN, IDENTIFIER, REGION


def test_the_arn_says_which_interpreter_and_where():
    rented = ComputerConfig(enabled=True, code_interpreter={"arn": ARN}).code_interpreter
    assert (rented.region, rented.identifier) == (REGION, IDENTIFIER)
    assert ComputerConfig().code_interpreter.arn == ""


@pytest.mark.parametrize("wrong", [
    # AWS's own interpreter is everybody's, and its network is not this installation's to close.
    {"code_interpreter": {"arn": "arn:aws:bedrock-agentcore:ap-southeast-1:aws:"
                                 "code-interpreter/aws.codeinterpreter.v1"}},
    {"code_interpreter": {"arn": IDENTIFIER}},
    {"code_interpreter": {"arn": ARN}, "browse": {"enabled": True}},
    {"code_interpreter": {"arn": ARN}, "scoped": {"enabled": True}},
])
def test_an_interpreter_that_is_not_ones_own_or_a_browser_beside_it_is_refused(wrong):
    with pytest.raises(ValidationError):
        ComputerConfig(enabled=True, **wrong)
