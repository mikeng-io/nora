"""Fold presence evidence in recorded order and resume from the last fix consumed. Advance
time only on recorded evidence because silence can mean collection failure.
"""

from __future__ import annotations

from nora.domain.rollup_core import (
    LOCAL_TZ as LOCAL_TZ,
)
from nora.domain.rollup_core import (
    NEVER as NEVER,
)
from nora.domain.rollup_core import (
    Citation as Citation,
)
from nora.domain.rollup_core import (
    EventPosition as EventPosition,
)
from nora.domain.rollup_core import (
    FixEvent as FixEvent,
)
from nora.domain.rollup_core import (
    FoldState as FoldState,
)
from nora.domain.rollup_core import (
    LineageEntry as LineageEntry,
)
from nora.domain.rollup_core import (
    NoRollupBuildError as NoRollupBuildError,
)
from nora.domain.rollup_core import (
    Resolution as Resolution,
)
from nora.domain.rollup_core import (
    StoredCorridor as StoredCorridor,
)
from nora.domain.rollup_core import (
    days_touched as days_touched,
)
from nora.domain.rollup_core import (
    episode_key as episode_key,
)
from nora.domain.rollup_core import (
    iso as iso,
)
from nora.domain.rollup_core import (
    iso_week as iso_week,
)
from nora.domain.rollup_core import (
    iso_week_bounds as iso_week_bounds,
)
from nora.domain.rollup_core import (
    lineage_json as lineage_json,
)
from nora.domain.rollup_core import (
    local_date as local_date,
)
from nora.domain.rollup_core import (
    local_day_bounds as local_day_bounds,
)
from nora.domain.rollup_core import (
    message_lineage as message_lineage,
)
from nora.domain.rollup_core import (
    overlap_ms as overlap_ms,
)
from nora.domain.rollup_core import (
    presence_lineage as presence_lineage,
)
from nora.domain.rollup_core import (
    resolve_by_overlap as resolve_by_overlap,
)
from nora.domain.rollup_core import (
    room_key as room_key,
)
from nora.domain.rollup_core import (
    start_position as start_position,
)
from nora.domain.rollup_core import (
    stay_from_json as stay_from_json,
)
from nora.domain.rollup_core import (
    stay_to_json as stay_to_json,
)
from nora.domain.rollup_core import (
    tags_sha256 as tags_sha256,
)
from nora.domain.rollup_core import (
    utc_ms as utc_ms,
)
from nora.domain.rollup_response import (
    FOLLOW_NAMES as FOLLOW_NAMES,
)
from nora.domain.rollup_response import (
    FOLLOW_WINDOW_SECONDS as FOLLOW_WINDOW_SECONDS,
)
from nora.domain.rollup_response import (
    Deviation as Deviation,
)
from nora.domain.rollup_response import (
    FollowCandidate as FollowCandidate,
)
from nora.domain.rollup_response import (
    HealthRow as HealthRow,
)
from nora.domain.rollup_response import (
    Response as Response,
)
from nora.domain.rollup_response import (
    ResponseEvidence as ResponseEvidence,
)
from nora.domain.rollup_response import (
    SendFact as SendFact,
)
from nora.domain.rollup_response import (
    adapter_up as adapter_up,
)
from nora.domain.rollup_response import (
    polls_healthy as polls_healthy,
)
from nora.domain.rollup_response import (
    responses as responses,
)
from nora.domain.rollup_response import (
    silent_runs as silent_runs,
)
from nora.domain.rollup_response import (
    unquoted_follows as unquoted_follows,
)
from nora.domain.rollup_unit import (
    Colocation as Colocation,
)
from nora.domain.rollup_unit import (
    Daybook as Daybook,
)
from nora.domain.rollup_unit import (
    Home as Home,
)
from nora.domain.rollup_unit import (
    MessageFact as MessageFact,
)
from nora.domain.rollup_unit import (
    Outing as Outing,
)
from nora.domain.rollup_unit import (
    ReactionFact as ReactionFact,
)
from nora.domain.rollup_unit import (
    SocialFact as SocialFact,
)
from nora.domain.rollup_unit import (
    SocialInput as SocialInput,
)
from nora.domain.rollup_unit import (
    StaySpan as StaySpan,
)
from nora.domain.rollup_unit import (
    Tie as Tie,
)
from nora.domain.rollup_unit import (
    colocations as colocations,
)
from nora.domain.rollup_unit import (
    daybooks as daybooks,
)
from nora.domain.rollup_unit import (
    outings as outings,
)
from nora.domain.rollup_unit import (
    ties as ties,
)

__all__ = [
    "FOLLOW_NAMES",
    "FOLLOW_WINDOW_SECONDS",
    "LOCAL_TZ",
    "NEVER",
    "Citation",
    "Colocation",
    "Daybook",
    "Deviation",
    "EventPosition",
    "FixEvent",
    "FoldState",
    "FollowCandidate",
    "HealthRow",
    "Home",
    "LineageEntry",
    "MessageFact",
    "NoRollupBuildError",
    "Outing",
    "ReactionFact",
    "Resolution",
    "Response",
    "ResponseEvidence",
    "SendFact",
    "SocialFact",
    "SocialInput",
    "StaySpan",
    "StoredCorridor",
    "Tie",
    "adapter_up",
    "colocations",
    "daybooks",
    "days_touched",
    "episode_key",
    "iso",
    "iso_week",
    "iso_week_bounds",
    "lineage_json",
    "local_date",
    "local_day_bounds",
    "message_lineage",
    "outings",
    "overlap_ms",
    "polls_healthy",
    "presence_lineage",
    "resolve_by_overlap",
    "responses",
    "room_key",
    "silent_runs",
    "start_position",
    "stay_from_json",
    "stay_to_json",
    "tags_sha256",
    "ties",
    "unquoted_follows",
    "utc_ms",
]
