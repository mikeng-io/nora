"""Outcomes shared by observations that can establish presence or absence."""

from typing import Literal

Outcome = Literal["ok", "nothing_found", "unavailable"]
