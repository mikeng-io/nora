"""Rooms, the record and messages. `wire` resolves lazily, as in `nora.documents`: the API
route below stays importable by the composition root without the tool adapter tree."""

from typing import Any

from nora.conversation.adapters.api import messages_route as messages_route
from nora.conversation.domain.direct_transcript import DirectScope as DirectScope
from nora.conversation.domain.direct_transcript import DirectScopeSource as DirectScopeSource
from nora.conversation.domain.direct_transcript import TranscriptRows as TranscriptRows


def __getattr__(name: str) -> Any:
    if name == "wire":
        import importlib

        return importlib.import_module(f"{__name__}.wire")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
