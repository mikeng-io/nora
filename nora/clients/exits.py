"""How the `nora` command's API calls end: one exit code for each group of outcomes."""

from __future__ import annotations

EXIT_OK = 0
EXIT_NOTHING_FOUND = 1
EXIT_WRONG_USE = 2
EXIT_UNAVAILABLE = 3
EXIT_NOT_SIGNED_IN = 4
EXIT_REFUSED = 5

_NOT_DONE = {
    "wrong_use": EXIT_WRONG_USE, "not_signed_in": EXIT_NOT_SIGNED_IN, "denied": EXIT_REFUSED,
    "fresh_proof_required": EXIT_REFUSED,
}
_READ = {**_NOT_DONE, "ok": EXIT_OK, "nothing_found": EXIT_NOTHING_FOUND}
_OPERATION = {**_NOT_DONE, "complete": EXIT_OK, "rejected": EXIT_REFUSED,
              "unsupported": EXIT_REFUSED}


def read_exit(outcome: str) -> int:
    """The exit code of a read: a word that is no read's outcome is `EXIT_UNAVAILABLE`."""
    return _READ.get(outcome, EXIT_UNAVAILABLE)


def operation_exit(outcome: str) -> int:
    """The exit code of an operation. Whatever does not say that all or nothing was done,
    `pending`, `incomplete`, `uncertain` and any word not known here, is `EXIT_UNAVAILABLE`."""
    return _OPERATION.get(outcome, EXIT_UNAVAILABLE)
