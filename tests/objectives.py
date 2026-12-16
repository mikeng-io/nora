"""Load shipped reflection prompts once. Tests of live edits use a temporary tree instead.
"""

from pathlib import Path

from nora.instructions.dreamer import DreamerInstructions
from nora.obs.metrics import Metrics

ROOT = Path(__file__).resolve().parents[1]
SHIPPED_DREAMER = ROOT / "nora" / "prompts" / "reflection"


def shipped_objectives() -> DreamerInstructions:
    return DreamerInstructions(
        SHIPPED_DREAMER, reload="startup", strict=True, metrics=Metrics(),
    )


