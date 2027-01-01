from importlib import import_module
from typing import Any

from nora.memory.app.act_scope import ActRefused as ActRefused
from nora.memory.app.act_scope import act_event as act_event
from nora.memory.app.act_scope import act_pass as act_pass
from nora.memory.app.act_scope import active_act_authority as active_act_authority
from nora.memory.app.act_scope import begin_pass_tool as begin_pass_tool
from nora.memory.app.act_scope import corpus_kept_from as corpus_kept_from
from nora.memory.app.act_scope import corpus_kept_from_outside as corpus_kept_from_outside
from nora.memory.app.act_scope import declare_act as declare_act
from nora.memory.app.act_scope import graph_handles as graph_handles
from nora.memory.app.act_scope import internal_corpus as internal_corpus
from nora.memory.app.act_scope import internal_rows as internal_rows
from nora.memory.app.act_scope import mark_pass_do_not_share as mark_pass_do_not_share
from nora.memory.app.act_scope import mark_social_act as mark_social_act
from nora.memory.app.act_scope import note_pass_end as note_pass_end
from nora.memory.app.act_scope import pass_deed_revision as pass_deed_revision
from nora.memory.app.act_scope import pass_shown as pass_shown
from nora.memory.app.act_scope import pass_social_act as pass_social_act
from nora.memory.app.act_scope import pass_woken_by as pass_woken_by
from nora.memory.app.act_scope import portal_corpus as portal_corpus
from nora.memory.app.act_scope import record_interrupted_pass_tools as record_interrupted_pass_tools
from nora.memory.app.act_scope import record_pass_expression as record_pass_expression
from nora.memory.app.act_scope import record_pass_failure as record_pass_failure
from nora.memory.app.act_scope import record_pass_handoff_note as record_pass_handoff_note
from nora.memory.app.act_scope import record_pass_lost_tools as record_pass_lost_tools
from nora.memory.app.act_scope import record_pass_silence as record_pass_silence
from nora.memory.app.act_scope import record_pass_started_by as record_pass_started_by
from nora.memory.app.act_scope import record_pass_tool as record_pass_tool
from nora.memory.app.act_scope import remember_answered as remember_answered
from nora.memory.app.act_scope import remember_deed_revision as remember_deed_revision
from nora.memory.app.act_scope import remember_in_portal as remember_in_portal
from nora.memory.app.act_scope import remember_internal as remember_internal
from nora.memory.app.act_scope import remember_kept_here as remember_kept_here
from nora.memory.app.act_scope import remember_own_note as remember_own_note
from nora.memory.app.act_scope import remember_tool_words as remember_tool_words
from nora.memory.app.act_scope import resolve_graph_handle as resolve_graph_handle
from nora.memory.app.act_scope import seed_pass_shown as seed_pass_shown
from nora.memory.app.act_scope import settle_pass as settle_pass
from nora.memory.app.act_scope import shown_record as shown_record
from nora.memory.app.acts import ActEnvelope as ActEnvelope
from nora.memory.app.acts import ActInvocation as ActInvocation
from nora.memory.app.acts import PassItem as PassItem
from nora.memory.app.condition_matcher import DeliveryAudiences as DeliveryAudiences
from nora.memory.app.delivery_arbitration import DeliveryArbitration as DeliveryArbitration
from nora.memory.app.delivery_arbitration import DeliveryRecheck as DeliveryRecheck
from nora.memory.app.effects import EffectRecorder as EffectRecorder
from nora.memory.app.pass_sources import before_the_model as before_the_model
from nora.memory.app.pass_sources import gathering as gathering
from nora.memory.app.pass_sources import looked_into as looked_into
from nora.memory.app.pass_sources import looked_up as looked_up
from nora.memory.app.pass_sources import looking as looking
from nora.memory.app.pass_sources import note_beside as note_beside
from nora.memory.app.pass_sources import note_looked_up as note_looked_up
from nora.memory.app.pass_sources import note_rooms as note_rooms
from nora.memory.app.pass_sources import note_sources as note_sources
from nora.memory.app.pass_sources import one_read as one_read
from nora.memory.app.plan_places import PlansToPlace as PlansToPlace
from nora.memory.app.reviser import Asked as AskedToRevise  # noqa: F401
from nora.memory.app.reviser import ClaimsToRevise as ClaimsToRevise
from nora.memory.app.reviser import ClaimToRevise as ClaimToRevise
from nora.memory.app.reviser import RevisionReport as RevisionReport
from nora.memory.app.reviser import batches as batches
from nora.memory.app.reviser import revise_batch as revise_batch
from nora.memory.domain.acts import NEVER_LEFT as NEVER_LEFT
from nora.memory.domain.acts import Act as Act
from nora.memory.domain.acts import ActAuthority as ActAuthority
from nora.memory.domain.acts import Outcome as Outcome
from nora.memory.domain.admission import Refusal as Refusal
from nora.memory.domain.admission import fields as fields
from nora.memory.domain.admission_ports import AdmissionResult as AdmissionResult
from nora.memory.domain.admission_ports import (
    AdmissionUnavailableError as AdmissionUnavailableError,
)
from nora.memory.domain.admission_ports import GradeCheck as GradeCheck
from nora.memory.domain.admission_ports import RoomSlots as RoomSlots
from nora.memory.domain.admission_ports import Unavailable as Unavailable
from nora.memory.domain.admission_proposals import CloseIntention as CloseIntention
from nora.memory.domain.admission_proposals import CreateClaim as CreateClaim
from nora.memory.domain.admission_proposals import Occasion as Occasion
from nora.memory.domain.admission_proposals import PassContext as PassContext
from nora.memory.domain.admission_proposals import Proposal as Proposal
from nora.memory.domain.admission_proposals import Retire as Retire
from nora.memory.domain.admission_proposals import Revise as Revise
from nora.memory.domain.admission_proposals import Scope as Scope
from nora.memory.domain.authored_output import without_reasoning as without_reasoning
from nora.memory.domain.clock_projection import (
    recording_clock_projection as recording_clock_projection,
)
from nora.memory.domain.delivery_arbitration import ACTED_INSTEAD as ACTED_INSTEAD
from nora.memory.domain.delivery_arbitration import STOPPED as STOPPED
from nora.memory.domain.events import places_from_json as places_from_json
from nora.memory.domain.exchanges import MAX_EXCHANGE_MESSAGES as MAX_EXCHANGE_MESSAGES
from nora.memory.domain.exchanges import MAX_EXCHANGE_TEXT_BYTES as MAX_EXCHANGE_TEXT_BYTES
from nora.memory.domain.exchanges import clip_exchange_text as clip_exchange_text
from nora.memory.domain.exchanges import exchanges as exchanges
from nora.memory.domain.graph import EDGES as EDGES
from nora.memory.domain.graph import EdgeType as EdgeType
from nora.memory.domain.graph import PointerKind as PointerKind
from nora.memory.domain.graph import basis_legal as basis_legal
from nora.memory.domain.intention_operations import IntentionProposal as IntentionProposal
from nora.memory.domain.intention_operations import limit_to_delivery as limit_to_delivery
from nora.memory.domain.intention_operations import (
    parse_intention_operation as parse_intention_operation,
)
from nora.memory.domain.lessons import HeldLesson as HeldLesson
from nora.memory.domain.lessons import Lessons as Lessons
from nora.memory.domain.lessons import lesson_revision as lesson_revision
from nora.memory.domain.lessons import retirement_id as retirement_id
from nora.memory.domain.member_scope import MemberScope as MemberScope
from nora.memory.domain.member_scope import room_refs as room_refs
from nora.memory.domain.operations import ClaimActing as ClaimActing
from nora.memory.domain.operations import (
    MemoryCommitUncertainError as MemoryCommitUncertainError,
)
from nora.memory.domain.operations import MemoryOperationIn as MemoryOperationIn
from nora.memory.domain.operations import MemoryOperationRecord as MemoryOperationRecord
from nora.memory.domain.operations import MemoryOperations as MemoryOperations
from nora.memory.domain.operations import MemoryOperationWrite as MemoryOperationWrite
from nora.memory.domain.operations import ThreadStopping as ThreadStopping
from nora.memory.domain.operator_changes import operator_pass as operator_pass
from nora.memory.domain.page_limits import may_leave as may_leave
from nora.memory.domain.page_limits import on_a_page as on_a_page
from nora.memory.domain.page_limits import told_as_account as told_as_account
from nora.memory.domain.pass_declarations import PassName as PassName
from nora.memory.domain.pass_inputs import (
    AnchorItem as AnchorItem,
)
from nora.memory.domain.pass_inputs import AssembledPass as AssembledPass
from nora.memory.domain.pass_inputs import (
    CalledInput as CalledInput,
)
from nora.memory.domain.pass_inputs import PassInput as PassInput
from nora.memory.domain.pass_inputs import (
    PassScope as PassScope,
)
from nora.memory.domain.pass_inputs import (
    ProactiveInput as ProactiveInput,
)
from nora.memory.domain.pass_inputs import (
    ReviewCursor as ReviewCursor,
)
from nora.memory.domain.pass_inputs import (
    ReviewInput as ReviewInput,
)
from nora.memory.domain.pass_inputs import (
    ReviewTarget as ReviewTarget,
)
from nora.memory.domain.pass_inputs import (
    WakeInput as WakeInput,
)
from nora.memory.domain.presentations import GraphProfileReader as GraphProfileReader
from nora.memory.domain.proactive import RECHECK_UNAVAILABLE as RECHECK_UNAVAILABLE
from nora.memory.domain.proactive import WITNESS_GONE as WITNESS_GONE
from nora.memory.domain.proactive import DueIntention as DueIntention
from nora.memory.domain.proactive import ProactiveClaim as ProactiveClaim
from nora.memory.domain.proactive import Unfinished as Unfinished
from nora.memory.domain.query_engine import EXACT_VECTOR_SCOPE_ROWS as EXACT_VECTOR_SCOPE_ROWS
from nora.memory.domain.query_engine import LEXICAL_SCOPE_ROWS as LEXICAL_SCOPE_ROWS
from nora.memory.domain.query_engine import NEWER_ITEMS as NEWER_ITEMS
from nora.memory.domain.query_engine import REVISIONS_FOLLOWED as REVISIONS_FOLLOWED
from nora.memory.domain.query_engine import REVISIONS_UNREAD as REVISIONS_UNREAD
from nora.memory.domain.query_engine import DeedAccount as DeedAccount
from nora.memory.domain.query_engine import (
    EntityGraphKey as EntityGraphKey,
)
from nora.memory.domain.query_engine import (
    GraphReadBudget as GraphReadBudget,
)
from nora.memory.domain.query_engine import (
    GraphReadResult as GraphReadResult,
)
from nora.memory.domain.query_engine import (
    GraphReadTime as GraphReadTime,
)
from nora.memory.domain.query_engine import (
    GraphRow as GraphRow,
)
from nora.memory.domain.query_engine import (
    GraphStop as GraphStop,
)
from nora.memory.domain.query_engine import (
    MessageGraphKey as MessageGraphKey,
)
from nora.memory.domain.query_engine import ReadAuthority as ReadAuthority
from nora.memory.domain.query_engine import ReadBound as ReadBound
from nora.memory.domain.query_engine import (
    ReadOperation as ReadOperation,
)
from nora.memory.domain.query_engine import (
    ReadProjection as ReadProjection,
)
from nora.memory.domain.query_engine import ending_note as ending_note
from nora.memory.domain.registration import AGGREGATE_FAMILIES as AGGREGATE_FAMILIES
from nora.memory.domain.registration import ITEM_SOURCES as ITEM_SOURCES
from nora.memory.domain.registration import (
    PROTECTED_ITEM_SOURCES as PROTECTED_ITEM_SOURCES,
)
from nora.memory.domain.retrieval import ReadingRoom as ReadingRoom
from nora.memory.domain.retrieval import RetrievalUnavailableError as RetrievalUnavailableError
from nora.memory.domain.review_admission import grade_target as grade_target
from nora.memory.domain.row_header import DO_NOT_SHARE as DO_NOT_SHARE
from nora.memory.domain.situation_ends import SituationEnd as SituationEnd
from nora.memory.domain.skill_admission import LEARNED_PARTS as LEARNED_PARTS
from nora.memory.domain.skill_admission import SkillRules as SkillRules
from nora.memory.domain.threads import thread_address as thread_address
from nora.memory.domain.time_trigger import decode_time_trigger as decode_time_trigger
from nora.memory.domain.wake import ReplayCoverage as ReplayCoverage
from nora.memory.domain.wake import ReplayItem as ReplayItem
from nora.memory.domain.wake import SourceWakeRule as SourceWakeRule
from nora.memory.domain.wake import WakeClaim as WakeClaim
from nora.memory.domain.wake import WakeClosed as WakeClosed
from nora.memory.domain.wake import WakeFailed as WakeFailed
from nora.memory.domain.wake import WakeFailure as WakeFailure
from nora.memory.domain.wake import WakeGroup as WakeGroup
from nora.memory.domain.wake import WakeOutcome as WakeOutcome
from nora.memory.domain.wake import WakePass as WakePass
from nora.memory.domain.wake import WakePolicy as WakePolicy
from nora.memory.domain.wake import WindowStep as WindowStep
from nora.memory.domain.wake import next_wake as next_wake
from nora.memory.domain.wake import wake_lane as wake_lane

_API_EXPORTS = frozenset({"claims_route"})


def __getattr__(name: str) -> Any:
    if name == "wire":
        return import_module(".wire", __name__)
    if name in _API_EXPORTS:
        return getattr(import_module(".adapters.api", __name__), name)
    if name == "threads_route":
        return getattr(import_module(".adapters.threads_api", __name__), name)
    if name == "holdings_route":
        return getattr(import_module(".adapters.holdings_api", __name__), name)
    if name == "situations_route":
        return getattr(import_module(".adapters.situations_api", __name__), name)
    if name == "offers_route":
        return getattr(import_module(".adapters.offers_api", __name__), name)
    if name in ("OfferReads", "OfferHolders"):
        return getattr(import_module(".app.offers", __name__), name)
    if name in ("SqlOfferHolders", "hold_open"):
        return getattr(import_module(".adapters.offer_holder", __name__), name)
    if name in ("LearnedSkillReads", "ShownSkill"):
        return getattr(import_module(".app.skills_shown", __name__), name)
    if name == "OutsideGraph":
        return getattr(import_module(".app.member_reads", __name__), name)
    if name == "HoldingChangeAudience":
        return getattr(import_module(".app.holding_notices", __name__), name)
    if name == "ReleaseGuard":
        return getattr(import_module(".app.api_reads", __name__), name)
    if name in ("MemberPosts", "posts_view"):
        return getattr(import_module(".app.member_posts", __name__), name)
    if name == "talked_privately":
        return getattr(import_module(".adapters.query_engine", __name__), name)
    if name == "intake_operations_route":
        return getattr(import_module(".adapters.intake_api", __name__), name)
    if name in ("lessons_route", "correction_operations_route"):
        return getattr(import_module(".adapters.lessons_api", __name__), name)
    if name == "LessonCorrections":
        return getattr(import_module(".app.corrections", __name__), name)
    if name == "SubjectClaimsRead":
        return getattr(import_module(".app.subject_claims", __name__), name)
    raise AttributeError(name)
