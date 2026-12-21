"""Settings for the skill catalogue each pass loads from."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class SkillsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # How many learned skills one unit's catalogue lists: each one's name and when-to-load line
    # rides every prompt in that unit. Zero lists none.
    learned_per_unit: int = Field(default=8, ge=0, le=64)
