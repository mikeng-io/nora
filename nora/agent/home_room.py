"""The room whose tools a pass for one unit is given."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class HomeRoom:
    """The policy room that provides the context for scoped tools."""

    unit: str
    platform: str
    conversation_id: str
    conversation_type: str = "group"
    location_trusted: bool = False
