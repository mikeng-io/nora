"""The private portal reads complete skills from the authored skill directories, core's and each
enabled plugin's, without changing on-demand prompt activation. Skip malformed files with a
warning, including authority keys, so one refusal cannot sink the endpoint. Only strict checks
block such files before shipping."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from nora.skills.loader import SkillStore


def _scan(
    skills_dir: Path | Sequence[Path],
    variants: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    dirs = [skills_dir] if isinstance(skills_dir, Path) else list(skills_dir)
    if not any(d.is_dir() for d in dirs):
        return []
    store = SkillStore(dirs, strict=False, variants=variants)
    return [
        {
            "name": skill.name,
            "description": skill.description,
            "instructions": skill.instructions,
        }
        for skill in store.available()
    ]


async def build_skills_payload(
    *, skills_dir: Path | Sequence[Path], variants: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Include instructions for the private portal. A missing directory means no configured skills.
    Offload synchronous scans so slow disks cannot stall other requests."""
    return await asyncio.to_thread(_scan, skills_dir, variants)
