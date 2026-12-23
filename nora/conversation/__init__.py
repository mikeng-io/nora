"""Rooms, the record and messages. `wire` resolves lazily, as in `nora.documents`: the API
route below stays importable by the composition root without the tool adapter tree."""

from typing import Any

from nora.conversation.adapters.api import messages_route as messages_route
from nora.conversation.adapters.bridge_event import ENVELOPE_MAX_BYTES as ENVELOPE_MAX_BYTES
from nora.conversation.adapters.bridge_event import (
    bridge_event_operations_route as bridge_event_operations_route,
)
from nora.conversation.adapters.card_pictures import (
    card_pictures_blob_route as card_pictures_blob_route,
)
from nora.conversation.adapters.owed_turns import SqlOwedTurns as SqlOwedTurns
from nora.conversation.adapters.portal_message import SqlPortalLines as SqlPortalLines
from nora.conversation.adapters.portal_message import (
    message_operations_route as message_operations_route,
)
from nora.conversation.app.asked_about import about_names as about_names
from nora.conversation.app.asked_about import about_reader as about_reader
from nora.conversation.app.audience import DirectChangeAudience as DirectChangeAudience
from nora.conversation.app.card_pictures import CardPictureReads as CardPictureReads
from nora.conversation.domain.direct_transcript import DirectAccess as DirectAccess
from nora.conversation.domain.direct_transcript import OwedTurns as OwedTurns
from nora.conversation.domain.direct_transcript import TranscriptRows as TranscriptRows
from nora.conversation.domain.portal_message import PortalLines as PortalLines
from nora.domain.cards import card_words as card_words
from nora.domain.cards import is_card_key as is_card_key
from nora.domain.cards import read_card as read_card


def __getattr__(name: str) -> Any:
    if name == "wire":
        import importlib

        return importlib.import_module(f"{__name__}.wire")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
