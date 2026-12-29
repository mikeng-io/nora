"""How a refused event of an intention is put right."""

from nora.memory.domain.admission import Refusal


def _event_note(field: str) -> str:
    return {
        "event": "Give since, date or places, each only as somebody said it.",
        "event.since": "Write since as a time with its hour. When no hour was said, give date.",
        "event.until": "Give until with since, as a time after it.",
        "event.date": "Write date as one day, such as 2026-10-02, and leave out since.",
        "event.part_of_day": "Give part_of_day only with date.",
        "event.places": "Name each place in a few words on one line, at most eight of them.",
        "event.created_by": "Name the person whose own message you cite, or leave created_by out.",
    }.get(field, "Use only since, until, date, part_of_day, places and created_by.")


_EVENT_REFUSALS = {
    ("missing_evidence", "event"): "Cite the message that says when or where it takes place.",
    ("illegal_endpoints", "event"): "Put the event on the intention this one serves, the one that "
        "stays open until it is over. This one, a step such as a reminder, carries none: leave "
        "event out, or give null to remove one it holds.",
    ("unresolved_identity", "event.created_by"): "For created_by use the identity ID or a shown "
        "person's entity handle or full ID, or leave created_by out.",
    ("illegal_transition", "event.created_by"): "Who asked for the event stays who it was. Leave "
        "created_by out when you change the event.",
}


def event_repair(outcome: Refusal, raw: object) -> str | None:
    """The note for a refused event, where this pass was offered one."""
    if not isinstance(raw, dict) or raw.get("op") not in ("open", "revise"):
        return None
    if outcome.reason == "invalid_field" and outcome.field.partition(".")[0] == "event":
        return _event_note(outcome.field)
    return _EVENT_REFUSALS.get((outcome.reason, outcome.field))
