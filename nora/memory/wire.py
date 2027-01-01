from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from nora.access import IdentityAccess
from nora.agent.egress import LeakGuard
from nora.agent.lineage import LineagePolicy
from nora.domain.live import LiveSet
from nora.domain.managed_ports import BindingStore
from nora.domain.memory_index import QueryEmbedder
from nora.domain.ports import PageFetcher
from nora.domain.time_text import ZONE
from nora.infra.embedder import QUERY_TIMEOUT_SECONDS, LlamaEmbedder, fingerprint, model_file
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.rollups import SqlRollupStore
from nora.memory.adapters.acquaintance_links import SqlAcquaintanceLinks
from nora.memory.adapters.act_store import HoldRoom, SqlActStore
from nora.memory.adapters.admission_rows import SqlAdmissionRows
from nora.memory.adapters.admission_store import SqlAdmissionStore
from nora.memory.adapters.claim_support import SqlClaimSupport
from nora.memory.adapters.condition_matcher import SqlConditionMatcher
from nora.memory.adapters.delivery_arbitration import SqlDeliveryHistory
from nora.memory.adapters.ended_parents import held_intentions as held_intentions
from nora.memory.adapters.event_places import RoomPlaceNames
from nora.memory.adapters.graph_clock import SqlDueSchedules
from nora.memory.adapters.graph_search import (
    projected_graph_search_rows as projected_graph_search_rows,
)
from nora.memory.adapters.graph_search import rebuild_graph_search as rebuild_graph_search
from nora.memory.adapters.graph_state import entity_anchor_aliases as entity_anchor_aliases
from nora.memory.adapters.graph_state import unit_edges as unit_edges
from nora.memory.adapters.graph_store import SqlCognitiveGraph
from nora.memory.adapters.learned_skills import SqlLearnedSkills
from nora.memory.adapters.lesson_corrections import SqlLessonRetiring
from nora.memory.adapters.lessons import SqlLessons as SqlLessons
from nora.memory.adapters.matters import SqlMattersToJoin as SqlMattersToJoin
from nora.memory.adapters.matters import hang as hang
from nora.memory.adapters.matters import unhang as unhang
from nora.memory.adapters.memory_intake import (
    SqlMemoryIntake,
    SqlOperationRecords,
)
from nora.memory.adapters.memory_intake import (
    raise_dispute_dependency as raise_dispute_dependency,
)
from nora.memory.adapters.message_graph_ids import SqlMessageGraphIds
from nora.memory.adapters.note_cleaning import SqlHeadedNotes as SqlHeadedNotes
from nora.memory.adapters.open_events import EventsToday as EventsToday
from nora.memory.adapters.open_events import open_events as open_events
from nora.memory.adapters.pass_anchors import SqlPassAnchors
from nora.memory.adapters.pass_assembly import PassAssembler
from nora.memory.adapters.plan_places import SqlPlansToPlace as SqlPlansToPlace
from nora.memory.adapters.proactive_claims import SqlProactiveClaims
from nora.memory.adapters.proactive_claims import free_at as reminder_free_at  # noqa: F401
from nora.memory.adapters.profile_snapshot import PROFILE_METADATA as PROFILE_METADATA
from nora.memory.adapters.profile_snapshot import PROFILE_PARTS as PROFILE_PARTS
from nora.memory.adapters.profile_snapshot import profile_snapshot as profile_snapshot
from nora.memory.adapters.put_back import SqlPutBack
from nora.memory.adapters.query_engine import SqlGraphQueryEngine
from nora.memory.adapters.query_engine_days import SqlPastDays as SqlPastDays
from nora.memory.adapters.query_engine_held import read_apply_time as read_apply_time
from nora.memory.adapters.query_engine_member_scope import MemberAccess
from nora.memory.adapters.query_engine_rows import _held_media as held_media  # noqa: F401
from nora.memory.adapters.query_engine_rows import read_media_inputs as read_media_inputs
from nora.memory.adapters.recorded_social_items import SqlRecordedSocialItems
from nora.memory.adapters.register_stored import (
    MissingRegistrationGuildError as MissingRegistrationGuildError,
)
from nora.memory.adapters.register_stored import (
    load_registration_policy as load_registration_policy,
)
from nora.memory.adapters.register_stored import register_rows as register_rows
from nora.memory.adapters.register_stored import register_with_policy as register_with_policy
from nora.memory.adapters.replay_receipts import SqlReplayReceipts
from nora.memory.adapters.retrieval_scope import RetrievalAccess
from nora.memory.adapters.retrieval_store import SqlRetrieval
from nora.memory.adapters.review_anchors import SqlReviewTargets as SqlReviewTargets
from nora.memory.adapters.reviser import SqlClaimsToRevise as SqlClaimsToRevise
from nora.memory.adapters.room_picture_names import SqlRoomPictureNames as SqlRoomPictureNames
from nora.memory.adapters.sighting_limits import names_person as names_person
from nora.memory.adapters.sightings import SightingErasure as SightingErasure
from nora.memory.adapters.sightings import SqlSightings
from nora.memory.adapters.situation_ends import SqlOpenSituations as SqlOpenSituations
from nora.memory.adapters.subject_claims import SqlSubjectClaims
from nora.memory.adapters.thread_stops import SqlThreadStops
from nora.memory.adapters.told_sightings import SqlToldSightings
from nora.memory.adapters.tools import build as _build
from nora.memory.adapters.tools.search import GraphReadTools
from nora.memory.adapters.tools.wake import REVIEW_TOOLS as REVIEW_TOOLS
from nora.memory.adapters.tools.wake import WAKE_TOOLS as WAKE_TOOLS
from nora.memory.adapters.tools.wake import WAKE_VERB_NAMES as WAKE_VERB_NAMES
from nora.memory.adapters.tools.wake import WakeToolSurface as WakeToolSurface
from nora.memory.adapters.verify import SqlIntentionVerification
from nora.memory.adapters.wake_claims import SqlWakeClaims
from nora.memory.adapters.wake_claims import spent_triggers as spent_triggers
from nora.memory.adapters.wake_claims import wake_history as wake_history
from nora.memory.adapters.wake_questions import SqlWakeQuestions
from nora.memory.adapters.watch_page import WATCH_ADAPTERS
from nora.memory.adapters.watch_results import SqlWatchResults
from nora.memory.adapters.watch_results import (
    raise_watch_changed as raise_watch_changed,
)
from nora.memory.adapters.write_engine import SqlGraphWriteEngine
from nora.memory.app.acts import ActEnvelope
from nora.memory.app.admission import AdmissionService
from nora.memory.app.admission_identity import AdmissionIdentity
from nora.memory.app.asked_about import AskedAboutRows
from nora.memory.app.condition_matcher import DeliveryAudiences
from nora.memory.app.corrections import LessonCorrections
from nora.memory.app.delivery_arbitration import DeliveryArbitration
from nora.memory.app.events import IntentionEvents, PlaceNames
from nora.memory.app.graph_clock import GraphClock
from nora.memory.app.holdings import HoldingReads
from nora.memory.app.lesson_review import LessonReview
from nora.memory.app.matters import find_joins as find_joins
from nora.memory.app.matters import render_joins as render_joins
from nora.memory.app.plan_days import find_days as find_days
from nora.memory.app.plan_days import render_days as render_days
from nora.memory.app.read_turns import ReadTurns as ReadTurns
from nora.memory.app.retrieval import RetrievalService
from nora.memory.app.reviser import render_revision as render_revision
from nora.memory.app.reviser import revise_claims as revise_claims
from nora.memory.app.sightings import AdmittedSightings
from nora.memory.app.situation_ends import find_ends as find_ends
from nora.memory.app.situation_ends import render_ends as render_ends
from nora.memory.app.threads import ThreadReads
from nora.memory.app.verify import IntentionVerifier
from nora.memory.app.watches import WatchPoller
from nora.memory.domain.admission_ports import LessonChecker, RoomSlots
from nora.memory.domain.graph_operations import REVIEW_PARTS as REVIEW_PARTS
from nora.memory.domain.graph_operations import WAKE_OPERATIONS as WAKE_OPERATIONS
from nora.memory.domain.retrieval import QuerySearch
from nora.memory.domain.sightings import SightingConsent
from nora.memory.domain.skill_admission import SkillRules as SkillRules
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.policy import Policy

"""Compose this area's tool adapters from shared dependencies."""


def subject_claims(
    engine: AsyncEngine, access: IdentityAccess, lineage: LineagePolicy,
) -> SqlSubjectClaims:
    return SqlSubjectClaims(engine, access, lineage)


def tell_acquaintances(engine: AsyncEngine, access: IdentityAccess) -> None:
    """`access` now knows which acquaintance is whom, for every reader that asks it."""
    access.acquaintance_links = SqlAcquaintanceLinks(engine, access)


def learned_skills(
    engine: AsyncEngine, access: IdentityAccess, lineage: LineagePolicy,
) -> SqlLearnedSkills:
    return SqlLearnedSkills(graph_query_engine(engine, access, lineage))


def graph_query_engine(
    engine: AsyncEngine, access: IdentityAccess, lineage: LineagePolicy,
    *, viewer_access: MemberAccess | None = None, turns: ReadTurns | None = None,
    search: QuerySearch | None = None,
) -> SqlGraphQueryEngine:
    return SqlGraphQueryEngine(engine, access, lineage, viewer_access=viewer_access, turns=turns,
                               search=search)


def query_search(
    *, embed: bool, embedder_url: str, embedder_model: str, search_titles: bool = False,
) -> QuerySearch:
    """How rows are found by words, as the index of this installation is configured."""
    if not embed:
        return QuerySearch(titles=search_titles)
    return QuerySearch(LlamaEmbedder(
        embedder_url, timeout_seconds=QUERY_TIMEOUT_SECONDS,
        query_model_file=model_file(embedder_model),
    ), fingerprint(embedder_model), search_titles)


def asked_about(
    graph: SqlGraphQueryEngine, *, bindings: BindingStore, viewer_access: MemberAccess,
    primary_unit: Callable[[], str | None], screen: Callable[[str], str | None],
) -> AskedAboutRows:
    """The threads and rows a portal message may be asked about, over an engine that holds the
    same `viewer_access`."""
    shared: dict[str, Any] = {"graph": graph, "bindings": bindings,
                              "viewer_access": viewer_access, "screen": screen}
    return AskedAboutRows(threads=ThreadReads(**shared), holdings=HoldingReads(**shared),
                          primary_unit=primary_unit, graph=graph)


def tool_specs(deps):
    return _build(deps)


def delivery_arbitration(
    engine: AsyncEngine, policy: Policy, access: IdentityAccess,
) -> DeliveryArbitration:
    return DeliveryArbitration(SqlDeliveryHistory(engine), policy, access)


def act_envelope(
    engine: AsyncEngine, registration: SqlItemRegistration | None = None,
) -> ActEnvelope:
    item_registration = registration or engine.get_execution_options()["item_registration"]
    return ActEnvelope(SqlActStore(engine, item_registration))


def bridge_act_envelope(engine: AsyncEngine) -> ActEnvelope:
    policy, persons = Policy(()), Persons({}, {})
    return act_envelope(engine, SqlItemRegistration(
        RegistrationScope(policy, persons), RuntimeRevisions({}, policy, persons),
    ))


def admission(
    engine: AsyncEngine, persons: Persons | None, policy: Policy, leak_guard: LeakGuard, *,
    content_checks: bool, room_slots: RoomSlots,
    nora_accounts: Iterable[tuple[str, str]] = (),
    access: IdentityAccess | None = None,
    lesson_checker: LessonChecker | None = None,
    skill_rules: Callable[[], SkillRules] | None = None,
    timezone: str = ZONE,
    metrics: Metrics | None = None,
    consent: SightingConsent | None = None,
    event_places: PlaceNames | None = None,
) -> AdmissionService:
    identity = AdmissionIdentity(
        persons, policy, access=access, nora_accounts=nora_accounts, content_checks=content_checks,
    )
    store = SqlAdmissionStore(
        SqlAdmissionRows(engine, identity), SqlCognitiveGraph(engine), engine,
        lesson_checker=lesson_checker, support=claim_support(engine, timezone=timezone),
        consent=consent,
    )
    from nora.infra.sql.tension import SqlTensionStore

    review = LessonReview(lesson_checker, SqlTensionStore(engine)) if lesson_checker else None
    return AdmissionService(
        store, identity, leak_guard, content_checks=content_checks, room_slots=room_slots,
        watch_kinds=WATCH_ADAPTERS.keys(), lesson_review=review, skill_rules=skill_rules,
        metrics=metrics, events=IntentionEvents(
            identity, RoomPlaceNames(identity, event_places) if event_places else None,
            timezone=timezone),
    )


def sightings(engine: AsyncEngine, admission: AdmissionService) -> AdmittedSightings:
    """Recognition's sightings through `admission`, which must hold recognition's consent."""
    registration = engine.get_execution_options()["item_registration"]
    return AdmittedSightings(admission, SqlSightings(engine), registration.revisions)


def told_sightings(
    engine: AsyncEngine, registration: SqlItemRegistration, policy: Policy,
    access: IdentityAccess, *, timezone: str = ZONE,
) -> SqlToldSightings:
    """What media asks when a person says that a picture shows them."""
    rows = SqlAdmissionRows(engine, AdmissionIdentity(None, policy, access=access))
    writes = SqlGraphWriteEngine(
        engine, SqlCognitiveGraph(engine), support=claim_support(engine, timezone=timezone))
    return SqlToldSightings(engine, rows, writes, registration.revisions)


def condition_matcher(
    engine: AsyncEngine, queries: SqlGraphQueryEngine | None = None,
    rooms: DeliveryAudiences | None = None,
) -> SqlConditionMatcher:
    """Without both an item match never fires: no audience read can say what a room may see."""
    return SqlConditionMatcher(engine, SqlCognitiveGraph(engine), queries=queries, rooms=rooms)


def intention_verifier(
    engine: AsyncEngine, clock: Callable[[], datetime], *, max_poll_gap_seconds: float,
    room_slots: RoomSlots,
) -> IntentionVerifier:
    return IntentionVerifier(
        SqlIntentionVerification(engine, SqlCognitiveGraph(engine)), SqlRollupStore(engine), clock,
        max_poll_gap_ms=int(max_poll_gap_seconds * 1000), room_slots=room_slots,
    )


def recorded_social_items(
    engine: AsyncEngine, clock: Callable[[], datetime], access: IdentityAccess,
) -> SqlRecordedSocialItems:
    return SqlRecordedSocialItems(
        engine, clock, opted_out=LiveSet(access.persons_view().social_off_ids),
        social_off=access.live_social_off)


def put_back(engine: AsyncEngine) -> SqlPutBack:
    return SqlPutBack(engine)


def graph_clock(engine: AsyncEngine, clock: Callable[[], datetime]) -> GraphClock:
    return GraphClock(SqlDueSchedules(engine), clock)


def watch_poller(
    engine: AsyncEngine, clock: Callable[[], datetime], provider: PageFetcher,
) -> WatchPoller:
    registration = engine.get_execution_options()["item_registration"]
    return WatchPoller(
        SqlWatchResults(engine, registration, WATCH_ADAPTERS.keys()),
        {kind: adapter(provider) for kind, adapter in WATCH_ADAPTERS.items()}, clock,
    )



def memory_intake(
    engine: AsyncEngine, registration: SqlItemRegistration | None = None,
    *, timezone: str = ZONE,
) -> SqlMemoryIntake:
    item_registration = registration or engine.get_execution_options()["item_registration"]
    return SqlMemoryIntake(
        engine, item_registration, SqlCognitiveGraph(engine),
        support=claim_support(engine, timezone=timezone),
    )


def lesson_corrections(
    engine: AsyncEngine, policy: Policy, access: IdentityAccess, *, timezone: str = ZONE,
) -> LessonCorrections:
    """The operator's corrections of what was learned in the units that are on."""
    rows = SqlAdmissionRows(engine, AdmissionIdentity(None, policy, access=access))
    writes = SqlGraphWriteEngine(
        engine, SqlCognitiveGraph(engine), support=claim_support(engine, timezone=timezone))
    return LessonCorrections(
        store=SqlOperationRecords(engine),
        retiring=SqlLessonRetiring(engine, rows, writes), units=policy.named_units)


def thread_stops(engine: AsyncEngine, registration: SqlItemRegistration) -> SqlThreadStops:
    return SqlThreadStops(engine, registration, SqlCognitiveGraph(engine))


def claim_support(engine: AsyncEngine, *, timezone: str = ZONE) -> SqlClaimSupport:
    return SqlClaimSupport(engine, SqlCognitiveGraph(engine), timezone=timezone)

def retrieval(
    engine: AsyncEngine, access: IdentityAccess, lineage: LineagePolicy,
    embedder: QueryEmbedder | None, embedding_model: str | None,
    *, metrics: Metrics | None = None, search_titles: bool = False,
) -> RetrievalService:
    """Build the shared scoped graph reader for a pass."""
    return RetrievalService(
        SqlRetrieval(engine, access, lineage, embedding_model, search_titles=search_titles),
        embedder, metrics=metrics,
    )


def configured_graph_context(
    engine: AsyncEngine, access: IdentityAccess, lineage: LineagePolicy, *,
    embed: bool, embedder_url: str, embedder_model: str,
    metrics: Metrics | None = None, search_titles: bool = False,
) -> tuple[PassAssembler, GraphReadTools]:
    """Share the configured query embedder between live prefetch and read tools."""
    search = query_search(
        embed=embed, embedder_url=embedder_url, embedder_model=embedder_model)
    embedder, model = search.embedder, search.model
    return (
        pass_assembler(engine, access, lineage, embedder, model, metrics=metrics,
                       search_titles=search_titles),
        graph_read_tools(engine, access, lineage, embedder, model, metrics=metrics,
                         search_titles=search_titles),
    )


def graph_read_tools(
    engine: AsyncEngine, access: IdentityAccess, lineage: LineagePolicy,
    embedder: QueryEmbedder | None, embedding_model: str | None,
    *, metrics: Metrics | None = None, search_titles: bool = False,
) -> GraphReadTools:
    return GraphReadTools(
        retrieval(engine, access, lineage, embedder, embedding_model, metrics=metrics,
                  search_titles=search_titles),
        graph_query_engine(engine, access, lineage), access,
    )


def message_graph_ids(
    engine: AsyncEngine, access: IdentityAccess, lineage: LineagePolicy,
) -> SqlMessageGraphIds:
    return SqlMessageGraphIds(graph_query_engine(engine, access, lineage))


def pass_assembler(
    engine: AsyncEngine, access: IdentityAccess, lineage: LineagePolicy,
    embedder: QueryEmbedder | None, embedding_model: str | None,
    *, metrics: Metrics | None = None, search_titles: bool = False,
) -> PassAssembler:
    """Build the graph context assembler for cognition passes."""
    return PassAssembler(
        SqlPassAnchors(engine, access, lineage),
        retrieval(engine, access, lineage, embedder, embedding_model, metrics=metrics,
                  search_titles=search_titles),
        metrics=metrics,
        questions=SqlWakeQuestions(
            engine, access, lineage, embedding_model, titles=search_titles)
        if embedding_model else None,
    )


def proactive_claims(
    engine: AsyncEngine, *, hold_room: HoldRoom | None = None,
) -> SqlProactiveClaims:
    return SqlProactiveClaims(engine, hold_room=hold_room)


def wake_claims(
    engine: AsyncEngine, access: IdentityAccess, lineage: LineagePolicy,
    *, hold_room: HoldRoom | None = None, metrics: Metrics | None = None,
) -> SqlWakeClaims:
    return SqlWakeClaims(
        engine, RetrievalAccess(access, lineage), hold_room=hold_room, metrics=metrics,
    )


def replay_receipts(
    engine: AsyncEngine, access: IdentityAccess, lineage: LineagePolicy,
) -> SqlReplayReceipts:
    return SqlReplayReceipts(engine, access, lineage)
