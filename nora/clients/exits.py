"""How the `nora` command's API calls end: one exit code for each group of outcomes."""

from __future__ import annotations

EXIT_OK = 0
EXIT_NOTHING_FOUND = 1
EXIT_WRONG_USE = 2
EXIT_UNAVAILABLE = 3
EXIT_NOT_SIGNED_IN = 4
EXIT_REFUSED = 5

_EXITS = {
    "ok": EXIT_OK, "complete": EXIT_OK,
    "nothing_found": EXIT_NOTHING_FOUND,
    "wrong_use": EXIT_WRONG_USE,
    "not_signed_in": EXIT_NOT_SIGNED_IN,
    "denied": EXIT_REFUSED, "rejected": EXIT_REFUSED, "unsupported": EXIT_REFUSED,
    "fresh_proof_required": EXIT_REFUSED,
}


def exit_code(outcome: str) -> int:
    """The exit code of an outcome. Whatever does not say that all or nothing was done, `pending`,
    `incomplete`, `uncertain` and a word not known here, is `EXIT_UNAVAILABLE`."""
    return _EXITS.get(outcome, EXIT_UNAVAILABLE)
