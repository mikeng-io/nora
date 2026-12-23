"""The recognition settings: off by default, and matched only on this machine."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from nora.config import RecognitionConfig


@pytest.mark.parametrize(("url", "local"), [
    ("http://face-recogniser:8000", True), ("http://127.0.0.1:8000", True),
    ("http://localhost:8000", True), ("https://faces.example.com", False),
    ("http://192.0.2.10:8000", False), ("face-recogniser:8000", False), ("", False),
])
def test_recognition_cannot_be_enabled_with_a_matcher_not_known_to_be_on_this_machine(
    url: str, local: bool,
) -> None:
    assert RecognitionConfig(url=url).enabled is False
    if local:
        assert RecognitionConfig(enabled=True, url=url).url == url
    else:
        with pytest.raises(ValidationError, match="must be on this machine"):
            RecognitionConfig(enabled=True, url=url)
