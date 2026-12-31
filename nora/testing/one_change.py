"""One change over several in-memory stores: what one of them wrote in it is taken back with it."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from contextvars import ContextVar
from typing import Any

_open: ContextVar[dict[int, Callable[[], None]] | None] = ContextVar(
    "fake_one_change", default=None)


@asynccontextmanager
async def one_change(store: object) -> AsyncIterator[None]:
    """All that `store` and the other fakes write inside, or nothing where the block raises."""
    outer, undo = _open.get(), dict[int, Callable[[], None]]()
    token = _open.set(undo)
    try:
        writes(store)
        yield
    except BaseException:
        for back in undo.values():
            back()
        raise
    finally:
        _open.reset(token)
    if outer is not None:
        for store, back in undo.items():
            outer.setdefault(store, back)


class OneChange:
    """`BindingStore.one_change` for a fake."""

    def one_change(self) -> AbstractAsyncContextManager[None]:
        return one_change(self)


def writes(store: object) -> None:
    """Said by a fake before each write: how it stands now is what an open change goes back to."""
    undo = _open.get()
    if undo is None or id(store) in undo:
        return
    held = {name: _copied(value) for name, value in vars(store).items()
            if isinstance(value, dict | set | list)}

    def back() -> None:
        # In place, for a test may hold the collection itself.
        for name, before in held.items():
            now: Any = getattr(store, name)
            now.clear()
            now.extend(before) if isinstance(now, list) else now.update(before)

    undo[id(store)] = back


def _copied(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _copied(one) for key, one in value.items()}
    return value.copy() if isinstance(value, set | list) else value
