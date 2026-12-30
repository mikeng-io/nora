"""Share one projection of Notebook entries and pending and executed acts across audiences. Mark
hidden entries with permitted=False because silently dropping them would suggest absence.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

#: The view's whole-read verdict. `unavailable` wins over `partial`, `partial`
#: over `ok`: a consumer holding `ok` may conclude a negative («nothing is
#: pending»), and only `ok` proves it.
ViewStatus = Literal["ok", "nothing_found", "partial", "unavailable"]


@dataclass(frozen=True, slots=True)
class SharedEntry:
    """Preserve durable source references and derive delivery from the recorded send outcome
    rather than prose.
    """

    kind: str
    id: str
    scope: str              # "unit" or "platform:conversation_id"
    status: str             # open / pending / done / cancelled / failed / sent
    subject: str = ""       # one-line handle (title, question, text, why)
    revision: str = ""
    destination: str = ""   # an act's room, "platform:conversation_id"
    action: str = ""        # the act's producer-typed action (tell / ask)
    subject_ref: str = ""   # the resolved "kind:id" the act rests on
    refs: tuple[str, ...] = ()
    at_ms: int = 0
    provenance: str = ""
    delivery: str = ""      # "" | "sent" | "none" | "unknown"
    permitted: bool = True  # False = withheld from THIS destination
    #: Empty detail can mean the kind has none. Withheld entries never carry structured content.
    detail: str = ""


@dataclass(frozen=True, slots=True)
class SharedView:
    """Report coverage per source so consumers can distinguish failed reads and unresolved
    candidates from missing records.
    """

    unit: str
    status: ViewStatus
    as_of_ms: int
    entries: tuple[SharedEntry, ...] = ()
    sources: tuple[tuple[str, str], ...] = ()
    unresolved: tuple[str, ...] = ()
