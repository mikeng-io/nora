"""Malformed requests fail closed before framing can turn them into prompt text."""

from __future__ import annotations

from unittest import mock

import pytest

from nora.app.fire import (
    proactive_occasion,
    relay_occasion,
)
from nora.domain import framing
from tests.builders import HONG_KONG
from tests.unit.test_fire_path import _proactive_row

NOT_STR = [None, 5, b"x", ["a"]]
IDS = ["none", "int", "bytes", "list"]


@pytest.mark.parametrize("value", NOT_STR, ids=IDS)
def test_a_request_whose_text_is_not_a_str_fails_the_turn_closed(value):
    with pytest.raises(TypeError):
        proactive_occasion([_proactive_row(text=value)], HONG_KONG)


@pytest.mark.parametrize("value", NOT_STR, ids=IDS)
def test_the_body_builder_refuses_a_non_str_text(value):
    with pytest.raises(TypeError):
        framing.RequestBody(("fine", value)).render()  # type: ignore[arg-type]


def test_a_relay_with_no_requester_is_refused_not_rendered_nameless():
    with pytest.raises(AttributeError):
        relay_occasion(
            destination=mock.Mock(platform="signal", primary_id="c"),
            requester=None, text="t", from_platform="discord",  # type: ignore[arg-type]
        )
    with pytest.raises(AttributeError):
        framing.RelayHeader(None, "discord").render()  # type: ignore[arg-type]


@pytest.mark.parametrize("value", ["1", b"1", None, [1]], ids=["str", "bytes", "none", "list"])
def test_a_bare_number_slot_refuses_what_is_not_a_number(value):
    with pytest.raises(TypeError):
        framing._figure(value)  # type: ignore[arg-type]
