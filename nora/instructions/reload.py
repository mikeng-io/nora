"""Share last-good instruction reloads. Fail startup without a valid scan. Later failures preserve
service and emit a corpus-specific counter and log. Startup mode freezes the first success while
mtime mode fingerprints each read."""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Generic, TypeVar

from ..obs.metrics import Metrics
from .frontmatter import texts_under

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class Loaded:
    """Record load time in epoch seconds and relative paths for historical readback. Capture raw
    files alongside parsed results. A concurrent edit changes the fingerprint and triggers
    another scan."""

    generation: int
    loaded_at: float
    # None means a concurrent read failed after successful parsing. Serve the scan without counting
    # a reload failure and retry for a complete recording.
    files: tuple[tuple[str, str], ...] | None


class DirectoryWatcher(Generic[T]):
    """Cache the caller's validated value without interpreting its type so unrelated corpora share
    reload logic. Require distinct counter and log names to attribute failures correctly."""

    def __init__(
        self,
        dir: Path,
        *,
        scan: Callable[[], T],
        metrics: Metrics,
        subject: str,
        failure_counter: str,
        error: type[Exception],
        log: logging.Logger,
        glob: str = "*.md",
        reload: str = "mtime",
    ) -> None:
        self._dir = Path(dir)
        self._scan = scan
        self._metrics = metrics
        self._subject = subject
        self._failure_counter = failure_counter
        self._error = error
        self._log = log
        self._glob = glob
        self._reload = reload
        self._value: T | None = None
        self._loaded = False
        self._fingerprint: tuple[tuple[str, int, int], ...] | None = None
        self._generation = 0
        self._loaded_record: Loaded | None = None
        self.failures = 0

    @property
    def generation(self) -> int:
        """Advance only on success so a failed reload preserves both the last good value and its
        derived caches."""
        return self._generation

    def fingerprint(self) -> tuple[tuple[str, int, int], ...]:
        """Sort by full path because nested files can share a basename. Include size to catch
        changes that preserve modification time."""
        return tuple(sorted((str(p), p.stat().st_mtime_ns, p.stat().st_size)
                            for p in self._dir.glob(self._glob)))

    def loaded(self) -> Loaded:
        """The load currently served: rescans first if the directory moved,
        exactly as `current` does."""
        self._maybe_rescan()
        if self._loaded_record is None:  # pragma: no cover - _maybe_rescan raises first
            raise self._error(f"no {self._subject} loaded from {self._dir}")
        return self._loaded_record

    def current(self) -> T:
        """The freshest good scan: rescan if the directory moved, else the cache."""
        self._maybe_rescan()
        if not self._loaded:            # pragma: no cover - _maybe_rescan raises first
            raise self._error(f"no {self._subject} loaded from {self._dir}")
        return self._value              # type: ignore[return-value]

    def _maybe_rescan(self) -> None:
        if self._loaded and self._reload == "startup":
            return
        try:
            fingerprint = self.fingerprint()
        except OSError as exc:                       # directory vanished mid-run
            self._on_failure(exc)
            return
        if fingerprint == self._fingerprint:
            return
        try:
            value = self._scan()
        except self._error as exc:
            # Only tolerate the caller's parse errors. Falling back on disk errors or bugs would
            # conceal a broken system as stale instructions.
            self._on_failure(exc)
            return
        files: tuple[tuple[str, str], ...] | None
        try:
            files = texts_under(self._dir, self._glob)
        except (OSError, UnicodeDecodeError):
            # A concurrent edit can interrupt recording after a good scan. Serve it without counting
            # a failure and leave the fingerprint unset to retry.
            files = None
        self._value = value
        self._loaded = True
        self._generation += 1
        self._fingerprint = fingerprint if files is not None else None
        self._loaded_record = Loaded(
            generation=self._generation, loaded_at=time.time(), files=files,
        )

    def _on_failure(self, exc: Exception) -> None:
        if not self._loaded:
            raise exc if isinstance(exc, self._error) else self._error(str(exc))
        self.failures += 1
        self._metrics.inc(self._failure_counter)
        # Advance the fingerprint so a broken file is not re-parsed on every read.
        with contextlib.suppress(OSError):
            self._fingerprint = self.fingerprint()
        self._log.error(
            "%s_reload_failed: %s (keeping the last good %s)",
            self._subject, exc, self._subject,
        )
