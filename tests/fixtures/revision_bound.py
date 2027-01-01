"""A lower bound for how far a row is followed, so that a test writes no hundreds of versions."""

import sys


def follow_at_most(monkeypatch, versions: int) -> None:
    for name, module in list(sys.modules.items()):
        if name.startswith("nora.") and hasattr(module, "REVISIONS_FOLLOWED"):
            monkeypatch.setattr(module, "REVISIONS_FOLLOWED", versions)
