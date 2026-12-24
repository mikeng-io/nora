"""Identity of a due occurrence and its proactive claim."""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime

RECHECK_UNAVAILABLE = "recheck_unavailable"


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


@dataclass(frozen=True, slots=True)
class OpenClaim:
    """An occurrence some pass took and has not finished; `released` once that pass gave it back."""

    intention: str
    occurrence: str
    claimed: datetime
    released: datetime | None
