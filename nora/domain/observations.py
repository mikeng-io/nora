"""Record platform observations separately so state changes never invent speakers. Keep event
identity distinct from object and state keys because add, remove and add are three events on one
object. Use source order only where proven and label arrival order separately.
"""

from __future__ import annotations

from nora.domain.observation_detail import (
    head_detail as head_detail,
)
from nora.domain.observation_fold import (
    ObservationHead as ObservationHead,
)
from nora.domain.observation_fold import (
    StoredObservation as StoredObservation,
)
from nora.domain.observation_fold import (
    TargetReactions as TargetReactions,
)
from nora.domain.observation_fold import (
    _record_us as _record_us,
)
from nora.domain.observation_fold import (
    fold_observation as fold_observation,
)
from nora.domain.observation_fold import (
    fold_target_reactions as fold_target_reactions,
)
from nora.domain.observation_fold import (
    merged_reaction_counts as merged_reaction_counts,
)
from nora.domain.observation_fold import (
    rebuild_head as rebuild_head,
)
from nora.domain.observation_fold import (
    to_row_reactions as to_row_reactions,
)
from nora.domain.observation_fold import (
    union_head as union_head,
)
from nora.domain.observation_payload import (
    ObservationPayload as ObservationPayload,
)
from nora.domain.observation_payload import (
    Operation as Operation,
)
from nora.domain.observation_render import (
    SourceEvent as SourceEvent,
)
from nora.domain.observation_render import (
    TargetContext as TargetContext,
)
from nora.domain.observation_render import (
    artifact_field_summary as artifact_field_summary,
)
from nora.domain.observation_render import (
    coverage_label as coverage_label,
)
from nora.domain.observation_render import (
    handle_of as handle_of,
)
from nora.domain.observation_render import (
    head_summary as head_summary,
)
from nora.domain.observation_render import (
    object_handle as object_handle,
)
from nora.domain.observation_render import (
    observation_summary as observation_summary,
)
from nora.domain.observation_render import (
    parse_handle as parse_handle,
)
from nora.domain.observation_render import (
    revision_label as revision_label,
)
from nora.domain.observation_render import (
    target_context as target_context,
)
from nora.domain.observation_types import (
    ACTOR_STATUSES as ACTOR_STATUSES,
)
from nora.domain.observation_types import (
    KIND_OPERATIONS as KIND_OPERATIONS,
)
from nora.domain.observation_types import (
    OBJECT_KINDS as OBJECT_KINDS,
)
from nora.domain.observation_types import (
    OBSERVATION_CONTRACT as OBSERVATION_CONTRACT,
)
from nora.domain.observation_types import (
    OPERATIONS as OPERATIONS,
)
from nora.domain.observation_types import (
    PAYLOAD_TYPES as PAYLOAD_TYPES,
)
from nora.domain.observation_types import (
    UNSUPPORTED_KINDS as UNSUPPORTED_KINDS,
)
from nora.domain.observation_types import (
    ActorStatus as ActorStatus,
)
from nora.domain.observation_types import (
    ArtifactPayload as ArtifactPayload,
)
from nora.domain.observation_types import (
    Coverage as Coverage,
)
from nora.domain.observation_types import (
    MembershipEntry as MembershipEntry,
)
from nora.domain.observation_types import (
    MembershipPayload as MembershipPayload,
)
from nora.domain.observation_types import (
    MessageMetadataPayload as MessageMetadataPayload,
)
from nora.domain.observation_types import (
    ObjectKind as ObjectKind,
)
from nora.domain.observation_types import (
    Observation as Observation,
)
from nora.domain.observation_types import (
    PinPayload as PinPayload,
)
from nora.domain.observation_types import (
    PollPayload as PollPayload,
)
from nora.domain.observation_types import (
    ReactionPayload as ReactionPayload,
)
from nora.domain.observation_types import (
    RoomPayload as RoomPayload,
)
from nora.domain.observation_types import (
    SourceScope as SourceScope,
)
from nora.domain.observation_types import (
    TimeQuality as TimeQuality,
)
from nora.domain.observation_types import (
    payload_from_dict as payload_from_dict,
)
from nora.domain.observation_types import (
    target_from_key as target_from_key,
)
from nora.domain.observation_types import (
    target_key as target_key,
)
