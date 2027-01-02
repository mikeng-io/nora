"""Build the shipped doctrine for tests and golden captures."""

from pathlib import Path

from nora.agent.registry import ToolRegistry
from nora.doctrine.loader import DoctrineStore
from nora.obs.metrics import Metrics
from tests.builders import HONG_KONG

# Keep these runtime_context values shared by tests and the captured
# tests/fixtures/tag_doctrine_bodies.txt, which uses the same builder.
DOCTRINE_CANARY = "test-canary"
DOCTRINE_DISPLAY_NAME = "Nora"
DOCTRINE_TRIGGER = "nora.000"


def build_test_doctrine_store() -> DoctrineStore:
    """The shipped doctrine, assembled the way the composition root assembles it.

    Module-level, not fixture-only, so a one-off script can build the identical
    store outside a pytest run — that is how
    `tests/fixtures/tag_doctrine_bodies.txt` is captured.
    """
    return DoctrineStore(
        Path("nora/doctrine"), strict=True, reload="startup",
        canary=DOCTRINE_CANARY, display_name=DOCTRINE_DISPLAY_NAME,
        trigger=DOCTRINE_TRIGGER, language_hint="zh-HK",
        tool_names=ToolRegistry(zone=HONG_KONG).tool_names(),
        metrics=Metrics(),
    )
