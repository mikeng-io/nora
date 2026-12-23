"""Whether whoever asked for work is still there. An HTTP server goes on with a request whose
client has left, so work that has to wait for its turn asks this before it starts.
"""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar


def _always() -> bool:
    return True


#: Set for one request by whoever can see its client; without it the asker is taken to be there.
asker_is_there: ContextVar[Callable[[], bool]] = ContextVar("asker_is_there", default=_always)
