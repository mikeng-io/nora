"""What each platform's native poll accepts, checked before any bridge call so an oversized or
unsupported poll is refused with what to change, never sent and rejected upstream."""

from __future__ import annotations

from dataclasses import dataclass

from nora.domain.utf16 import utf16_len


@dataclass(frozen=True)
class PollLimits:
    """Bounds in the platform's own text unit. `question_max` None: the platform states none.
    `open_hours` None: a poll stays open until somebody closes it."""

    min_options: int
    max_options: int
    option_max: int
    question_max: int | None
    votes: bool
    dms: bool
    open_hours: int | None = None


#: signal-cli 0.14.7 SendPollCreateCommand: 2 to 10 options of 1 to 100 UTF-16 units. Discord API
#: Poll Create Request: up to 10 answers of 55, question 300; apps may not vote. WhatsApp Help
#: Center: up to 12 options of 100, question 255. Votes are sent only where the bridge can send one.
LIMITS: dict[str, PollLimits] = {
    "signal": PollLimits(2, 10, 100, None, votes=True, dms=False),
    "discord": PollLimits(2, 10, 55, 300, votes=False, dms=False, open_hours=24),
    "whatsapp": PollLimits(2, 12, 100, 255, votes=False, dms=True),
}


def poll_problem(platform: str, question: str, options: tuple[str, ...]) -> str | None:
    """What to change before this poll can be created here, or None when it fits."""
    limits = LIMITS.get(platform)
    if limits is None:
        return "This platform cannot carry a poll."
    if not question.strip():
        return "Write a question."
    if limits.question_max is not None and utf16_len(question) > limits.question_max:
        return f"Shorten the question to at most {limits.question_max} characters."
    if not limits.min_options <= len(options) <= limits.max_options:
        return f"Give between {limits.min_options} and {limits.max_options} options."
    if any(not o.strip() for o in options):
        return "Every option needs text."
    if len({o.strip().casefold() for o in options}) != len(options):
        return "Make every option different."
    if any(utf16_len(o) > limits.option_max for o in options):
        return f"Shorten every option to at most {limits.option_max} characters."
    return None


def votes_supported(platform: str) -> bool:
    limits = LIMITS.get(platform)
    return limits is not None and limits.votes
