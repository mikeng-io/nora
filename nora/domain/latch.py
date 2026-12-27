"""Gate platform liveness locally so a hung upstream cannot stall health checks before
promotion. Promoted calls reach the adapter.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable
from typing import Any

from nora.domain.platform_state import ACCOUNT_LOST, ACCOUNT_UNREAD, NOT_SET_UP
from nora.domain.ports import AdapterHealth, ReactionResult, SendResult

log = logging.getLogger("nora.domain.latch")

_GATED = ("send", "react", "health")


class LatchState:
    """The one mutable fact: why this adapter is degraded, or `""` when it is not."""

    __slots__ = ("reason",)

    def __init__(self) -> None:
        self.reason = ""


def _refusal(name: str, adapter: Any) -> Any:
    if name == "react":
        # `supported=False`: a degraded adapter cannot try at all, the same
        # shape as a wiring gap (`indicate` counts the two differently).
        return ReactionResult(ok=False, supported=False)
    if name == "health":
        # One that waits to be set up is closed, and nothing about it is amiss.
        return AdapterHealth(platform=adapter.platform, connected=False,
                             degraded=adapter._latch.reason != NOT_SET_UP,
                             signed_out=adapter._latch.reason in (ACCOUNT_LOST, ACCOUNT_UNREAD),
                             detail=adapter._latch.reason)
    # `send` and every extra send path a subclass names: NOT retryable — the
    # registry's recovery, not a caller's retry, is what clears it.
    return SendResult(ok=False)


def _gate(name: str, method: Callable[..., Any]) -> Callable[..., Any]:
    if getattr(method, "__latch_gated__", False):
        return method

    @functools.wraps(method)
    async def gated(self: Any, *args: Any, **kwargs: Any) -> Any:
        if self._latch.reason:
            if name != "health":
                log.debug("refusing %s on %s: degraded (%s)",
                          name, self.platform, self._latch.reason)
            return _refusal(name, self)
        return await method(self, *args, **kwargs)

    gated.__latch_gated__ = True  # type: ignore[attr-defined]
    return gated


class DegradeLatch:
    """Mixin: `degrade(reason)`, `promote()`, `degraded`, `degraded_reason`."""

    platform: str
    #: Further public SEND paths a subclass exposes besides `send` (answered
    #: with `SendResult(ok=False)` while latched), e.g. a body other adapters
    #: delegate to.
    latch_send_paths: tuple[str, ...] = ()

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        for name in (*_GATED, *cls.__dict__.get("latch_send_paths", ())):
            method = cls.__dict__.get(name)
            if method is not None:
                setattr(cls, name, _gate(name, method))

    @property
    def _latch(self) -> LatchState:
        state = self.__dict__.get("_latch_state")
        if state is None:
            state = LatchState()
            self.__dict__["_latch_state"] = state
        return state

    def share_latch(self, root: DegradeLatch) -> None:
        """Bind this facade to `root`'s latch — one state, never a copy."""
        self.__dict__["_latch_state"] = root._latch

    def degrade(self, reason: str) -> None:
        self._latch.reason = reason or "degraded"
        log.error("%s is ENABLED but DEGRADED: %s. It hears and sends nothing "
                  "until its identity resolves; the other platforms are "
                  "unaffected.", self.platform, self._latch.reason)

    def await_setup(self) -> None:
        """Latch a platform nothing was given for yet: closed as a degraded one is, and no
        fault."""
        self._latch.reason = NOT_SET_UP
        log.info("%s is not set up: it hears and sends nothing until it is", self.platform)

    def lose_account(self, reason: str) -> None:
        """Latch a platform that had an account and has none now: only a person mends it."""
        if self._latch.reason != reason:
            log.error("%s has LOST its account (%s): it was connected before and is told there is "
                      "none now. It hears and sends nothing until somebody connects it again.",
                      self.platform, reason)
        self._latch.reason = reason

    def promote(self) -> None:
        self._latch.reason = ""

    @property
    def degraded(self) -> bool:
        return bool(self._latch.reason)

    @property
    def degraded_reason(self) -> str:
        return self._latch.reason
