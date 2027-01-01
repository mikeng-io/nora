"""Nora's public API door, put together from configuration and one database engine.

`open_door_parts` builds what the routes need, taking what a running Nora already holds when it is
handed in; `public_door` builds the door from those parts. Neither needs a bridge, a poller, a
channel or a model. The parts close only what they built: the engine and a handed-in part are not.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import importlib
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote

import aiohttp
from aiohttp import web

from nora.access import EmptyPersons, IdentityAccess
from nora.agent.own_pages import OwnPages
from nora.app.activity import DigitalActivity
from nora.app.api import (
    build_public_door,
    live_changes,
    public_operations,
    public_routes,
    recognition,
)
from nora.app.audience import RecordingCircles
from nora.app.blobs_api import public_blobs
from nora.app.bridge_obligations import enqueue_portal_turn
from nora.app.composition_attachments import door_attachments
from nora.app.composition_gallery import door_gallery
from nora.app.composition_notifications import (
    device_notifications,
    forget_devices,
    open_portals,
)
from nora.app.composition_recognition import (
    included_members,
    names_in_rooms,
    recognition_erasers,
)
from nora.app.composition_stores import build_doctrine, circle_observations, code_service
from nora.app.connections_api import Connections, door_connections
from nora.app.documents_service import primary_room
from nora.app.herself_api import Herself
from nora.app.installation_api import InstallationItem, installation_item, takes_files
from nora.app.page_faults_api import page_fault_sender, page_faults_route
from nora.app.page_visits_api import page_visits_route
from nora.app.plugins import plugin_rail_lines
from nora.app.prices_api import DoorPrices
from nora.app.room_names import RoomNames
from nora.app.set_up_steps_api import SetUpSteps
from nora.app.settings_api import DoorSettings
from nora.app.setup_api import Setup
from nora.app.startup import StartupError
from nora.app.status_api import RecordedHealth, activity_sources, recorded_parts
from nora.app.usage_api import UsageReads
from nora.calls import DoorCalls
from nora.conversation import (
    CardPictureReads,
    DeviceNotifications,
    LineFileReads,
    LookedAt,
    Picks,
    SqlDrafts,
    SqlOwedTurns,
    SqlPicks,
    SqlPortalLines,
    holds_direct,
)
from nora.domain.api import SESSION_COOKIE_NAME
from nora.domain.authentication import App
from nora.domain.graph_stimuli import EmissionPolicy
from nora.domain.managed import ObservationFreshness, Verdict, room_scope_id
from nora.domain.management import Scope, ScopeKind
from nora.domain.room_hold import RoomHolds
from nora.infra.blocking import BlockingPool
from nora.infra.ory import KratosClient, KratosPublicClient, OrySession, OrySignInError
from nora.infra.sql import SqlRecordStore
from nora.infra.sql.activity import SqlActivityStore
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.computer_exports import SqlComputerExportStore
from nora.infra.sql.documents import SqlDocumentStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.features import SqlFeatures
from nora.infra.sql.health_history import SqlHealthHistory
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.managed_identity import PERSON_LOCKS, SqlBindingStore
from nora.infra.sql.prices import SqlPrices
from nora.infra.sql.relinks import SqlRelinks
from nora.infra.sql.revisions import SqlRevisionStore
from nora.infra.sql.room_holds import SqlRoomHolds
from nora.infra.sql.room_names import SqlRoomNames
from nora.infra.sql.setting_reads import SqlSettingReads
from nora.infra.sql.setting_requests import SqlSettingRequests
from nora.infra.sql.setup_reads import SqlSetupReads
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.infra.sql.usage import SqlUsage
from nora.memory import OfferHolders, OfferReads, SqlOfferHolders
from nora.obs.metrics import Metrics
from nora.obs.page_faults import PageFaultSender
from nora.people import (
    AccountSessions,
    ActivityReads,
    CodeSignIn,
    DoorPeople,
    GrantOperations,
    KratosSessionAuthority,
    KratosSessionOpener,
    OwnProofs,
    PortalLinks,
    ProviderSignIn,
    RecognitionOperations,
    RegisterOperations,
    RegistryOperations,
    SetUp,
    SocialChoiceOperations,
    SqlStatementReads,
    app_sign_in,
    managed_services,
    ory_session,
    viewer_scopes,
)
from nora.web.v1 import PageTraces

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from nora.app.otp import OtpService
    from nora.config import Config
    from nora.doctrine.loader import DoctrineStore
    from nora.domain.blobs import CheckedBlobs
    from nora.domain.managed_ports import BindingStore
    from nora.people import Issuer, ManagedServices
    from nora.policy import Policy

log = logging.getLogger("nora.app.public_door")

Close = Callable[[], Awaitable[None]]

#: The areas whose wiring builds the door's parts, loaded when it starts.
AREAS = ("calls", "documents", "location", "media", "memory", "music", "people")
#: Connections for what is asked about people and access, beside the requests' pool: each is
#: asked for a moment, so a read that holds one connection never waits for its own pool.
IDENTITY_CONNECTIONS = 4
#: One person's graph reads hold at most this part of the requests' pool, the others wait.
GRAPH_READS_SHARE = 3
#: How many music searches run at once, how many reads of a piece of a file, and how many checks
#: of a whole file.
SEARCH_THREADS = 4
FILE_THREADS = 8
CHECK_THREADS = 4
#: How many parts of files people send in are stored at once.
UPLOAD_THREADS = 4
#: How long any of them waits for a thread before it is unavailable, in seconds.
LONGEST_WAIT = 10.0


class PublicDoorError(Exception):
    """The door's parts cannot be built from this configuration; the message names the setting."""


@dataclass(frozen=True)
class SharedParts:
    """What a running Nora already holds and hands the door instead of a second copy: one grant
    store sees every grant write, one alias snapshot, one doctrine, one blob store."""

    managed: ManagedServices
    doctrine: DoctrineStore
    blobs: CheckedBlobs | None
    metrics: Metrics
    session: aiohttp.ClientSession
    ory: OrySession


@dataclass(frozen=True)
class DoorParts:
    """Everything the public door's routes need, and the closing of what was built for them."""

    shared: SharedParts
    policy: Policy
    #: What somebody's own pages may show them.
    own: OwnPages
    #: What a room is called in every read, by the name its platform shows.
    room_names: RoomNames
    sessions: KratosSessionAuthority
    kratos_public: KratosPublicClient
    #: Records a code's request and checks the code; None leaves both sign-in steps unavailable.
    sign_in: CodeSignIn | None
    documents: SqlDocumentStore
    document_readers: Any
    exports: SqlComputerExportStore
    claims: Any
    memory_operations: Any
    thread_stops: Any
    thread_graph: Callable[..., Any]
    presence: Any
    presence_circles: Callable[[], Awaitable[Mapping[str, frozenset[str]]]]
    past_days: Any
    screen: Callable[[str], str | None]
    transcript: SqlTranscriptHistory
    owed_turns: SqlOwedTurns
    statement_reads: SqlStatementReads
    #: Each roster sync service with the platforms it stands for.
    roster_services: Mapping[str, frozenset[str]]
    portal_lines: SqlPortalLines
    #: Holds each submission's identity where every process serving this door sees it.
    identities: RoomHolds
    recognition: RecognitionOperations
    providers: ProviderSignIn
    links: PortalLinks
    social: SocialChoiceOperations
    proofs: OwnProofs
    #: How the first person comes in, while nobody looks after her.
    set_up: SetUp
    recorded_health: RecordedHealth
    herself: Herself
    notifications: DeviceNotifications
    #: None while notifications are off: then nobody needs to know who looks.
    looked_at: LookedAt | None
    installation: InstallationItem
    #: How she is connected and what is on, for whoever looks after the primary unit.
    setup: Setup
    #: What she is connected to outside, for whoever may manage credentials.
    connections: Connections
    usage: UsageReads
    relinks: SqlRelinks
    #: What of the web app is switched on under Manage.
    features: SqlFeatures
    #: How she is set, and what is asked to be changed of it.
    settings: DoorSettings
    prices: DoorPrices
    #: What is left between nothing and her first answer.
    steps: SetUpSteps
    database_url: str
    portal_origin: str
    fresh_proof_seconds: float
    people: DoorPeople
    drafts: SqlDrafts
    #: Whether a Nora on this database makes drafts and offers and acts on their answers.
    cards_on: bool
    offer_holders: OfferHolders
    picks: Picks
    #: What people do online, given the portal's member access; None where nothing of it is read.
    activity: Callable[[Any], DigitalActivity] | None = None
    music: Any = None
    places: Any = None
    #: Passes the web app's crash reports on to Sentry; None lets each one go.
    page_faults: PageFaultSender | None = None
    #: Whether the visits its pages tell of become spans.
    page_visits: bool = False
    #: Client sign-ins, with Nora's own public URL and her issuer's; None while they are off.
    issuer: Issuer | None = None
    url: str | None = None
    issuer_url: str | None = None
    #: The apps it tells who somebody is.
    apps: tuple[App, ...] = ()
    #: What people send in (`nora.media`'s `DoorUploads`).
    uploads: Any = None
    #: The gallery, given the portal's member access and the reads of a direct line's files.
    gallery: Callable[[Any, LineFileReads], Any] | None = None
    #: The files people sent, given the same and the reads of a direct line's files.
    attachments: Callable[[LineFileReads], Any] | None = None
    #: Who may call her, and the line on to the call host.
    calls: DoorCalls | None = None
    #: Whether the change stream is served.
    live_changes: bool = True
    owned: tuple[Close, ...] = ()

    def primary_unit(self) -> str | None:
        """The policy's primary unit as the routes name it, read at each call."""
        address = self.policy.registry.primary_unit()
        return None if address is None else unquote(address.key)

    async def aclose(self) -> None:
        """Close what `open_door_parts` built, newest first; never the engine or a shared part."""
        await close_each(reversed(self.owned))


async def close_each(closes: Iterable[Close]) -> None:
    """Run every close even when one fails, then raise in fixed words: a failure's own message
    may name a host or a key, so only its class is logged."""
    failed = False
    for close in closes:
        try:
            await close()
        except Exception as exc:  # noqa: BLE001 — the rest still close; raised below
            log.error("public door: a close failed (%s)", type(exc).__name__)
            failed = True
    if failed:
        raise PublicDoorError("a part of the public door did not close")


async def open_door_parts(
    cfg: Config, engine: AsyncEngine, *, policy: Policy, database_url: str,
    shared: SharedParts | None = None,
) -> DoorParts:
    """Build the door's parts over `engine`, the door's own small share of the database. `policy`
    is the caller's live one; `shared` is what a running Nora hands in, else it is built here."""
    owned: list[Close] = []
    try:
        if shared is None:
            shared = await _own_shared(cfg, engine, policy, database_url, owned)
        return _parts(cfg, engine, policy, database_url, shared, owned)
    except BaseException:
        with contextlib.suppress(Exception):  # each close failure is logged; the cause is raised
            await close_each(reversed(owned))
        raise


async def _own_shared(
    cfg: Config, engine: AsyncEngine, policy: Policy, database_url: str, owned: list[Close],
) -> SharedParts:
    session = aiohttp.ClientSession()
    owned.append(session.close)
    metrics = Metrics()
    try:
        ory = await ory_session(cfg.identity.managed, session)
        managed = managed_services(
            managed=cfg.identity.managed, session=ory, policy=policy,
            engine=_beside(cfg, database_url, "nora_public_door_identity",
                           min(IDENTITY_CONNECTIONS, cfg.api.public.pool_size), owned),
            credentials=cfg.credentials, circle_observations=circle_observations(cfg),
            # The door serves positions through these circles, so it records them first.
            record_circles=RecordingCircles(SqlRevisionStore(engine), metrics=metrics),
            freshness=ObservationFreshness(
                max_age_ms=int(cfg.identity.onboarding.interval_seconds * 1000)),
            recognition_erasers=recognition_erasers(), sessions_ended=forget_devices(engine),
            lock_engine=_beside(
                cfg, database_url, "nora_public_door_lock", 1 + PERSON_LOCKS, owned),
        )
    except ValueError:
        raise PublicDoorError(
            "an [identity.managed] key variable does not resolve") from None
    except OrySignInError as exc:
        raise PublicDoorError(str(exc)) from None
    try:
        # Read once: every text shown asks for it, and the door's files are its image's own.
        doctrine = build_doctrine(cfg, cfg.content_checks.enabled, metrics,
                                  reload="startup").doctrine_store
    except StartupError:
        raise PublicDoorError("[doctrine] dir holds doctrine that does not load") from None
    blobs = _blob_store(cfg, owned)
    importlib.import_module("nora.memory").wire.tell_acquaintances(engine, managed.access)
    return SharedParts(managed=names_in_rooms(cfg, managed), doctrine=doctrine, blobs=blobs,
                       metrics=metrics, session=session, ory=ory)


def _beside(
    cfg: Config, database_url: str, name: str, connections: int, owned: list[Close],
) -> AsyncEngine:
    """Connections beside the requests' pool, for work that must not wait for that pool."""
    seconds = cfg.api.public.statement_timeout_seconds
    engine = create_sql_engine(
        database_url, pool_size=connections, pool_timeout=seconds,
        keep_connections=cfg.store.keep_connections,
        session_settings={"statement_timeout": str(int(seconds * 1000)), "application_name": name})
    owned.append(engine.dispose)
    return engine


def _sign_in(
    cfg: Config, engine: AsyncEngine, shared: SharedParts, opener: KratosSessionOpener,
    health: RecordedHealth, database_url: str, owned: list[Close],
) -> CodeSignIn | None:
    """The sign-in steps while `[otp]` is on; the Nora that holds the platform makes the code."""
    if not cfg.otp.enabled:
        return None
    secret = cfg.credentials.get(cfg.otp.secret_env, "").strip()
    if not secret:
        log.warning("public door: the sign-in steps are unavailable, [otp] secret_env is unset")
        return None
    managed = shared.managed

    def _codes(engine: AsyncEngine, bindings: BindingStore) -> OtpService:
        return code_service(
            cfg, engine, secret=secret.encode(), persons=EmptyPersons(),
            doctrine_store=shared.doctrine, metrics=shared.metrics, adapters={}, records=None,
            bindings=bindings)

    # Recording takes longer for a registered account, so it takes nothing a request waits for.
    # Requests past a full queue are dropped: one connection loses real ones in a flood.
    beside = _beside(cfg, database_url, "nora_public_door_codes", 4, owned)
    return CodeSignIn(codes=_codes(engine, managed.bindings), opener=opener,
                      platforms=[name for name, on in cfg.platforms if on.enabled],
                      well=health.platforms_well,
                      requests=_codes(beside, SqlBindingStore(beside)),
                      account_sessions=AccountSessions(managed.bindings))


def _blob_store(cfg: Config, owned: list[Close]) -> CheckedBlobs | None:
    """The RustFS media store, or None, so files' bytes are unavailable, and none is taken in."""
    rustfs = cfg.media.rustfs
    if not takes_files(cfg):
        # A folder store's first read recovers files it finds set aside, which is a write.
        log.warning("public door: files' bytes unavailable, it keeps them only in RustFS")
        return None
    from nora.app.file_store import files_client, media_cipher
    from nora.infra.blobs.rustfs import RustfsBlobStore

    try:
        cipher = media_cipher(cfg)
        # A connection for every thread, so a check never takes a piece's.
        s3 = files_client(cfg, connections=FILE_THREADS + CHECK_THREADS + UPLOAD_THREADS)
    except StartupError as exc:
        if rustfs.region:
            # None of it is asked for again, so files would stay away for good.
            raise PublicDoorError(str(exc)) from None
        log.warning("public door: files' bytes unavailable, %s", exc)
        return None

    async def _close() -> None:
        await asyncio.to_thread(s3.close)

    files = BlockingPool("door-files", threads=FILE_THREADS, longest_wait=LONGEST_WAIT)
    checks = BlockingPool("door-checks", threads=CHECK_THREADS, longest_wait=LONGEST_WAIT)
    takes = BlockingPool("door-uploads", threads=UPLOAD_THREADS, longest_wait=LONGEST_WAIT)
    owned += (_close, files.aclose, checks.aclose, takes.aclose)
    return RustfsBlobStore(s3_client=s3, bucket=rustfs.bucket, cipher=cipher, run=files.run,
                           run_check=checks.run, run_take=takes.run)


def _graph_reads(
    cfg: Config, memory: Any, engine: AsyncEngine, access: IdentityAccess, lineage: Any,
) -> Callable[..., Any]:
    """The graph as a viewer may read it; one person's reads take turns, unless told not to."""
    turns = memory.ReadTurns(max(1, cfg.api.public.pool_size // GRAPH_READS_SHARE))
    index = cfg.memory.index
    search = memory.query_search(
        embed=index.embed, embedder_url=index.embedder_url, embedder_model=index.embedder_model,
        search_titles=index.search_titles)

    def _graph(viewer: Any, *, waits: bool = True) -> Any:
        return memory.graph_query_engine(engine, access, lineage, viewer_access=viewer,
                                         turns=turns if waits else None, search=search)

    return _graph


def _registration(
    cfg: Config, engine: AsyncEngine, policy: Policy, access: IdentityAccess,
) -> SqlItemRegistration:
    """How the door registers a row. Its engine is given it too, to answer which units are on."""
    registration = SqlItemRegistration(
        RegistrationScope(policy, None, access=access),
        RuntimeRevisions(cfg.model_dump(), policy, None),
        emission=EmissionPolicy(cfg.cognition.wake.emission),
    )
    engine.update_execution_options(item_registration=registration)
    return registration


def _parts(
    cfg: Config, engine: AsyncEngine, policy: Policy, database_url: str, shared: SharedParts,
    owned: list[Close],
) -> DoorParts:
    wires = {name: importlib.import_module(f"nora.{name}").wire for name in AREAS}
    searches = BlockingPool("door-search", threads=SEARCH_THREADS, longest_wait=LONGEST_WAIT)
    owned.append(searches.aclose)
    page_faults = page_fault_sender(cfg)
    if page_faults is not None:
        owned.append(page_faults.aclose)
    access = shared.managed.access
    ory = cfg.identity.managed
    kratos_public = KratosPublicClient(shared.ory, ory.kratos_public_url,
                                       timeout_seconds=ory.timeout_seconds)
    admin_key = _key(cfg, ory.kratos_admin_key_env)
    kratos_admin = KratosClient(shared.ory, ory.kratos_admin_url,
                                timeout_seconds=ory.timeout_seconds, api_key=admin_key)
    sessions = KratosSessionAuthority(public=kratos_public, admin=kratos_admin,
                                      sessions_ended=forget_devices(engine))
    opener = KratosSessionOpener(public=kratos_public, admin=kratos_admin)
    recorded_health = RecordedHealth(recorded_parts(cfg), SqlHealthHistory(engine))
    sign_in = _sign_in(cfg, engine, shared, opener, recorded_health, database_url, owned)
    registration = _registration(cfg, engine, policy, access)
    lineage = wires["people"].lineage(policy, cfg, access.persons_view(), access=access).lineage
    own = OwnPages(access, lineage)
    memory, doctrine = wires["memory"], shared.doctrine
    issuer = wires["people"].issuer(ory, shared.ory)
    positions = wires["location"].positions_store(cfg, engine, shared.metrics, access)

    async def _may_send(person_id: str) -> bool:
        unit = policy.registry.primary_unit()
        if unit is None:
            raise LookupError("no unit answers a portal message")
        return await holds_direct(access, unquote(unit.key), person_id)

    uploads = wires["media"].uploads(
        engine, blobs=shared.blobs, may_send=_may_send, max_bytes=cfg.media.max_bytes)
    screen = wires["documents"].context_screen(
        content_checks=cfg.content_checks.enabled, doctrine_store=lambda: doctrine,
        canary=cfg.doctrine.canary)

    telegram = wires["people"].telegram_session(cfg)
    if telegram is not None:
        owned.append(telegram.close)
    names, features = RoomNames(policy, SqlRoomNames(engine)), SqlFeatures(engine)
    names_of = wires["music"].person_names(shared.managed.bindings.person)
    thread_graph = _graph_reads(cfg, memory, engine, access, lineage)
    proofs = wires["people"].own_proofs(
        shared.managed, cfg=cfg, sessions=sessions, codes=sign_in is not None, engine=engine)
    connections = door_connections(cfg, engine, policy, recorded_health, names_of)
    return DoorParts(
        shared=shared, policy=policy, own=own, room_names=names, sessions=sessions,
        kratos_public=kratos_public, sign_in=sign_in, proofs=proofs, screen=screen,
        documents=SqlDocumentStore(engine), exports=SqlComputerExportStore(engine),
        document_readers=wires["documents"].ClearedReaders(
            access, lineage, refresh=policy.refresh),
        claims=memory.subject_claims(engine, access, lineage),
        memory_operations=memory.memory_intake(
            engine, registration, timezone=cfg.cognition.timezone),
        thread_stops=memory.thread_stops(engine, registration),
        presence=positions, presence_circles=access.current_circles,
        past_days=wires["location"].past_days(
            cfg, memory.SqlPastDays(engine), plugin_rail_lines(cfg)),
        transcript=SqlTranscriptHistory(engine), owed_turns=SqlOwedTurns(engine),
        statement_reads=SqlStatementReads(engine),
        roster_services={
            name: service.sources for name, service in cfg.identity.provisioning.items()},
        # Written as Nora's own store writes a person's line: owned, registered in the graph.
        portal_lines=SqlPortalLines(
            records=SqlRecordStore(
                engine, metrics=shared.metrics, mention_persons=access.resolve_ref,
                direct_owner=access.direct_owner, registration=registration),
            owe_turn=functools.partial(enqueue_portal_turn, store=SqlBridgeStore(engine)),
            take_files=uploads.take),
        identities=SqlRoomHolds(engine, work=True), looked_at=open_portals(cfg, engine),
        recognition=recognition(
            engine=engine, bindings=shared.managed.bindings, units_of=access.member_units,
            included=included_members(cfg, access), settings=cfg.media.recognition),
        providers=wires["people"].provider_sign_in(
            shared.managed, cfg=cfg, session=shared.ory, sessions=sessions, opener=opener,
            admin_key=admin_key, telegram=telegram),
        links=wires["people"].portal_links(
            shared.managed, sessions, engine=engine, reach=_reached_at(cfg),
            code_key=cfg.credentials.get(cfg.otp.secret_env, "").strip().encode()),
        social=wires["people"].own_choices(shared.managed),
        set_up=wires["people"].set_up(shared.managed, cfg=cfg, engine=engine, opener=opener),
        recorded_health=recorded_health, herself=Herself.from_config(cfg, doctrine),
        notifications=device_notifications(
            cfg, engine, bindings=shared.managed.bindings, sessions=sessions),
        installation=installation_item(cfg), database_url=database_url, connections=connections,
        setup=Setup.from_config(cfg, policy, recorded_health, SqlSetupReads(engine),
                                features=features, names=names_of),
        usage=UsageReads(SqlUsage(engine), cfg.cognition.timezone, policy.unit_name,
                         policy.named_units),
        settings=DoorSettings(cfg, SqlSettingReads(engine), SqlSettingRequests(engine), names_of),
        prices=DoorPrices(SqlPrices(engine), names_of),
        steps=SetUpSteps.from_config(cfg, engine, shared.managed, proofs, connections),
        portal_origin=cfg.api.public.portal_origin, live_changes=cfg.api.public.live_changes,
        relinks=SqlRelinks(engine), features=features, fresh_proof_seconds=ory.fresh_proof_seconds,
        people=wires["people"].door_people(engine, shared.managed, room_label=names),
        drafts=SqlDrafts(engine), cards_on=cfg.cards.enabled, apps=cfg.api.named_apps(),
        activity=_activity(cfg, engine, registration, access, thread_graph),
        offer_holders=SqlOfferHolders(engine), picks=SqlPicks(engine, registration),
        music=wires["music"].door(
            engine, member_units=access.member_units, clearances=own, names=names_of,
            blobs=shared.blobs, session=shared.session, run=searches.run),
        places=wires["location"].door_places(
            engine, positions=positions, member_units=access.member_units,
            bindings=shared.managed.bindings, current_circles=access.current_circles,
            clearances=own, location_unit=policy.location_unit),
        page_faults=page_faults, page_visits=cfg.obs.tracing.page_visits, uploads=uploads,
        issuer=issuer, url=cfg.api.public.url if issuer else None,
        issuer_url=(cfg.api.public.issuer_url or cfg.api.public.url) if issuer else None,
        gallery=door_gallery(cfg, engine, shared, policy, registration, screen, thread_graph,
                             functools.partial(_beside, cfg, database_url, owned=owned), names,
                             own),
        attachments=door_attachments(engine, shared, policy, screen, names, own),
        calls=wires["calls"].door(cfg, may_write=_may_send, session=shared.session),
        owned=tuple(owned), thread_graph=thread_graph,
    )


def _activity(
    cfg: Config, engine: AsyncEngine, registration: SqlItemRegistration, access: IdentityAccess,
    thread_graph: Callable[..., Any],
) -> Callable[[Any], DigitalActivity] | None:
    """What the running Nora recorded of people online: the door asks no platform itself."""
    names = activity_sources(cfg)
    return None if not names else lambda viewer: DigitalActivity(
        SqlActivityStore(engine, registration), access, thread_graph(viewer), names=names)


def _reached_at(cfg: Config) -> list[str]:
    """Each platform where a private message reaches Nora."""
    # One without a bridge drops every private message.
    return [name for name, platform in cfg.platforms
            if platform.enabled and platform.mode == "bridge"]


def _key(cfg: Config, name: str) -> str | None:
    if not name:
        return None
    value = cfg.credentials.get(name)
    if not value:
        raise PublicDoorError("an [identity.managed] key variable does not resolve")
    return value


async def may_speak(access: IdentityAccess, person: str, room: tuple[str, str]) -> bool:
    """Whether `person` may speak in a room now; raises when it cannot be told."""
    verdict = (await access.check(
        scope=Scope(ScopeKind.ROOM, room_scope_id(*room)), person_id=person,
        permit="speak")).verdict
    if verdict is Verdict.UNAVAILABLE:
        raise LookupError("room access unavailable")
    return verdict is Verdict.ALLOWED


def public_door(parts: DoorParts) -> web.Application:
    """The public door over `parts`: every person route, the sign-in steps, unavailable without
    `sign_in`, and the change stream, whose listener opens and closes with the door. It records
    a code's request and a portal message; a Nora on the same database sends and answers."""
    managed, access = parts.shared.managed, parts.shared.managed.access
    topology, authority, unit = managed.topology, managed.authority, parts.primary_unit
    viewer_access = functools.partial(viewer_scopes, topology=topology, authority=authority)
    line_files = LineFileReads(access=access, primary_unit=unit, rows=parts.transcript,
                               screen=parts.screen, blobs=parts.shared.blobs)
    gallery = None if parts.gallery is None else parts.gallery(viewer_access, line_files)
    attachments = parts.attachments and parts.attachments(line_files)
    label = parts.room_names
    own_room = functools.partial(primary_room, parts.policy)
    offers = OfferReads(
        graph=parts.thread_graph(viewer_access), bindings=managed.bindings,
        viewer_access=viewer_access, screen=parts.screen, holders=parts.offer_holders,
        room_label=label, primary_room=own_room, taken=parts.cards_on,
        may_speak=functools.partial(may_speak, access))
    routes = public_routes(
        bindings=managed.bindings, sessions=parts.sessions, documents=parts.documents,
        document_readers=parts.document_readers, topology=topology, authority=authority,
        room_label=label, server_label=label.server, primary_room=own_room,
        unit_label=parts.policy.unit_name,
        presence=parts.presence,
        presence_circles=parts.presence_circles,
        own_clearances=parts.own, past_days=parts.past_days,
        subject_claims=parts.claims.read, screen=parts.screen, exports=parts.exports,
        direct_access=access, primary_unit=unit, transcript=parts.transcript,
        owed_turns=parts.owed_turns, thread_graph=parts.thread_graph,
        statement_reads=parts.statement_reads,
        roster_services=parts.roster_services, music=parts.music, recognition=parts.recognition,
        gallery=gallery, attachments=attachments,
        recorded_health=parts.recorded_health, herself=parts.herself,
        installation=parts.installation, setup=parts.setup, people=parts.people,
        features=parts.features, settings=parts.settings, usage=parts.usage, prices=parts.prices,
        connections=parts.connections, steps=parts.steps,
        notifications=parts.notifications,
        links=parts.links, social=parts.social, proofs=parts.proofs, places=parts.places,
        issuer=parts.issuer, drafts=parts.drafts, offers=offers, calls=parts.calls,
        activity=ActivityReads(
            readings=parts.activity and parts.activity(viewer_access), whose=parts.own.whose,
            bindings=managed.bindings, screen=parts.screen),
    )
    operations = public_operations(
        documents=parts.documents, document_readers=parts.document_readers,
        topology=topology, authority=authority,
        memory_operations=parts.memory_operations, claims=parts.claims,
        thread_stops=parts.thread_stops, thread_graph=parts.thread_graph,
        bindings=managed.bindings, sessions=parts.sessions, statements=managed.statements,
        codes=parts.sign_in is not None, fresh_proof_seconds=parts.fresh_proof_seconds,
        portal_lines=parts.portal_lines,
        direct_access=access, primary_unit=unit,
        # Every Nora runs the turns of the portal rooms her policy makes, and it makes them
        # only with a primary unit: without one, a message is unavailable.
        portal_answered=True,
        transcript=parts.transcript, screen=parts.screen, music=parts.music,
        recognition=parts.recognition, people=parts.people, notifications=parts.notifications,
        links=parts.links, grants=GrantOperations(services=managed, sessions=parts.sessions),
        # policy.toml holds the rooms, so each of these is refused with that word.
        registry=RegistryOperations(services=managed, sessions=parts.sessions),
        registrations=RegisterOperations(services=managed, sessions=parts.sessions),
        social=parts.social, proofs=parts.proofs, places=parts.places,
        issuer=parts.issuer,
        sent_files=parts.uploads and parts.uploads.sent,
        drafts=parts.drafts, cards_on=parts.cards_on,
        offers=offers, picks=parts.picks, gallery=gallery,
        relinks=parts.relinks, features=parts.features,
        settings=parts.settings, prices=parts.prices, connections=parts.connections,
        steps=parts.steps,
    )
    blobs = public_blobs(bindings=managed.bindings, documents=parts.documents,
                         document_readers=parts.document_readers, topology=topology,
                         authority=authority, blobs=parts.shared.blobs, exports=parts.exports,
                         own_clearances=parts.own,
                         music=parts.music, uploads=parts.uploads, gallery=gallery,
                         card_pictures=CardPictureReads(
                             access=access, primary_unit=unit, rows=parts.transcript,
                             screen=parts.screen, blobs=parts.shared.blobs),
                         line_files=line_files, attachments=attachments)
    changes = live_changes(
        database_url=parts.database_url, topology=topology, authority=authority,
        # A stream's own checks have a time limit, and take turns among themselves.
        direct_access=access, primary_unit=unit,
        thread_graph=functools.partial(parts.thread_graph, waits=False),
        gallery=gallery, people=parts.people.audiences,
        music=parts.music and parts.music.audience, looked_at=parts.looked_at,
        places=parts.places and parts.places.audience,
    ) if parts.live_changes else None
    return build_public_door(
        routes=routes, metrics=parts.shared.metrics, bindings=managed.bindings,
        sessions=parts.sessions, sign_in=parts.sign_in,
        sign_in_unavailable=parts.sign_in is None, providers=parts.providers,
        proofs=parts.proofs, set_up=parts.set_up,
        line=None if parts.calls is None else parts.calls.route(),
        portal_origin=parts.portal_origin,
        operations=operations, blobs=blobs, changes=changes, identities=parts.identities,
        reports=(page_faults_route(parts.page_faults),
                 page_visits_route(enabled=parts.page_visits)),
        traces=PageTraces(portal_origin=parts.portal_origin, session_cookie=SESSION_COOKIE_NAME)
        if parts.page_visits else None,
        issuer=parts.issuer, issuer_url=parts.issuer_url, resource_url=parts.url, apps=parts.apps,
        in_a_unit=access.in_a_unit,
        app_sign_in=None if parts.issuer is None or not parts.issuer_url else app_sign_in(
            managed, parts.issuer, apps=parts.apps, issuer_url=parts.issuer_url,
            portal_origin=parts.portal_origin),
        statements=managed.statements,
        fresh_proof_seconds=None if parts.issuer is None else parts.fresh_proof_seconds,
    )
