"""Identity of a due occurrence and its proactive claim."""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

RECHECK_UNAVAILABLE = "recheck_unavailable"
#: The item that made the intention due was withdrawn or forgotten.
WITNESS_GONE = "witness_gone"

#: Why a pass left its reminder unsettled: its turn failed, it was held back before it could
#: speak, as while a stranger is in the room, or its process stopped. Only a failure counts.
Unfinished = Literal["failed", "held", "stopped"]


@dataclass(frozen=True, slots=True)
class ConditionWitness:
    graph_id: str


@dataclass(frozen=True, slots=True)
class DueIntention:
    unit: str
    intention: str
    occurrence: str
    eligible_at: datetime
    origin_room: str | None
    owed_to: str
    source: str = "clock"

    @property
    def witness(self) -> ConditionWitness | None:
        return ConditionWitness(self.occurrence) if self.source == "condition_matcher" else None


@dataclass(frozen=True, slots=True)
class ProactiveClaim:
    due: DueIntention
    claimed: datetime

    @property
    def pass_id(self) -> str:
        key = (self.due.unit, "intention_due", self.due.intention, self.due.occurrence,
               "proactive", self.claimed.astimezone(UTC).isoformat())
        return f"proactive:{hashlib.sha256(json.dumps(key).encode()).hexdigest()}"
