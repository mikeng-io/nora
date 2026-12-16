"""Read release details from the packaged manifest because repository state can advance beyond
the running deployment. A missing manifest is unavailable, never nothing_found, which would be a
false claim about herself from a wiring gap; a dev checkout has none, so that is ordinary there.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("nora.infra.version")

# Resolve the manifest relative to the package because a configurable path could describe
# another artifact.
DEFAULT_MANIFEST_PATH = Path(__file__).resolve().parents[1] / "version.json"

OK = "ok"
NOTHING_FOUND = "nothing_found"
UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class VersionEntry:
    """Keep release identity even when annotations are absent. Empty fields mean the manifest
    supplied no details.
    """

    version: str
    released: str = ""
    commit: str = ""
    notes: str = ""
    changes: tuple[str, ...] = ()


@dataclass(frozen=True)
class VersionLookup:
    """Leave entries empty on unavailable because unreadable manifests cannot substantiate
    release claims.
    """

    status: str
    entry: VersionEntry | None = None
    known: tuple[str, ...] = ()
    reason: str = ""


def _entry_from(raw: object) -> VersionEntry | None:
    """Reject malformed records because this process cannot regenerate the manifest."""
    if not isinstance(raw, dict):
        return None
    version = raw.get("version")
    if not isinstance(version, str) or not version:
        return None
    changes = raw.get("changes")
    subjects = tuple(str(c) for c in changes) if isinstance(changes, list) else ()
    return VersionEntry(
        version=version,
        released=str(raw.get("released") or ""),
        commit=str(raw.get("commit") or ""),
        notes=str(raw.get("notes") or ""),
        changes=subjects,
    )


class VersionManifest:
    """Read the packaged manifest once because replacing it at runtime cannot change the code
    already loaded.
    """

    def __init__(self, path: Path | None = None) -> None:
        # Resolve the default at construction because a parameter default would capture the path
        # at import time.
        self._path = Path(path) if path is not None else DEFAULT_MANIFEST_PATH
        self._read = False
        self._version = ""
        self._entries: dict[str, VersionEntry] = {}
        self._reason = ""

    def _load(self) -> None:
        """Validate the parsed shape because a JSON array is valid JSON but no manifest."""
        if self._read:
            return
        self._read = True
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self._reason = "absent"
            log.info(
                "version manifest %s is absent — this build was not stamped "
                "(ordinary in a source checkout); version answers stay unavailable",
                self._path,
            )
            return
        except (OSError, ValueError) as exc:
            self._reason = "unreadable"
            log.warning("version manifest %s is unreadable: %s", self._path, exc)
            return
        if not isinstance(raw, dict):
            self._reason = "unreadable"
            log.warning("version manifest %s is not an object", self._path)
            return
        current = raw.get("version")
        if not isinstance(current, str) or not current:
            # Require the running version before quoting entries because an unbound changelog
            # could describe another artifact.
            self._reason = "no_current_version"
            log.warning("version manifest %s names no running version", self._path)
            return
        self._version = current
        listed = raw.get("versions")
        for item in listed if isinstance(listed, list) else ():
            entry = _entry_from(item)
            if entry is not None:
                self._entries[entry.version] = entry

    @property
    def path(self) -> Path:
        return self._path

    def known(self) -> tuple[str, ...]:
        """Preserve manifest order because string sorting puts V10 before V2."""
        self._load()
        return tuple(self._entries)

    def current(self) -> VersionLookup:
        """Report the running version even when its release has no annotations. Empty notes and
        changes indicate missing details.
        """
        self._load()
        if not self._version:
            return VersionLookup(status=UNAVAILABLE, reason=self._reason or "absent")
        entry = self._entries.get(self._version) or VersionEntry(version=self._version)
        return VersionLookup(status=OK, entry=entry, known=self.known())

    def lookup(self, which: str) -> VersionLookup:
        """Match normalized versions case-insensitively. Only a readable manifest can establish
        that a release is absent.
        """
        self._load()
        if not self._version:
            return VersionLookup(status=UNAVAILABLE, reason=self._reason or "absent")
        wanted = _normalise(which)
        for name, entry in self._entries.items():
            if _normalise(name) == wanted:
                return VersionLookup(status=OK, entry=entry, known=self.known())
        return VersionLookup(status=NOTHING_FOUND, known=self.known())


def _normalise(raw: str) -> str:
    """Normalize case and an optional v while preserving numeric and dotted tag forms."""
    text = str(raw).strip().lower()
    if text[:1].isdigit():
        return f"v{text}"
    return text
