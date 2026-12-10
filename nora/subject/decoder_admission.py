"""The index build's media decoders, the only processes a trial's guard lets start.

The harness pins absolute `ffmpeg` and `ffprobe` before any guard opens; inside
`decoders_admitted()` the embed path runs exactly those, and the guard admits only them,
in the embed path's own argument shape on a local scratch copy of held bytes.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nora.infra.vision.preprocess import frame_args, pinned_decoders, probe_args

__all__ = ["PinnedDecoders", "admits", "decoders_admitted"]

_SECONDS = re.compile(r"\d+\.\d{3}")


@dataclass(frozen=True, slots=True)
class PinnedDecoders:
    """Absolute, symlink-resolved decoder executables."""

    ffmpeg: str
    ffprobe: str

    @classmethod
    def resolve(cls) -> PinnedDecoders | None:
        """From the harness's own PATH, before a guard opens; `None` if either is missing."""
        found = {name: shutil.which(name) for name in ("ffmpeg", "ffprobe")}
        if not all(found.values()):
            return None
        return cls(**{name: os.path.realpath(str(path)) for name, path in found.items()})


_ADMITTED: ContextVar[PinnedDecoders | None] = ContextVar(
    "nora_eval_decoders_admitted", default=None)


@contextmanager
def decoders_admitted(decoders: PinnedDecoders) -> Generator[None]:
    token = _ADMITTED.set(decoders)
    try:
        with pinned_decoders({"ffmpeg": decoders.ffmpeg, "ffprobe": decoders.ffprobe}):
            yield
    finally:
        _ADMITTED.reset(token)


def _scratch(arg: str) -> bool:
    path = Path(arg)
    return (path.suffix == ".input" and str(path.parent) == tempfile.gettempdir()
            and path.is_file())


def _fits(argv: Sequence[str], template: Sequence[str]) -> bool:
    if len(argv) != len(template):
        return False
    for index in range(1, len(template)):
        got, want = argv[index], template[index]
        if want == "pipe:0":
            if not _scratch(got):
                return False
        elif template[index - 1] == "-ss":
            if not _SECONDS.fullmatch(got):
                return False
        elif got != want:
            return False
    return True


def admits(argv: Any, kwargs: Mapping[str, Any]) -> bool:
    """Whether a `Popen` is a pinned decoder in the embed path's shape, never a shell."""
    decoders = _ADMITTED.get()
    if (decoders is None or kwargs.get("shell") or kwargs.get("executable") is not None
            or not isinstance(argv, (list, tuple)) or not argv):
        return False
    args = [str(arg) for arg in argv]
    if args[0] == decoders.ffmpeg:
        return _fits(args, frame_args(0.0))
    if args[0] == decoders.ffprobe:
        return _fits(args, probe_args())
    return False
