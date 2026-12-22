"""Share status notes across social backends because they shape the model's next action.
Nothing a bridge says may land in a note. Call sites take dict(...): these are shared
constants, and a caller that mutated one would edit every later result.
"""

from __future__ import annotations

from typing import Any

#: The call itself failed — transport, a non-200, an envelope that does not
#: match the documented shape, a backend that is not wired. «I could not look»,
#: NEVER «I looked and there was nothing».
UNAVAILABLE: dict[str, Any] = {
    "status": "unavailable",
    "note": "I couldn't read that just now. Say so. Don't answer as if "
            "you'd checked.",
}

#: Ask for clarification because multiple listed accounts cannot establish which one was meant.
AMBIGUOUS: dict[str, Any] = {
    "status": "ambiguous",
    "note": "They have more than one account on file and I can't tell which, "
            "so I didn't look. Say so; don't pick one.",
}

#: Distinguish missing accounts from ambiguity because clarification cannot select an unlisted
#: account.
NO_ACCOUNT: dict[str, Any] = {
    "status": "nothing_found",
    "note": "I don't have an Instagram account on file for them, so I didn't "
            "look. Say that; don't guess one from their name.",
}

#: Do not guess a spelling because the nearest handle can belong to another person.
NO_SUCH_HANDLE: dict[str, Any] = {
    "status": "nothing_found",
    "note": "Instagram has no account with that username. Say so; don't "
            "guess a similar one.",
}

#: Distinguish denied reach from temporary failure because retrying cannot confer permission.
REFUSED: dict[str, Any] = {
    "status": "refused",
    "note": "I only open the stories of people in this conversation whom the "
            "operator has listed. Say it's a boundary.",
}


def not_set_up(platform: str) -> dict[str, Any]:
    """Name disabled platforms from a closed vocabulary so a configuration gap cannot invite
    pointless retries or echo arbitrary input.
    """
    name = {"instagram": "Instagram", "x": "X", "linkedin": "LinkedIn"}.get(platform, "That")
    return {
        "status": "unavailable",
        "note": f"{name} isn't set up for me, so I can't read it. Say so "
                "plainly; it isn't a passing failure.",
    }


#: Supply local wording for completed empty reads because a remote process cannot author model
#: instructions.
NOTHING_FOUND: dict[str, Any] = {
    "status": "nothing_found",
    "note": "I looked and there was nothing there. Say you couldn't find "
            "anything, not that you couldn't check.",
}


def clamp_chars(text: str, max_chars: int) -> tuple[str, bool]:
    """Bound repeated tool context and prefer item boundaries to avoid splitting one result into
    misleading fragments.
    """
    if len(text) <= max_chars:
        return text, False
    cut = text[:max_chars]
    sep = cut.rfind("\n\n")
    if sep > 0:
        cut = cut[:sep].rstrip()
    return cut + " …", True
