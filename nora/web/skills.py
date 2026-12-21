"""The private portal reads complete skills from the authored skill directory without changing
on-demand prompt activation. Skip malformed files with a warning, including authority keys, so one
refusal cannot sink the endpoint. Only strict checks block such files before shipping."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from nora.skills.loader import SkillStore


def _scan(
    skills_dir: Path,
    variants: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    if not skills_dir.is_dir():
        return []
    store = SkillStore(skills_dir, strict=False, variants=variants)
    return [
        {
            "name": skill.name,
            "description": skill.description,
            "instructions": skill.instructions,
        }
        for skill in store.available()
    ]


async def build_skills_payload(
    *, skills_dir: Path, variants: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Include instructions for the private portal. A missing directory means no configured skills.
    Offload synchronous scans so slow disks cannot stall other requests."""
    return await asyncio.to_thread(_scan, skills_dir, variants)
