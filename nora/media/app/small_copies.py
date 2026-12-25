"""Makes the small copy of every held picture and video, and the clean film of every video of a
shared room, a few at a time and newest first, and deletes each with its original. Whether an
original may still be read decides both, so whatever ends it, its copy ends too. Nothing here logs
a hash."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Generic, Protocol, TypeVar

from nora.domain.ports import BlobStore
from nora.media.domain.small_copies import (
    MAKE_SECONDS,
    CannotBeMadeError,
    Leaving,
    MakingFailedError,
    Original,
    SmallCopyMaker,
    SmallCopyStore,
)
from nora.obs.metrics import Metrics


class Made(Protocol):
    @property
    def data(self) -> bytes: ...


M = TypeVar("M", bound=Made)

log = logging.getLogger("nora.media.small_copies")

TICK_SECONDS = 60.0
#: The most made in one tick, which also bounds the catch-up over what was held before.
MADE_A_TICK = 20
#: The same for the clean films, which are large: small copies must not wait long for them.
FILMS_A_TICK = 3
#: Few: whether other rows name the same bytes reads every message that holds a file, each time.
DELETED_A_TICK = 10
#: So many originals in a row whose bytes could not be read or written end the tick: the store is
#: down. Each rests, and is tried after those never tried.
STORE_IS_DOWN = 3
#: Bytes put this recently are not deleted: a row that names them may still be on its way.
PUT_GRACE_SECONDS = 3600.0


class SmallCopies(Generic[M]):
    """One kind of copy. `then` is another kind, seen to after this one in the same loop, so that
    two are never made at once; `most` are made in a tick, and `counted` is the metric of its
    outcomes."""

    def __init__(
        self, *, store: SmallCopyStore[M], maker: SmallCopyMaker[M], blobs: BlobStore,
        metrics: Metrics, making: bool, make_seconds: float = MAKE_SECONDS,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        most: int = MADE_A_TICK, counted: str = "nora_small_copies_total",
        then: SmallCopies[Any] | None = None,
    ) -> None:
        self._most = most
        self._counted = counted
        self._then = then
        self._store = store
        self._maker = maker
        self._blobs = blobs
        self._metrics = metrics
        self._making = making
        self._make_seconds = make_seconds
        self._sleep = sleep

    async def run(self) -> None:
        while True:
            await self._sleep(TICK_SECONDS)
            kind: SmallCopies[Any] | None = self
            while kind is not None:
                try:
                    await kind.tick()
                except Exception as exc:  # noqa: BLE001 - its traceback could name a picture
                    log.error("media copies: a tick failed: %s", type(exc).__name__)
                    self._metrics.inc("nora_errors_total", stage="media_copies")
                kind = kind._then

    async def tick(self) -> None:
        await self._store.let_go()
        for copy in await self._store.leaving(limit=DELETED_A_TICK):
            await self._delete(copy)
        if self._making:
            await self._make_due()

    async def _delete(self, copy: Leaving) -> None:
        """Forget the copy once its bytes are gone or another row's; else let the others past."""
        try:
            if copy.named_elsewhere or await self._blobs.delete(
                    key=copy.sha256, idle_seconds=PUT_GRACE_SECONDS) != "kept":
                await self._store.gone(copy.original)
                return
        except Exception as exc:  # noqa: BLE001 - tried again; one never stops the others
            self._store_failed("deletion", exc)
        await self._store.rest(copy.original)

    async def _make_due(self) -> None:
        made: dict[str, str] = {}
        unanswered = 0
        try:
            for original in await self._store.without_copy(limit=self._most):
                try:
                    sha256 = await self._make(original)
                except Exception as exc:  # noqa: BLE001 - what is stored is at fault, or its store
                    self._store_failed("read, start or write", exc)
                    await self._store.rest(original.sha256)
                    unanswered += 1
                    if unanswered == STORE_IS_DOWN:
                        break
                    continue
                unanswered = 0
                if sha256 is not None:
                    made[original.sha256] = sha256
        finally:  # What was made before a failure is shown all the same.
            if made:
                await self._store.keep(made)
                self._metrics.inc(self._counted, len(made), outcome="made")

    def _store_failed(self, what: str, exc: Exception) -> None:
        log.error("media copies: a %s failed: %s", what, type(exc).__name__)
        self._metrics.inc("nora_errors_total", stage="media_copies")

    async def _make(self, original: Original) -> str | None:
        """The stored copy's hash, or None; raises what a store does, or a maker unable to start."""
        if original.too_large:
            await self._failed(original, for_good=True)
            return None
        data = await self._blobs.get(key=original.sha256)
        try:
            if data is None:
                raise MakingFailedError
            async with asyncio.timeout(self._make_seconds):
                made = await self._maker.make(data, video=original.is_video)
        except CannotBeMadeError as exc:
            await self._failed(original, for_good=True, size=exc.size)
            return None
        except (MakingFailedError, TimeoutError):  # Out of time, of memory or of luck: a try.
            await self._failed(original, for_good=False)
            return None
        sha256 = hashlib.sha256(made.data).hexdigest()
        if not await self._store.begin(original.sha256, sha256, made):
            return None
        await self._blobs.put(data=made.data)
        return sha256

    async def _failed(
        self, original: Original, *, for_good: bool, size: tuple[int, int] | None = None,
    ) -> None:
        await self._store.failed(original.sha256, for_good=for_good, size=size)
        self._metrics.inc(
            self._counted, outcome="impossible" if for_good else "failed")
