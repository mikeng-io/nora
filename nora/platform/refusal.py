"""When a platform's answer to an act is a refusal, and when it only leaves open what happened."""

from __future__ import annotations


def refused(status: int) -> bool:
    """Whether an HTTP status says that nothing was done. Any other but success may follow an act
    that was done: a server's own trouble, a gateway's, or a request it waited for too long."""
    return 400 <= status < 500 and status != 408
