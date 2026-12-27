"""Voice as a surface of its bound room: hearing a woken utterance, speaking, and the player."""

from nora.voice import wire as wire
from nora.voice.adapters.call_offers import CallOfferItem as CallOfferItem
from nora.voice.adapters.call_offers import call_offers_route as call_offers_route
from nora.voice.adapters.contract import CONTROLLER as CONTROLLER
from nora.voice.adapters.contract import PLAYER_CALLS as PLAYER_CALLS
from nora.voice.adapters.door_calls import DoorCalls as DoorCalls
from nora.voice.adapters.player import VoicePlayer as VoicePlayer
from nora.voice.adapters.player import player_part as player_part
