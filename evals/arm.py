"""What one arm of a reflection comparison changes: its instruction and its model."""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field

from evals.judge_lock import file_digest

REFLECTION = Path("nora/prompts/reflection")
_WAKE = Path("passes/wake.md")


class PlannedArm(BaseModel):
    """What the plan approves: the file's digest and the model's name. None: as configured."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    instruction: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None
    model: str | None = None


def arm_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--reflection-instruction", type=Path, metavar="FILE",
                        help="a reflection's instruction, in place of the checkout's own")
    parser.add_argument("--reflection-model", metavar="NAME",
                        help="the model a reflection asks, in place of the configured one")


def planned_arm(args: argparse.Namespace) -> PlannedArm | None:
    path = getattr(args, "reflection_instruction", None)
    model = getattr(args, "reflection_model", None)
    if path is None and model is None:
        return None
    return PlannedArm(instruction=file_digest(path) if path is not None else None, model=model)


def with_model(cfg: Any, arm: PlannedArm | None) -> Any:
    if arm is None or arm.model is None:
        return cfg
    return cfg.model_copy(update={"dreamer": cfg.dreamer.model_copy(update={"model": arm.model})})


def arm_overrides(
    arm: PlannedArm | None, instruction: Path | None, *, root: Path, directory: Path,
) -> dict[str, Any]:
    """The subject's settings for this arm; its instruction stands among the checkout's others."""
    overrides: dict[str, Any] = {}
    if arm is None:
        return overrides
    if arm.model is not None:
        overrides["dreamer.model"] = arm.model
    if arm.instruction is not None:
        assert instruction is not None
        prompts = directory / "reflection"
        shutil.copytree(root / REFLECTION, prompts)
        shutil.copyfile(instruction, prompts / _WAKE)
        if file_digest(prompts / _WAKE) != arm.instruction:
            raise ValueError("the reflection's instruction changed after plan approval")
        overrides["dreamer.dir"] = prompts
    return overrides
