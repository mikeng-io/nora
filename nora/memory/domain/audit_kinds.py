"""What a pass and its tools are in the audit log, and how the words her passes and tools end with
are told there."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from nora.domain.audit_log import AuditKind, Status
from nora.memory.domain.admission_proposals import Occasion

#: OCSF's API Activity, by an activity it has no number for.
_RAN = (6003, 99)

ANSWER = AuditKind("pass.answer", {
    "en": "Answered", "zh-Hant-HK": "作出回覆", "zh-Hans": "作出回复"}, _RAN)
CALL = AuditKind("pass.call", {
    "en": "Was in a voice call", "zh-Hant-HK": "參與語音通話", "zh-Hans": "参与语音通话"}, _RAN)
INITIATIVE = AuditKind("pass.initiative", {
    "en": "Considered saying something herself", "zh-Hant-HK": "考慮主動發言",
    "zh-Hans": "考虑主动发言"}, _RAN)
REFLECTION = AuditKind("pass.reflection", {
    "en": "Reflected on what happened", "zh-Hant-HK": "整理發生過的事",
    "zh-Hans": "整理发生过的事"}, _RAN)
REVIEW = AuditKind("pass.review", {
    "en": "Checked earlier guesses", "zh-Hant-HK": "檢視先前的推測",
    "zh-Hans": "检视先前的推测"}, _RAN)
TOOL_USE = AuditKind("tool.use", {
    "en": "Used a tool", "zh-Hant-HK": "使用工具", "zh-Hans": "使用工具"}, _RAN, of="tool")

#: The two occasions left out only stamp what is written: no pass runs for them.
PASS_KINDS: Mapping[Occasion, AuditKind] = MappingProxyType({
    "called": ANSWER, "live": CALL, "proactive": INITIATIVE, "wake": REFLECTION, "review": REVIEW})

#: The words a pass ends with. One that is not here is a fault.
_PASS_ENDS: Mapping[str, tuple[Status, str]] = MappingProxyType({
    "silent": ("success", "silent"),
    "timeout": ("failure", "timeout"),
    **dict.fromkeys(("bound", "cut_off", "max_tokens", "limit_turns", "limit_total_tokens",
                     "limit_output_tokens"), ("failure", "limit")),
    "llm_error": ("failure", "provider"),
    **dict.fromkeys(("veto", "refused_commit"), ("failure", "refused")),
    # What she would say may not be shown in that room now.
    "held": ("failure", "denied"),
    "no_send_call": ("failure", "unfinished"),
    "cancelled": ("failure", "stopped"),
    "room_busy": ("failure", "room_busy"),
    "access_unread": ("failure", "access_unread"),
})

#: What a tool answered with. That there is nothing is an answer.
TOOL_ENDS: Mapping[str, tuple[Status, str | None]] = MappingProxyType({
    **dict.fromkeys(("success", "ok", "nothing_found", "not_found", "no_route", "not_on_route",
                     "ambiguous", "partial", "superseded", "not_applicable", "queued", "expired",
                     "pending", "building", "started",
                     "already_present"), ("success", None)),
    "unavailable": ("failure", "unavailable"),
    "denied": ("failure", "denied"),
    **dict.fromkeys(("refused", "conflict", "held_for_review", "bad_arguments", "bad_request",
                     "not_an_image"), ("failure", "refused")),
    **dict.fromkeys(("error", "failed", "fail", "store_failed"), ("failure", "error")),
    "cancelled": ("failure", "stopped"),
    "uncertain": ("unknown", "unconfirmed"),
})


def pass_end(word: str | None) -> tuple[Status, str | None]:
    return ("success", None) if word is None else _PASS_ENDS.get(word, ("failure", "error"))


def tool_end(word: str) -> tuple[Status, str | None]:
    """A word that is not known says neither that it worked nor that it failed."""
    return TOOL_ENDS.get(word, ("unknown", "unconfirmed"))
