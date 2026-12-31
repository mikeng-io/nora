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
from nora.conversation.adapters.drafts_api import (
    approval_operations_route as approval_operations_route,
)
from nora.conversation.adapters.drafts_api import drafts_route as drafts_route
from nora.conversation.adapters.drafts_store import SqlDrafts as SqlDrafts
from nora.conversation.adapters.line_files import line_files_blob_route as line_files_blob_route
from nora.conversation.adapters.notified_devices import SqlNotifiedDevices as SqlNotifiedDevices
from nora.conversation.adapters.notified_devices import SqlOpenPortals as SqlOpenPortals
from nora.conversation.adapters.notified_devices_api import (
    notified_device_operations_route as notified_device_operations_route,
)
from nora.conversation.adapters.notified_devices_api import (
    notified_devices_route as notified_devices_route,
)
from nora.conversation.adapters.owed_turns import SqlOwedTurns as SqlOwedTurns
from nora.conversation.adapters.picks_api import pick_operations_route as pick_operations_route
from nora.conversation.adapters.picks_store import SqlPicks as SqlPicks
from nora.conversation.adapters.portal_message import SqlPortalLines as SqlPortalLines
from nora.conversation.adapters.portal_message import (
    message_operations_route as message_operations_route,
)
from nora.conversation.adapters.rooms_api import reader_rooms_route as reader_rooms_route
from nora.conversation.adapters.web_push import WebPush as WebPush
from nora.conversation.app.asked_about import about_names as about_names
from nora.conversation.app.asked_about import about_reader as about_reader
from nora.conversation.app.audience import DirectChangeAudience as DirectChangeAudience
from nora.conversation.app.audience import DraftChangeAudience as DraftChangeAudience
from nora.conversation.app.audience import holds_direct as holds_direct
from nora.conversation.app.card_pictures import CardPictureReads as CardPictureReads
from nora.conversation.app.device_notices import DeviceNotices as DeviceNotices
from nora.conversation.app.device_notices import DeviceSweep as DeviceSweep
from nora.conversation.app.line_files import LineFileReads as LineFileReads
from nora.conversation.app.notified_devices import DeviceNotifications as DeviceNotifications
from nora.conversation.app.open_portals import LookedAt as LookedAt
from nora.conversation.app.portal_message import PortalMessages as PortalMessages
from nora.conversation.domain.direct_transcript import DirectAccess as DirectAccess
from nora.conversation.domain.direct_transcript import OwedTurns as OwedTurns
from nora.conversation.domain.direct_transcript import TranscriptRows as TranscriptRows
from nora.conversation.domain.drafts import Draft as Draft
from nora.conversation.domain.drafts import DraftReason as DraftReason
from nora.conversation.domain.drafts import DraftRoom as DraftRoom
from nora.conversation.domain.drafts import Drafts as Drafts
from nora.conversation.domain.drafts import StoredState as StoredState
from nora.conversation.domain.line_files import is_line_file_key as is_line_file_key
from nora.conversation.domain.picks import Picks as Picks
from nora.conversation.domain.portal_message import ATTACHMENTS_MAX as ATTACHMENTS_MAX
from nora.conversation.domain.portal_message import AttachedFile as AttachedFile
from nora.conversation.domain.portal_message import PortalLines as PortalLines
from nora.conversation.domain.portal_message import SentFiles as SentFiles
from nora.domain.cards import card_words as card_words
from nora.domain.cards import is_card_key as is_card_key
from nora.domain.cards import read_card as read_card


def __getattr__(name: str) -> Any:
    if name == "wire":
        import importlib

        return importlib.import_module(f"{__name__}.wire")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
