"""The index build's media decoders, the only processes a trial's guard lets start.

Inside `decoders_admitted()` the guard admits exactly `ffmpeg` and `ffprobe` as the
embed path invokes them: on a local scratch copy of held bytes, output to a pipe.
"""

from __future__ import annotations

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

__all__ = ["admits", "decoders_admitted"]

_DECODERS = frozenset({"ffmpeg", "ffprobe"})
_ADMITTED: ContextVar[bool] = ContextVar("nora_eval_decoders_admitted", default=False)


@contextmanager
def decoders_admitted() -> Generator[None]:
    token = _ADMITTED.set(True)
    try:
        yield
    finally:
        _ADMITTED.reset(token)


def admits(argv: Any, kwargs: Mapping[str, Any]) -> bool:
    """Whether a `Popen` of `argv` is an admitted decoder: by bare name, never a shell."""
    return (_ADMITTED.get() and isinstance(argv, (list, tuple)) and bool(argv)
            and argv[0] in _DECODERS and not kwargs.get("shell")
            and kwargs.get("executable") is None)
