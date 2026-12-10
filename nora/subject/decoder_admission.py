"""The index build's media decoders, the only processes a trial's guard lets start.

Pinned absolute `ffmpeg`/`ffprobe` run in the embed path's own shape and controls. The
guard closes the subject's own code starting a process by accident; hostile in-process
code (ctypes, native code) is beyond any Python-level patch and out of its scope.
"""

from __future__ import annotations

import inspect
import os
import re
import shutil
import subprocess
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


#: `Popen` controls the embed path itself passes; every other control must be its default.
_POPEN = inspect.signature(subprocess.Popen.__init__)
_CONTROLS: dict[str, tuple[object, ...]] = {
    "bufsize": (0,), "stdin": (subprocess.PIPE, subprocess.DEVNULL),
    "stdout": (subprocess.PIPE, subprocess.DEVNULL),
    "stderr": (subprocess.PIPE, subprocess.DEVNULL), "universal_newlines": (False,),
}


def _same(value: object, expected: object) -> bool:
    return value is expected or (type(value) is type(expected) and value == expected)


def _embed_controls(arguments: Mapping[str, Any]) -> bool:
    return all(
        _same(value, _POPEN.parameters[name].default)
        or any(_same(value, allowed) for allowed in _CONTROLS.get(name, ()))
        for name, value in arguments.items() if name not in ("self", "args")
    )


def admits(call: Sequence[Any], kwargs: Mapping[str, Any]) -> bool:
    """Whether an intercepted `Popen.__init__` call is a pinned decoder in the embed path's
    argument shape and controls; a call that does not bind to `Popen` is refused."""
    decoders = _ADMITTED.get()
    if decoders is None:
        return False
    try:
        arguments = _POPEN.bind(*call, **kwargs).arguments
    except TypeError:
        return False
    argv = arguments.get("args")
    # Exactly `str`: a PathLike's checked `str()` need not be the `__fspath__` that runs.
    if (not isinstance(argv, (list, tuple)) or not argv or not _embed_controls(arguments)
            or any(type(arg) is not str for arg in argv)):
        return False
    args = list(argv)
    if args[0] == decoders.ffmpeg:
        return _fits(args, frame_args(0.0))
    if args[0] == decoders.ffprobe:
        return _fits(args, probe_args())
    return False
