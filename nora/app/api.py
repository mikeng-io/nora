"""Composition root for Nora's private and public v1 API doors."""

from __future__ import annotations

import functools
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import timedelta
from typing import Any

from aiohttp import web

from nora.agent.egress import mask_coordinates
from nora.agent.own_pages import OwnClearances
from nora.app.blobs_api import media_area
from nora.app.bridge_reader import record_intake_event
from nora.app.composition_asked_about import door_names
from nora.app.composition_recognition import recognition_erasers
from nora.app.connection_operations import connection_operations_route
from nora.app.connections_api import Connections, manages_credentials
from nora.app.feature_api import feature_operations_route
from nora.app.herself_api import Herself, herself_routes
from nora.app.installation_api import InstallationItem
from nora.app.management_routes import management_routes, who_connects
from nora.app.operator_door import OperatorParts, operator_operations, operator_routes
from nora.app.own_credential_api import own_credentials_route
from nora.app.prices_api import DoorPrices, price_operations_route
from nora.app.queues_api import queues_route
from nora.app.relink_api import relink_operations_route
from nora.app.set_up_steps_api import SetUpSteps, may_do, step_operations_route
from nora.app.settings_api import DoorSettings, manages_settings
from nora.app.settings_operations_api import setting_operations_route
from nora.app.setup_api import Setup
from nora.app.status_api import RecordedHealth
from nora.app.usage_api import UsageReads
from nora.calls import DoorCalls, call_offers_route
from nora.computer import (
    computer_exports_route,
)
from nora.conversation import (
    DeviceNotifications,
    DirectAccess,
    DirectChangeAudience,
    DraftChangeAudience,
    Drafts,
    LookedAt,
    OwedTurns,
    Picks,
    PortalLines,
    SentFiles,
    TranscriptRows,
    approval_operations_route,
    bridge_event_operations_route,
    drafts_route,
    message_operations_route,
    messages_route,
    notified_device_operations_route,
    notified_devices_route,
    pick_operations_route,
    reader_rooms_route,
)
from nora.documents import (
    DocumentChangeAudience,
    documents_operations_route,
    documents_route,
)
from nora.domain.api import SESSION_COOKIE_NAME, ByCaller, Caller, CallerKind
from nora.domain.authentication import App, ClientClass
from nora.domain.changes import ChangeAudience, ChangeFeed, SharedAudience
from nora.domain.computer_exports import ComputerExportStore
from nora.domain.documents import DocumentReaders, DocumentStore
from nora.domain.managed_ports import BindingStore, StatementReads, TopologySource
from nora.domain.presence import PresencePositionsStore
from nora.domain.resource_registry import readable_key
from nora.domain.room_hold import RoomHolds
from nora.domain.sent import SentPictures
from nora.infra.sql.changes import ChangeListener
from nora.infra.sql.engine import listen_dsn
from nora.infra.sql.features import SqlFeatures
from nora.infra.sql.relinks import SqlRelinks
from nora.location import (
    DaySources,
    DoorPlaces,
    PlaceIds,
    map_routes,
    place_operations_route,
    places_route,
    told_place_ids,
)
from nora.memory import (
    ClaimActing,
    HoldingChangeAudience,
    LearnedSkillReads,
    MemoryOperations,
    OfferReads,
    OutsideGraph,
    SubjectClaimsRead,
    ThreadStopping,
    claims_route,
    holdings_route,
    intake_operations_route,
    offers_route,
    posts_view,
    threads_route,
)
from nora.music import DoorMusic, music_operations_route, music_routes
from nora.obs.health import serve
from nora.obs.health_api import health_route
from nora.obs.metrics import Metrics, api_operation_recorder, api_read_recorder
from nora.obs.tracing import current_trace_id, instrument_aiohttp_app
from nora.people import (
    MAX_TOKEN_LIFETIME,
    OPERATOR_TOKEN_ENV,
    ActivityReads,
    AppSignIn,
    AuthorityService,
    CodeSignIn,
    DoorPeople,
    FreshProof,
    GrantOperations,
    Issuer,
    OwnProofs,
    PortalLinks,
    ProviderSignIn,
    RecognitionOperations,
    RegisterOperations,
    RegistryOperations,
    RegistryReads,
    ReplacedSessions,
    SessionAuthority,
    SetUp,
    SocialChoiceOperations,
    SqlRecognitionChoice,
    StatementRecord,
    accounts_route,
    activity_route,
    app_sign_in_steps,
    client_used,
    identify_bearer,
    identify_operator,
    identify_person_token,
    links_route,
    looks_after_primary,
    management_operations_route,
    named_viewable_rooms,
    one_question,
    proof_steps,
    proofs_route,
    provider_sign_in_steps,
    read_by_management,
    register_issuer_hand_offs,
    resource_metadata,
    set_up_steps,
    sign_in_routes,
    sign_in_steps,
    unavailable_sign_in_steps,
    viewed_rooms,
    viewer_scopes,
)
from nora.web.v1 import (
    BlobRoute,
    ChangeHub,
    ChangesRoute,
    ChangeTimings,
    CollectionRoute,
    LineRoute,
    OperationRoute,
    PageTraces,
    ReportRoute,
    build_door,
    build_service_door,
)
from nora.web.v1.changes import Clock
from nora.web.v1.operations import FreshProofCheck, opened_to_mcp
from nora.web.v1.services import Services

log = logging.getLogger("nora.app.api")

PRIVATE_API_HOST = "127.0.0.1"
PRIVATE_API_PORT = 9110
PRIVATE_API_BASE_URL = f"http://{PRIVATE_API_HOST}:{PRIVATE_API_PORT}"

# Keep-alives inside a proxy's 60 s idle limit; a check every 10 s answered within 5, so a lost
# room is told, or an ended session closes the stream, within 15 s; an hour's life; a person's
# devices and the pages they just left, which are told late, well under the door.
LIVE_CHANGE_TIMINGS = ChangeTimings(
    keepalive=15.0, decide=1.0, check=10.0, check_timeout=5.0, life=3600.0,
    per_person=12, total=256, slow_bound=32,
)


def build_private_door(
    *,
    routes: Sequence[CollectionRoute[Any]],
    metrics: Metrics,
    token: str,
    operations: Sequence[OperationRoute] = (),
    services: Services | None = None, line: LineRoute | None = None,
) -> web.Application:
    """Build the instrumented private door over the routes it is given: the operator, and each
    registered service within its registration. It takes no sign-in step and ignores cookies."""
    app = build_service_door(
        services=services if services is not None else Services(),
        operator=functools.partial(identify_operator, token=token),
        routes=routes,
        record=api_read_recorder(metrics),
        trace_id=current_trace_id,
        operations=operations,
        record_operation=api_operation_recorder(metrics), line=line,
    )
    instrument_aiohttp_app(app)
    return app


def grantable_kinds(operations: Sequence[OperationRoute]) -> dict[ClientClass, frozenset[str]]:
    """The kinds a person may grant to each class of client: those that name its caller and need no
    fresh proof, which no client can give. So an MCP client is granted none that is not opened."""
    return {client: frozenset(
        f"{route.contract.value}.{spec.kind}" for route in found for spec in route.kinds
        if CallerKind.PERSON in (spec.callers or route.callers) and not spec.fresh_proof)
        for client, found in ((ClientClass.COMMAND_LINE, operations),
                              (ClientClass.MCP, opened_to_mcp(operations)))}


def build_public_door(
    *,
    routes: Sequence[CollectionRoute[Any]],
    metrics: Metrics,
    bindings: BindingStore,
    sessions: SessionAuthority,
    sign_in: CodeSignIn | None = None,
    sign_in_unavailable: bool = False,
    providers: ProviderSignIn | None = None,
    proofs: OwnProofs | None = None, set_up: SetUp | None = None,
    portal_origin: str | None = None,
    operations: Sequence[OperationRoute] = (),
    blobs: Sequence[BlobRoute] = (),
    changes: ChangesRoute | None = None,
    reports: Sequence[ReportRoute] = (),
    issuer: Issuer | None = None,
    issuer_url: str | None = None, resource_url: str | None = None,
    fresh_proof_seconds: float | None = None, statements: StatementRecord | None = None,
    max_token_lifetime: timedelta = MAX_TOKEN_LIFETIME,
    identities: RoomHolds | None = None, apps: Sequence[App] = (), traces: PageTraces | None = None,
    in_a_unit: Callable[[str], Awaitable[bool]] | None = None,
    app_sign_in: AppSignIn | None = None, line: LineRoute | None = None,
) -> web.Application:
    """The instrumented door for person routes: a session (cookie or bearer, never both), and the
    sign-in steps for `portal_origin`, of which one without its part is unavailable or refuses; an
    `issuer` adds its tokens for `resource_url`, metadata of `issuer_url` and its hand-offs."""
    if sign_in is not None and sign_in_unavailable:
        raise ValueError("sign_in and sign_in_unavailable are exclusive")
    if (issuer is None) != (issuer_url is None) or (issuer is None) != (resource_url is None):
        raise ValueError("issuer, issuer_url and resource_url must be set together")
    if issuer is not None and not (issuer_url and resource_url):
        raise ValueError("issuer_url and resource_url must not be empty")
    if issuer is not None and portal_origin is None:
        raise ValueError("the issuer's hand-offs need a configured portal_origin")
    if (issuer is None) != (fresh_proof_seconds is None) or (
            issuer is not None and statements is None):
        raise ValueError("issuer, fresh_proof_seconds and statements go together")
    stream: tuple[ChangesRoute | LineRoute, ...] = (changes,) if changes is not None else ()
    stream += (line,) if line is not None else ()
    for declared in (*routes, *operations, *blobs, *stream, *reports):
        if CallerKind.PERSON not in declared.callers:
            raise ValueError(
                f"public door serves only person routes; refusing {declared.stable_name!r}"
            )

    async def _identify(authorization: str | None) -> Caller | None:
        return await identify_bearer(
            authorization,
            bindings=bindings,
            sessions=sessions,
            issuer=issuer,
            audience=resource_url,
            max_lifetime=max_token_lifetime,
        )

    async def _identify_cookie(cookie_value: str | None) -> Caller | None:
        return await identify_person_token(
            cookie_value,
            bindings=bindings,
            sessions=sessions,
        )

    steps = (sign_in_steps(sign_in) if sign_in is not None
             else unavailable_sign_in_steps() if sign_in_unavailable else ())
    steps += () if providers is None else provider_sign_in_steps(providers)
    steps += () if proofs is None else proof_steps(proofs, codes=sign_in)
    steps += () if set_up is None else set_up_steps(set_up)
    steps += () if portal_origin is None else app_sign_in_steps(app_sign_in)
    replaced = ReplacedSessions(sessions)
    close_hooks = tuple(
        part.close for part in (sign_in, providers, replaced) if part is not None)

    app = build_door(
        routes=routes,
        identify=_identify,
        record=api_read_recorder(metrics),
        trace_id=current_trace_id,
        sign_in_steps=steps,
        portal_origin=portal_origin,
        session_cookie=SESSION_COOKIE_NAME,
        identify_cookie=_identify_cookie,
        on_close=close_hooks,
        operations=operations,
        record_operation=api_operation_recorder(metrics),
        blobs=blobs,
        changes=changes, identities=identities, reports=reports, replaced=replaced.end,
        line=line, mask=mask_coordinates, record_use=client_used,
    )

    async def _no_store(_request: web.Request, response: web.StreamResponse) -> None:
        response.headers.setdefault("Cache-Control", "no-store")

    app.on_response_prepare.append(_no_store)
    if (issuer is not None and issuer_url and resource_url and portal_origin
            and fresh_proof_seconds is not None and statements is not None):
        register_issuer_hand_offs(
            app, issuer=issuer, portal_origin=portal_origin, issuer_url=issuer_url,
            audience=resource_url, apps=apps, bindings=bindings, in_a_unit=in_a_unit,
            grantable=grantable_kinds(operations),
            fresh_proof=FreshProof(
                bindings=bindings, sessions=sessions, statements=statements,
                window=timedelta(seconds=fresh_proof_seconds), codes=sign_in is not None))
        app.middlewares.insert(0, resource_metadata(resource=resource_url, issuer_url=issuer_url))
    instrument_aiohttp_app(app, traces=traces)
    return app


def recognition(
    *, engine: Any, bindings: BindingStore, settings: Any, included: Any = None,
    units_of: Any = None,
) -> RecognitionOperations:
    """People's recognition choice; `included`: who counts as yes until a no, in `units_of`."""
    return RecognitionOperations(
        bindings=bindings, choices=SqlRecognitionChoice(engine), erasers=recognition_erasers(),
        running=settings.enabled, included=included, units_of=units_of,
        group_pictures=settings.group_pictures)


def private_routes(deps: Any) -> tuple[CollectionRoute[Any], ...]:
    """Every route the private door serves, gathered from its owners."""
    bridge_runtime = getattr(deps, "bridge_runtime", None)
    routes: list[CollectionRoute[Any]] = [
        health_route(
            adapters=deps.registry.adapters,
            registry=deps.registry,
            store=deps.record_store,
            doctrine_store=deps.doctrine_store,
        ),
    ]
    if bridge_runtime is not None:
        routes.append(queues_route(runtime=bridge_runtime))
    custody = getattr(deps, "custody", None)
    routes.append(own_credentials_route(None if custody is None else custody.own))
    return (*routes, *operator_routes(getattr(deps, "operator", None) or OperatorParts()))


def private_operations(deps: Any) -> tuple[OperationRoute, ...]:
    """Every operation the private door serves: a bridge's events, where bridge work is run, what
    the wake gate heard, what the controllers report to a Nora that holds the voice herself, and
    what the operator changes."""
    operators = operator_operations(getattr(deps, "operator", None) or OperatorParts())
    voice = tuple(route for name in ("woken_utterances", "voice_events")
                  if (route := getattr(deps, name, None)) is not None)
    bridge_runtime = getattr(deps, "bridge_runtime", None)
    if bridge_runtime is None:
        return (*voice, *operators)
    store = bridge_runtime.store
    return (bridge_event_operations_route(
        record=functools.partial(record_intake_event, store),
        find=lambda alias: store.event_by_alias(alias)), *voice, *operators)


def public_routes(
    *,
    bindings: BindingStore, sessions: SessionAuthority,
    documents: DocumentStore | None = None, document_readers: DocumentReaders | None = None,
    topology: TopologySource | None = None, authority: AuthorityService | None = None,
    room_label: Callable[[str, str], str] | None = None,
    server_label: Callable[[str, str], str] | None = None,
    unit_label: Callable[[str], str] = readable_key, registry: RegistryReads | None = None,
    primary_room: Callable[[str, str], str] | None = None,
    presence: PresencePositionsStore | None = None,
    presence_circles: Callable[[], Awaitable[Mapping[str, frozenset[str]]]] | None = None,
    own_clearances: OwnClearances | None = None,
    past_days: DaySources | None = None,
    subject_claims: SubjectClaimsRead | None = None,
    screen: Callable[[str], str | None] | None = None,
    exports: ComputerExportStore | None = None,
    direct_access: DirectAccess | None = None,
    primary_unit: Callable[[], str | None] | None = None,
    transcript: TranscriptRows | None = None,
    owed_turns: OwedTurns | None = None,
    thread_graph: Callable[[Any], Any] | None = None,
    recognition: RecognitionOperations | None = None,
    social: SocialChoiceOperations | None = None,
    proofs: OwnProofs | None = None,
    statement_reads: StatementReads | None = None,
    roster_services: Mapping[str, frozenset[str]] | None = None,
    recorded_health: RecordedHealth | None = None, installation: InstallationItem | None = None,
    music: DoorMusic | None = None, calls: DoorCalls | None = None,
    places: DoorPlaces | None = None, issuer: Issuer | None = None, steps: SetUpSteps | None = None,
    people: DoorPeople | None = None, herself: Herself | None = None,
    notifications: DeviceNotifications | None = None, links: PortalLinks | None = None,
    drafts: Drafts | None = None, setup: Setup | None = None, features: SqlFeatures | None = None,
    settings: DoorSettings | None = None, usage: UsageReads | None = None,
    prices: DoorPrices | None = None, connections: Connections | None = None,
    offers: OfferReads | None = None, gallery: Any = None, attachments: Any = None,
    activity: ActivityReads | None = None,
) -> tuple[CollectionRoute[Any], ...]:
    """Every route the public door serves, gathered from its owners."""
    routes: list[CollectionRoute[Any]] = [
        accounts_route(bindings=bindings, links=links),
        *sign_in_routes(bindings=bindings, sessions=sessions, issuer=issuer),
        *(() if proofs is None else (proofs_route(proofs),)),
    ]
    if links is not None:
        routes.append(links_route(links=links))
    if documents is not None:
        if document_readers is None:
            raise ValueError("documents and document_readers must be provided together")
        routes.append(documents_route(
            store=documents, bindings=bindings, readers=document_readers,
            room_label=room_label, primary_room=primary_room))
    if exports is not None:
        if own_clearances is None:
            raise ValueError("exports and own_clearances must be provided together")
        routes.append(computer_exports_route(
            store=exports, room_label=room_label, primary_room=primary_room,
            clearances=own_clearances))
    if presence is not None or presence_circles is not None:
        if presence is None or presence_circles is None or own_clearances is None:
            raise ValueError(
                "presence, presence_circles and own_clearances must be provided together")
        routes.extend(map_routes(
            past_days=past_days, store=presence, bindings=bindings, clearances=own_clearances,
            current_circles=presence_circles, grounds=places.reads.grounds if places else None,
        ))
    routes += (activity_route(activity),) if activity is not None else ()
    if subject_claims is not None:
        if screen is None or topology is None or authority is None:
            raise ValueError(
                "subject_claims, screen, topology and authority must be provided together"
            )
        routes.append(claims_route(
            read=subject_claims, bindings=bindings, screen=screen, room_label=room_label,
            viewer_access=functools.partial(viewer_scopes, topology=topology, authority=authority),
            primary_room=primary_room,
        ))
    graph = None
    if thread_graph is not None:
        if screen is None or topology is None or authority is None:
            raise ValueError("thread_graph, screen, topology and authority go together")
        access = functools.partial(viewer_scopes, topology=topology, authority=authority)
        graph = thread_graph(access)
        routes += _member_graph_routes(
            graph=graph, access=access, bindings=bindings, screen=screen,
            room_label=room_label, primary_room=primary_room,
            place_ids=None if places is None else told_place_ids(places.reads),
            herself=herself, offers=offers, gallery=gallery)
    routes += _message_routes(
        direct_access=direct_access, primary_unit=primary_unit, transcript=transcript,
        screen=screen, owed_turns=owed_turns, graph=graph, documents=documents,
        document_readers=document_readers,
        bindings=bindings, topology=topology, authority=authority, people=people, places=places,
    )
    routes += _draft_routes(
        drafts=drafts, direct_access=direct_access, screen=screen, topology=topology,
        authority=authority, room_label=room_label, primary_room=primary_room,
    )
    routes += management_routes(
        bindings=bindings, topology=topology, authority=authority, room_label=room_label,
        server_label=server_label, unit_label=unit_label, statement_reads=statement_reads,
        roster_services=roster_services, people=people,
        recorded_health=recorded_health, installation=installation, sessions=sessions,
        recognition=recognition, social=social, setup=setup, features=features, settings=settings,
        usage=usage, prices=prices, connections=connections, steps=steps, registry=registry)
    if topology is not None and authority is not None and room_label is not None:
        routes.append(reader_rooms_route(functools.partial(
            viewed_rooms, bindings=bindings, topology=topology, authority=authority,
            room_label=room_label)))
    routes += _music_and_places(music, places, room_label, primary_room, primary_unit)
    routes += media_area().gallery_routes(gallery) if gallery is not None else ()
    routes += (media_area().attachments_route(attachments),) if attachments is not None else ()
    routes += (notified_devices_route(notifications),) if notifications is not None else ()
    routes += (call_offers_route(calls.offer, may_call=calls.may_call),) if calls else ()
    return tuple(routes)


def _message_routes(
    *, direct_access: DirectAccess | None, primary_unit: Callable[[], str | None] | None,
    transcript: TranscriptRows | None, screen: Callable[[str], str | None] | None,
    owed_turns: OwedTurns | None, graph: Any, documents: DocumentStore | None,
    document_readers: DocumentReaders | None,
    bindings: BindingStore, topology: TopologySource | None, authority: AuthorityService | None,
    people: DoorPeople | None, places: DoorPlaces | None,
) -> tuple[CollectionRoute[Any], ...]:
    """A person's own messages with Nora, or none where the door has no transcript."""
    if direct_access is None and transcript is None and owed_turns is None:
        return ()
    if direct_access is None or primary_unit is None or transcript is None or screen is None:
        raise ValueError(
            "direct_access, primary_unit, transcript and screen must be provided together"
        )
    return (messages_route(
        access=direct_access, primary_unit=primary_unit, rows=transcript, screen=screen,
        turns=owed_turns, about_names=door_names(
            graph=graph, documents=documents, document_readers=document_readers,
            bindings=bindings, topology=topology,
            authority=authority, primary_unit=primary_unit, screen=screen,
            people=people and people.reach, places=places and places.reads),
    ),)


def _draft_routes(
    *, drafts: Drafts | None, direct_access: DirectAccess | None,
    screen: Callable[[str], str | None] | None, topology: TopologySource | None,
    authority: AuthorityService | None, room_label: Callable[[str, str], str] | None,
    primary_room: Callable[[str, str], str] | None,
) -> tuple[CollectionRoute[Any], ...]:
    """The drafts made for a person, or none where the door has no store of them."""
    if drafts is None:
        return ()
    if direct_access is None or screen is None or topology is None or authority is None:
        raise ValueError("drafts, direct_access, screen, topology and authority go together")
    return (drafts_route(
        drafts=drafts, access=direct_access, screen=screen, room_label=room_label,
        primary_room=primary_room,
        viewer_access=functools.partial(viewer_scopes, topology=topology, authority=authority)),)


def _music_and_places(
    music: DoorMusic | None, places: DoorPlaces | None,
    room_label: Callable[[str, str], str] | None,
    primary_room: Callable[[str, str], str] | None, primary_unit: Callable[[], str | None] | None,
) -> list[CollectionRoute[Any]]:
    routes: list[CollectionRoute[Any]] = [*music_routes(music.reads)] if music else []
    if places is not None:
        routes.append(places_route(places.reads, room_label, primary_room, primary_unit))
    return routes


def _member_graph_routes(
    *, graph: Any, access: Any, bindings: BindingStore, screen: Callable[[str], str | None],
    room_label: Callable[[str, str], str] | None,
    primary_room: Callable[[str, str], str] | None, place_ids: PlaceIds | None,
    herself: Herself | None, offers: OfferReads | None, gallery: Any,
) -> list[CollectionRoute[Any]]:
    """What is read of the graph under the member authority, the skills Nora learned included."""
    # Who may see a message's picture is the gallery's to say, also while its page is switched off.
    pictures: SentPictures | None = None if gallery is None else gallery.reads.sent_with
    routes = [route(graph=graph, bindings=bindings, viewer_access=access, screen=screen,
                    room_label=room_label, pictures=pictures) for route in (
                        functools.partial(threads_route, primary_room=primary_room,
                                          place_ids=place_ids, offers=offers),
                        holdings_route)]
    if herself is not None:
        routes += herself_routes(herself, ByCaller(*(LearnedSkillReads(
            graph=held, bindings=bindings, viewer_access=access, screen=screen).shown
            for held in (graph, OutsideGraph(graph)))))
    if offers is not None:
        routes.append(offers_route(offers))
    return routes


def _instance_operations(
    relinks: SqlRelinks | None, features: SqlFeatures | None, settings: DoorSettings | None,
    prices: DoorPrices | None, connections: Connections | None, steps: SetUpSteps | None,
    topology: TopologySource, authority: AuthorityService, fresh_proof: FreshProofCheck,
) -> list[OperationRoute]:
    """What only whoever looks after the primary unit, or manages settings or credentials, may."""
    theirs = functools.partial(read_by_management, topology=topology, authority=authority,
                               manages=looks_after_primary)
    of_settings = functools.partial(read_by_management, topology=topology, authority=authority,
                                    manages=manages_settings)
    of_credentials = functools.partial(read_by_management, topology=topology, authority=authority,
                                       manages=manages_credentials)
    routes = []
    if relinks is not None:
        routes.append(relink_operations_route(
            relinks, fresh_proof=fresh_proof, by_management=of_credentials))
    if features is not None:
        routes.append(feature_operations_route(
            features, fresh_proof=fresh_proof, by_management=theirs))
    if connections is not None:
        routes.append(connection_operations_route(
            connections, who=who_connects(topology, authority), fresh_proof=fresh_proof))
    if settings is not None:
        routes.append(setting_operations_route(
            settings.requests, at_host=settings.at_host, fresh_proof=fresh_proof,
            by_management=of_settings))
    if prices is not None:
        routes.append(price_operations_route(
            prices, fresh_proof=fresh_proof, by_management=of_settings))
    if steps is not None:
        routes.append(step_operations_route(
            steps.record, fresh_proof=fresh_proof, by_management=lambda step: functools.partial(
                read_by_management, topology=topology, authority=authority,
                manages=may_do(step))))
    return routes


def public_operations(
    *,
    documents: DocumentStore | None = None, document_readers: DocumentReaders | None = None,
    topology: TopologySource | None = None, authority: AuthorityService | None = None,
    memory_operations: MemoryOperations | None = None, claims: ClaimActing | None = None,
    thread_stops: ThreadStopping | None = None,
    thread_graph: Callable[[Any], Any] | None = None,
    bindings: BindingStore | None = None, sessions: SessionAuthority | None = None,
    statements: StatementRecord | None = None,
    fresh_proof_seconds: float | None = None,
    codes: bool = True,
    portal_lines: PortalLines | None = None,
    direct_access: DirectAccess | None = None,
    primary_unit: Callable[[], str | None] | None = None,
    portal_answered: bool = False,
    transcript: TranscriptRows | None = None,
    screen: Callable[[str], str | None] | None = None,
    music: DoorMusic | None = None,
    recognition: RecognitionOperations | None = None,
    people: DoorPeople | None = None,
    notifications: DeviceNotifications | None = None,
    links: PortalLinks | None = None,
    grants: GrantOperations | None = None, registry: RegistryOperations | None = None,
    registrations: RegisterOperations | None = None, proofs: OwnProofs | None = None,
    social: SocialChoiceOperations | None = None, connections: Connections | None = None,
    places: DoorPlaces | None = None, sent_files: SentFiles | None = None,
    issuer: Issuer | None = None,
    drafts: Drafts | None = None, cards_on: bool = False, steps: SetUpSteps | None = None,
    offers: OfferReads | None = None, picks: Picks | None = None, gallery: Any = None,
    relinks: SqlRelinks | None = None, features: SqlFeatures | None = None,
    settings: DoorSettings | None = None, prices: DoorPrices | None = None,
) -> tuple[OperationRoute, ...]:
    """Every operation route the public door serves. Fresh proof needs `fresh_proof_seconds`,
    `statements`, `codes`; a message is unavailable until `portal_answered`, a reply also without
    `transcript`, `screen`, one with files without `sent_files`, a pick until `cards_on`."""
    routes: list[OperationRoute] = []
    if bindings is not None or sessions is not None:
        if (bindings is None or sessions is None or statements is None
                or fresh_proof_seconds is None):
            raise ValueError("bindings, sessions, statements and fresh_proof_seconds go together")
        # Areas that do not import people are handed its fresh-proof check.
        fresh = FreshProof(
            bindings=bindings, sessions=sessions, statements=statements, codes=codes,
            window=timedelta(seconds=fresh_proof_seconds)).missing_step
        routes.append(management_operations_route(
            bindings=bindings, sessions=sessions, statements=statements, codes=codes,
            fresh_proof_window=timedelta(seconds=fresh_proof_seconds), recognition=recognition,
            looks=None if people is None else people.looks, links=links, grants=grants,
            registry=registry, registrations=registrations, social=social, proofs=proofs,
            issuer=issuer,
        ))
        if notifications is not None:
            routes.append(notified_device_operations_route(notifications, fresh_proof=fresh))
        if topology is not None and authority is not None:
            routes += _instance_operations(
                relinks, features, settings, prices, connections, steps, topology, authority,
                fresh)
    elif notifications is not None:
        raise ValueError("notifications need bindings, sessions and fresh_proof_seconds")
    intake = (memory_operations, claims, thread_stops, thread_graph)
    if any(dep is not None for dep in (documents, topology, authority, *intake)):
        owner = documents is not None or any(dep is not None for dep in intake)
        if not owner or topology is None or authority is None:
            raise ValueError(
                "documents or intake, with topology and authority, must be provided together"
            )
        if any(dep is not None for dep in intake):
            if (memory_operations is None or claims is None or thread_stops is None
                    or thread_graph is None):
                raise ValueError(
                    "memory_operations, claims, thread_stops and thread_graph go together")
            if (bindings is None or sessions is None or statements is None
                    or fresh_proof_seconds is None):
                raise ValueError(
                    "intake needs bindings, sessions, statements and fresh_proof_seconds")
            access = functools.partial(viewer_scopes, topology=topology, authority=authority)
            routes.append(
                intake_operations_route(
                    store=memory_operations,
                    claims=claims,
                    viewer_access=access,
                    fresh_proof=fresh,
                    stopping=thread_stops, graph=thread_graph(access), bindings=bindings,
                )
            )
    if any(dep is not None for dep in (portal_lines, direct_access, primary_unit)):
        if portal_lines is None or direct_access is None or primary_unit is None:
            raise ValueError("portal_lines, direct_access and primary_unit go together")
        routes.append(message_operations_route(
            lines=portal_lines, access=direct_access, primary_unit=primary_unit,
            answered=portal_answered, transcript=transcript, screen=screen, files=sent_files,
        ))
    if drafts is not None:
        if direct_access is None or screen is None:
            raise ValueError("drafts, direct_access and screen go together")
        routes.append(approval_operations_route(
            drafts=drafts, access=direct_access, screen=screen, sent=cards_on))
    if picks is not None:
        if offers is None or direct_access is None:
            raise ValueError("picks, offers and direct_access go together")
        routes.append(pick_operations_route(
            picks=picks, access=direct_access, taken=cards_on,
            see=lambda viewer, offer: offers.get_offer(viewer, offer_id=offer)))
    if documents is not None:
        if document_readers is None:
            raise ValueError("documents and document_readers must be provided together")
        routes.append(documents_operations_route(store=documents, readers=document_readers))
    if music is not None:
        routes.append(music_operations_route(music.operations, music.names))
    if places is not None:
        routes.append(place_operations_route(places.operations))
    if gallery is not None:
        routes.append(media_area().own_face_operations_route(gallery.own))
    return tuple(routes)


def live_changes(
    *,
    database_url: str,
    topology: TopologySource,
    authority: AuthorityService,
    direct_access: DirectAccess | None = None,
    primary_unit: Callable[[], str | None] | None = None,
    music: ChangeAudience | None = None,
    people: Mapping[ChangeFeed, ChangeAudience] | None = None,
    places: ChangeAudience | None = None,
    thread_graph: Callable[[Any], Any] | None = None, gallery: Any = None,
    timings: ChangeTimings = LIVE_CHANGE_TIMINGS,
    clock: Clock | None = None,
    looked_at: LookedAt | None = None,
    health_interval: float = 15.0,
    health_timeout: float = 5.0,
    backoff: Sequence[float] = (0.5, 1.0, 2.0, 5.0, 10.0, 30.0),
) -> ChangesRoute:
    """The change stream: documents, lines and drafts with the direct access, holdings and posts
    with the member graph, own references with the gallery, and what else is given. `looked_at` is
    told of each browser holding a stream. Its one connection lives as long as the door."""
    named_rooms = functools.partial(named_viewable_rooms, topology=topology, authority=authority)
    audiences: dict[ChangeFeed, ChangeAudience] = {
        ChangeFeed.FILES: DocumentChangeAudience(named_rooms)}
    if (direct_access is None) != (primary_unit is None):
        raise ValueError("direct_access and primary_unit must be provided together")
    if direct_access is not None and primary_unit is not None:
        audiences[ChangeFeed.LINES] = DirectChangeAudience(direct_access, primary_unit)
        audiences[ChangeFeed.DRAFTS] = DraftChangeAudience(direct_access)
    if thread_graph is not None:
        access = functools.partial(viewer_scopes, topology=topology, authority=authority)
        holdings = HoldingChangeAudience(thread_graph(access), access)
        audiences[ChangeFeed.HOLDINGS] = holdings
        audiences[ChangeFeed.POSTS] = SharedAudience(holdings, posts_view)
        audiences[ChangeFeed.ATTACHMENTS] = SharedAudience(holdings, media_area().attachments_view)
    if gallery is not None:
        audiences[ChangeFeed.REFERENCES] = media_area().ReferenceChangeAudience()
    if music is not None:
        audiences[ChangeFeed.MUSIC] = music
    if places is not None:
        audiences[ChangeFeed.PLACES] = places
    audiences.update(people or {})
    hub = ChangeHub(audiences, timings, clock, one_question)
    listener = ChangeListener(
        listen_dsn(database_url), hub, health_interval=health_interval,
        health_timeout=health_timeout, backoff=backoff,
    )
    return ChangesRoute(hub=hub, start=listener.start, stop=listener.close,
                        looked_at=looked_at)


async def open_private_door(
    deps: Any,
    *,
    token: str,
    port: int = PRIVATE_API_PORT,
    services: Services | None = None,
    host: str = PRIVATE_API_HOST,
) -> web.AppRunner | None:
    """Open the private door when there is an operator token or a registered service. A port it
    cannot have leaves the door closed and Nora running: nobody's conversation depends on it."""
    if not token and not services:
        log.info("private api door not opened: %s is unset", OPERATOR_TOKEN_ENV)
        return None
    app = build_private_door(
        routes=private_routes(deps),
        metrics=deps.metrics,
        token=token,
        operations=private_operations(deps),
        services=services, line=deps.live_passes,
    )
    try:
        runner = await serve(app, port, host=host)
    except OSError as exc:
        log.error("private api door not opened on port %s: %s", port, exc.strerror)
        return None
    bound_port = runner.addresses[0][1] if runner.addresses else port
    log.info("private api door listening on %s:%s", host, bound_port)
    return runner
