"""Decide engagement from normalized triggers without I/O for text matches."""

from __future__ import annotations

from collections.abc import Set

from nora.domain.models import NormalizedMessage
from nora.domain.ports import EngageDecision, EngagePolicy
from nora.tag import is_tagged


class TriggerTextPolicy:
    """Satisfies `nora.domain.ports.EngagePolicy`."""

    def __init__(self, trigger_text: str) -> None:
        self._trigger_text = trigger_text

    async def should_engage(self, *, message: NormalizedMessage) -> EngageDecision:
        # Share boundary, code-span and Unicode handling with the tag matcher.
        if is_tagged(message.body, self._trigger_text):
            return EngageDecision(engage=True, reason="trigger_text")
        return EngageDecision(engage=False, reason="no_trigger")


class MentionPolicy:
    """Use structured mention IDs because Signal puts a placeholder in the text. Tagging everyone
    wakes her too, on every platform that can say it, under its own reason."""

    def __init__(self, self_ids: Set[str]) -> None:
        self._self_ids = self_ids

    async def should_engage(self, *, message: NormalizedMessage) -> EngageDecision:
        if tag := message.addressed_by_tag(self._self_ids):
            return EngageDecision(engage=True, reason=tag)
        return EngageDecision(engage=False, reason="no_trigger")


class ReplyToNoraPolicy:
    """Treat a direct reply to Nora's own message as addressing her. Match the quoted author's id,
    never a display name, which anyone can set to impersonate her."""

    def __init__(self, self_ids: Set[str]) -> None:
        self._self_ids = self_ids

    async def should_engage(self, *, message: NormalizedMessage) -> EngageDecision:
        quote = message.quote
        if quote and self._self_ids and quote.author_id in self._self_ids:
            return EngageDecision(engage=True, reason="reply_to_nora")
        return EngageDecision(engage=False, reason="no_trigger")


class VoiceNotePolicy:
    """Engage on the voice note itself so failed transcription or an absent wake word cannot
    silently discard it."""

    async def should_engage(self, *, message: NormalizedMessage) -> EngageDecision:
        if any(ref.voice_note for ref in message.media):
            return EngageDecision(engage=True, reason="voice_note")
        return EngageDecision(engage=False, reason="no_trigger")


class VoiceWakePolicy:
    """Treat a spoken wake word as an explicit tag so the audited transcript also receives an
    audible reply."""

    async def should_engage(self, *, message: NormalizedMessage) -> EngageDecision:
        if message.raw.get("voice") is True:
            return EngageDecision(engage=True, reason="voice_wake")
        return EngageDecision(engage=False, reason="no_trigger")


class CompositePolicy:
    """First match wins. Satisfies `EngagePolicy`.

    Deterministic policies first, short-circuiting, so a later failing or
    slower policy can never stop an explicit tag from working.

    """

    def __init__(self, policies: tuple[EngagePolicy, ...]) -> None:
        self._policies = policies

    async def should_engage(self, *, message: NormalizedMessage) -> EngageDecision:
        if message.by_bot:  # two agents in one room would answer each other without end
            return EngageDecision(engage=False, reason="from_bot")
        for policy in self._policies:
            decision = await policy.should_engage(message=message)
            if decision.engage:
                return decision
        return EngageDecision(engage=False, reason="no_trigger")
