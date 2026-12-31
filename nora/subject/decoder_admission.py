"""The media decoders of an index build or a story, the only processes a trial's guard lets start.

Pinned absolute `ffmpeg`/`ffprobe` run in the embed path's own shape and controls. The
guard refuses `subprocess.Popen`, the `os` families `system`, `posix_spawn*`, `spawn*`,
`exec*`, `fork` and `forkpty`, and `multiprocessing`'s process starts, admitting only these
pinned calls; ctypes and native code are beyond any Python-level patch and out of scope.
"""

from __future__ import annotations

import functools
import inspect
import multiprocessing.process
import multiprocessing.util
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Never
from unittest.mock import patch

from nora.infra.vision.preprocess import (
    frame_args,
    image_args,
    pinned_decoders,
    probe_args,
)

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
        # A still picture comes on stdin; the rest reads a scratch file.
        return args[1:] == image_args()[1:] or _fits(args, frame_args(0.0))
    if args[0] == decoders.ffprobe:
        return _fits(args, probe_args())
    return False


#: The `os` entries that start or become a process without `subprocess.Popen`.
OS_PROCESS_ENTRIES = (
    "system", "posix_spawn", "posix_spawnp", "fork", "forkpty",
    *(f"spawn{kind}" for kind in ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")),
    *(f"exec{kind}" for kind in ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")),
)


def refuse_process_starts(
    patches: ExitStack, released: Callable[[], bool], refuse: Callable[[str], Never],
) -> None:
    """Wrap every process start outside `Popen` so it records a denial and raises.

    No admission window reaches these; a child inherits none of the guard's patches.
    """
    entries = [(os, name, f"os.{name}") for name in OS_PROCESS_ENTRIES if hasattr(os, name)]
    # Process.start covers every start method; spawnv_passfds is the _posixsubprocess
    # funnel spawn, forkserver and the resource tracker start interpreters through.
    entries += [
        (multiprocessing.process.BaseProcess, "start", "multiprocessing.Process.start"),
        (multiprocessing.util, "spawnv_passfds", "multiprocessing.util.spawnv_passfds"),
    ]
    for owner, name, label in entries:
        original = getattr(owner, name)

        @functools.wraps(original)
        def refused(*args: Any, _original: Any = original, _label: str = label,
                    **kwargs: Any) -> Any:
            if released():
                return _original(*args, **kwargs)
            refuse(_label)

        patches.enter_context(patch.object(owner, name, refused))
