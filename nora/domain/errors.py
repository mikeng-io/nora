"""Infrastructure failures stay silent. Surface failure of an explicitly requested tool because
silence would leave the requester unsure whether the request was heard.
"""

from __future__ import annotations

from enum import Enum


class FailureClass(Enum):
    INFRASTRUCTURE = "infrastructure"   # LLM error, timeout, adapter down -> silent
    GUARD_VETO = "guard_veto"           # ReplyGuard refused -> silent
    REQUESTED_TOOL = "requested_tool"   # a tool the user asked for failed -> disclosable

    @property
    def disclosable(self) -> bool:
        return self is FailureClass.REQUESTED_TOOL


class NoraError(Exception):
    """Classify unknown failures as infrastructure so an uncategorized error cannot trigger
    speech.
    """

    def __init__(
        self, message: str, *, failure_class: FailureClass = FailureClass.INFRASTRUCTURE
    ) -> None:
        super().__init__(message)
        self.failure_class = failure_class


class PartialReplyError(NoraError):
    """Preserve prose produced before Strands signalled the token limit because the reply may
    still be deliverable.
    """

    def __init__(self, partial_text: str) -> None:
        super().__init__("model cut off at max_tokens with a partial reply")
        self.partial_text = partial_text
