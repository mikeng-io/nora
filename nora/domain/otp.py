"""One-time codes: the closed vocabularies `nora.app.otp` passes and the metrics'
help text reads (the label-vocabulary rule: one constant, not a list written out
twice). Standard library only, like the rest of `nora.domain`."""

from __future__ import annotations

#: Why a code was asked for. `sign_in` is the portal; `adopt` is reserved for
#: confirming somebody before Nora adopts them. The table's CHECK says the same.
PURPOSES: tuple[str, ...] = ("sign_in", "adopt")


#: How a request for a code ended. Every one of them answers the caller the
#: same way, so these are the only place the difference is visible.
REQUEST_OUTCOMES: tuple[str, ...] = (
    "recorded",      # recorded without its code, for the process holding the platform to send
    "unknown",       # the identifier names nobody, or no current binding holds it
    "no_account",    # a known person with no account on that platform taking a DM
    "unavailable",   # the account or the record could not be read or written
    "rate_limited",  # this person was issued `max_per_hour` or `max_per_day` codes already
)

#: How a sender's claim of a recorded request ended. A claimed request is spent
#: whatever happens next: no other sender makes a second code for it.
SEND_OUTCOMES: tuple[str, ...] = (
    "sent",          # the code reached the platform
    "send_failed",   # every guard passed and the platform refused it, or a guard refused it
    "changed",       # the binding or the person changed since the request: nothing sent
    "unavailable",   # the account could not be checked again: nothing sent
)

#: How a check of a code ended.
CHECK_OUTCOMES: tuple[str, ...] = (
    "ok",            # the right code for a live challenge: the person is returned
    "refused",       # wrong, spent, expired, superseded, worn out or unknown
    "unavailable",   # code storage or the current identity authority could not answer
)


class OtpUnavailableError(RuntimeError):
    """The code or current identity authority could not be checked."""
