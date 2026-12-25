"""`[computer.code_interpreter]`: which computer an installation rents on AWS."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from nora.computer.wire import settings
from nora.config import ComputerConfig
from nora.infra.computer.code_interpreter import MAX_TRANSFER_BYTES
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


def test_a_file_may_be_as_large_as_the_rented_one_can_hand_over():
    """What she is told about a file that is too large names this size."""
    def sizes(**given) -> tuple[int, int]:
        told = settings(SimpleNamespace(computer=ComputerConfig(**given))).computer_settings
        return told.export_max_bytes, told.import_max_bytes

    rented = {"code_interpreter": {"arn": ARN}}
    assert sizes(**rented) == (MAX_TRANSFER_BYTES, MAX_TRANSFER_BYTES)
    assert sizes(**rented, import_max_bytes=1000) == (MAX_TRANSFER_BYTES, 1000)
    assert sizes() == (25 * 1024 * 1024, 25 * 1024 * 1024)
