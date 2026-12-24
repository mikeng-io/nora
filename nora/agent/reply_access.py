"""Ask again, before each thing a turn sends, whether whoever it answers may still be answered
there. Admission asked when the message arrived; a grant can end while the model works."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from ..domain.events import Event
from ..domain.models import NormalizedMessage
from ..memory import ActRefused

log = logging.getLogger("nora.agent.reply_access")

#: The outcomes of a send this stops: a refusal, and an answer that could not be had.
NOT_ALLOWED = "not_allowed"
ACCESS_UNAVAILABLE = "access_unavailable"


class ReplyAccess:
    """One turn's `speak` question. A refusal stands for the rest of the turn. So does an answer
    that could not be had before anything left, because the whole turn can then run again."""

    def __init__(
        self, access: Any, *, platform: str, conversation_id: str, metrics: Any,
        sender_id: str = "", person_id: str | None = None,
    ) -> None:
        self._access = access
        self._platform = platform
        self._conversation_id = conversation_id
        self._metrics = metrics
        self._sender_id = sender_id
        self._person_id = person_id
        self._stopped = ""
        self._let_out = False

    @classmethod
    def of_sender(cls, access: Any, message: NormalizedMessage, metrics: Any) -> ReplyAccess:
        return cls(access, platform=message.platform, conversation_id=message.conversation_id,
                   sender_id=message.sender_id, metrics=metrics)

    @property
    def refused(self) -> bool:
        """Whether the turn may send nothing more."""
        return bool(self._stopped)

    @property
    def waits(self) -> bool:
        """Whether the turn said nothing only because the question could not be answered."""
        return self._stopped == ACCESS_UNAVAILABLE and not self._let_out

    async def ask(self) -> bool | None:
        """Whether they may be answered now; None when that cannot be told."""
        try:
            person_id = self._person_id
            if person_id is None:
                person = await self._access.resolve_ref(self._platform, self._sender_id)
                person_id = person.person_id if person is not None else None
            verdict = await self._access.permitted(
                platform=self._platform, conversation_id=self._conversation_id,
                person_id=person_id)
        except Exception as error:  # noqa: BLE001 — an outage is no permission
            log.warning("access could not be asked before a send (%s)", type(error).__name__)
            return None
        return None if verdict.must_wait else verdict.allowed

    async def allowed(self) -> bool:
        """True when a send may go now; raises `ActRefused` with the outcome when it may not."""
        if self._stopped:
            raise ActRefused(self._stopped)
        answer = await self.ask()
        if answer:
            self._let_out = True
            return True
        if answer is None:
            log.warning("send withheld: access is unavailable (platform=%s)", self._platform)
            self._metrics.inc("nora_errors_total", stage="reply_access", platform=self._platform)
            if not self._let_out:
                self._stopped = ACCESS_UNAVAILABLE
            raise ActRefused(ACCESS_UNAVAILABLE)
        log.warning("send withheld: no longer allowed here (platform=%s)", self._platform)
        self._metrics.inc("nora_denied_senders_total", platform=self._platform)
        self._stopped = NOT_ALLOWED
        raise ActRefused(NOT_ALLOWED)


def asked_by(access: Any, occasion: Event, metrics: Any) -> bool | Callable[[], Awaitable[bool]]:
    """The check for a turn nobody's message started. One that no person asked for has nobody to
    ask about: it rests on its pass and its room."""
    if occasion.person_id is None:
        return True
    return ReplyAccess(access, platform=occasion.platform, metrics=metrics,
                       conversation_id=occasion.conversation_id,
                       person_id=occasion.person_id).allowed
