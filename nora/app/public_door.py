"""Nora's public API door, put together from configuration and one database engine.

`open_door_parts` builds what the routes need, taking what a running Nora already holds when it is
handed in; `public_door` builds the door from those parts. Neither needs a bridge, a poller, a
channel or a model. The parts close only what they built: the engine and a handed-in part are not.
Whoever serves it, the running Nora or `nora public-door`, asks `door_settings` first.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import importlib
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import unquote

import aiohttp
import sqlalchemy as sa
from aiohttp import web

from nora.access import EmptyPersons
from nora.app.api import (
    build_public_door,
    live_changes,
    location_unit_for,
    public_blobs,
    public_operations,
    public_routes,
    recognition,
)
from nora.app.audience import RecordingCircles
from nora.app.bridge_obligations import enqueue_portal_turn
from nora.app.composition_recognition import recognition_erasers
from nora.app.composition_stores import build_doctrine, circle_observations
from nora.app.documents_service import room_label
from nora.app.door_share import FILE_READS, BoundedLines, Share, answer_unavailable
from nora.app.otp import OtpService
from nora.app.startup import StartupError
from nora.conversation import PortalLines, SqlOwedTurns, SqlPortalLines
from nora.domain.graph_stimuli import EmissionPolicy
from nora.domain.managed import ObservationFreshness
from nora.infra.blobs.cipher import BlobCipher
from nora.infra.ory import KratosClient, KratosPublicClient
from nora.infra.sql import SqlRecordStore
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.computer_exports import SqlComputerExportStore
from nora.infra.sql.documents import SqlDocumentStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.otp import SqlOtpStore
from nora.infra.sql.revisions import SqlRevisionStore
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.obs.metrics import Metrics
from nora.people import (
    AccountSessions,
    CodeSignIn,
    KratosSessionAuthority,
    KratosSessionOpener,
    RecognitionOperations,
    SqlStatementReads,
    managed_services,
)
from nora.web.v1.door import validate_portal_origin

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from nora.config import Config
    from nora.config_api import DoorServer, PublicDoorConfig
    from nora.doctrine.loader import DoctrineStore
    from nora.domain.ports import BlobStore
    from nora.people import ManagedServices
    from nora.persons import Persons
    from nora.policy import Policy

log = logging.getLogger("nora.app.public_door")

Close = Callable[[], Awaitable[None]]
#: The door's own Kratos connections at once: a caller who is not signed in is asked of Kratos,
#: so it waits here, never in her session.
KRATOS_CONNECTIONS = 8
#: Sign-in requests recorded at once; each reads her bindings and registry.
SIGN_IN_RECORDINGS = 4
_CLOSED = "nora_public_door_closed"
_MANAGED_URLS = ("kratos_admin_url", "kratos_public_url", "keto_read_url", "keto_write_url")


class PublicDoorError(Exception):
    """The door's parts cannot be built from this configuration; the message names the setting."""


def door_settings(cfg: Config, server: DoorServer) -> tuple[PublicDoorConfig, str]:
    """The `[api.public]` settings and the database URL when `server` is the one `served_by`
    names, or a refusal naming what is missing."""
    door = cfg.api.public
    if door.served_by != server:
        raise PublicDoorError(f'[api.public] served_by is "{door.served_by}"')
    if cfg.identity.backend != "managed":
        raise PublicDoorError('[identity] backend must be "managed"')
    if not door.portal_origin:
        raise PublicDoorError("[api.public] portal_origin is unset")
    try:
        validate_portal_origin(door.portal_origin)
    except ValueError as exc:
        raise PublicDoorError(f"[api.public] portal_origin: {exc}") from None
    for name in _MANAGED_URLS:
        if not getattr(cfg.identity.managed, name):
            raise PublicDoorError(f"[identity.managed] {name} is unset")
    database_url = cfg.credentials.get(cfg.store.database_url_env, "")
    if not database_url:
        raise PublicDoorError("the variable [store] database_url_env names is unset")
    return door, database_url


def door_engine(database_url: str, door: PublicDoorConfig) -> AsyncEngine:
    """The door's own small share of the database: `pool_size` connections and no more, each
    statement, and each wait for a connection, held to `statement_timeout_seconds`."""
    engine = create_sql_engine(
        database_url, pool_size=door.pool_size, pool_timeout=door.statement_timeout_seconds,
        session_settings={
            "statement_timeout": str(int(door.statement_timeout_seconds * 1000)),
            "application_name": "nora_public_door",
        },
    )

    def _closed() -> bool:
        return bool(engine.sync_engine.get_execution_options().get(_CLOSED))

    @sa.event.listens_for(engine.sync_engine, "do_connect")
    def _refused(*_args: object) -> None:
        if _closed():
            raise PublicDoorError("the public door is closed")

    @sa.event.listens_for(engine.sync_engine, "checkin")
    def _ended(_connection: object, record: Any) -> None:
        # One a handler still held when the door closed would stay open in the disposed pool.
        if _closed() and record is not None:
            record.invalidate()

    return engine


def refuse_connections(engine: AsyncEngine) -> None:
    """From now on `engine`, a door's own, opens no connection: a disposed engine would."""
    engine.update_execution_options(**{_CLOSED: True})


@dataclass(frozen=True)
class SharedParts:
    """What a running Nora holds and hands the door instead of a second copy: one grant store,
    alias snapshot, doctrine and blob store. `records`, her record store, writes a portal
    message with its turn as her intake does; `share` bounds what of hers the door uses."""

    managed: ManagedServices
    doctrine: DoctrineStore
    blobs: BlobStore | None
    metrics: Metrics
    records: SqlRecordStore | None = None
    share: Share | None = None


@dataclass(frozen=True)
class DoorParts:
    """Everything the public door's routes need, and the closing of what was built for them."""

    shared: SharedParts
    #: Her managed services as every route sees them: with a `share`, each call into them
    #: holds a permit while it runs.
    managed: ManagedServices
    policy: Policy
    sessions: KratosSessionAuthority
    kratos_public: KratosPublicClient
    kratos_admin: KratosClient
    #: Records a sign-in code's request; None leaves both sign-in steps unavailable.
    sign_in: CodeSignIn | None
    documents: SqlDocumentStore
    exports: SqlComputerExportStore
    claims: Any
    memory_operations: Any
    thread_graph: Callable[[Any], Any]
    presence: Any
    presence_circles: Callable[[], Awaitable[Mapping[str, frozenset[str]]]]
    screen: Callable[[str], str | None]
    transcript: SqlTranscriptHistory
    owed_turns: SqlOwedTurns
    statement_reads: SqlStatementReads
    #: Each roster sync service with the platforms it stands for.
    roster_services: Mapping[str, frozenset[str]]
    portal_lines: PortalLines
    recognition: RecognitionOperations
    #: Her media store as the door reads it: with a `share`, behind a gate of its own.
    blobs: BlobStore | None
    database_url: str
    portal_origin: str
    fresh_proof_seconds: float
    music: Any = None
    owned: tuple[Close, ...] = ()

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
            shared = await _own_shared(cfg, engine, policy, owned)
        # Kratos is asked for every caller, signed in or not: never through her session.
        session = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(limit=KRATOS_CONNECTIONS))
        owned.append(session.close)
        return _parts(cfg, engine, policy, database_url, shared, session, owned)
    except BaseException:
        with contextlib.suppress(Exception):  # each close failure is logged; the cause is raised
            await close_each(reversed(owned))
        raise


async def _own_shared(
    cfg: Config, engine: AsyncEngine, policy: Policy, owned: list[Close],
) -> SharedParts:
    session = aiohttp.ClientSession()
    owned.append(session.close)
    metrics = Metrics()
    try:
        managed = managed_services(
            managed=cfg.identity.managed, session=session, policy=policy, engine=engine,
            credentials=cfg.credentials, circle_observations=circle_observations(cfg),
            # The door serves positions through these circles, so it records them first.
            record_circles=RecordingCircles(SqlRevisionStore(engine), metrics=metrics),
            freshness=ObservationFreshness(
                max_age_ms=int(cfg.identity.onboarding.interval_seconds * 1000)),
            recognition_erasers=recognition_erasers(),
        )
    except ValueError:
        raise PublicDoorError(
            "an [identity.managed] key variable does not resolve") from None
    try:
        doctrine = build_doctrine(cfg, cfg.content_checks.enabled, metrics).doctrine_store
    except StartupError:
        raise PublicDoorError("[doctrine] dir holds doctrine that does not load") from None
    blobs = _blob_store(cfg, owned)
    return SharedParts(managed=managed, doctrine=doctrine, blobs=blobs, metrics=metrics)


def _codes(
    cfg: Config, engine: AsyncEngine, shared: SharedParts, managed: ManagedServices,
) -> OtpService | None:
    """Requests recorded on the door's engine under Nora's key and caps, for her to send."""
    otp = cfg.otp
    if not otp.enabled:
        return None
    secret = cfg.credentials.get(otp.secret_env, "").strip()
    if not secret:
        log.warning("public door: the sign-in steps are unavailable, [otp] secret_env is unset")
        return None
    return OtpService(
        # Managed identity resolves the account; the file roster is never asked.
        store=SqlOtpStore(engine), persons=cast("Persons", EmptyPersons()), adapters={},
        records=None,
        doctrine_store=shared.doctrine, canary=cfg.doctrine.canary, metrics=shared.metrics,
        secret=secret.encode(), ttl=timedelta(seconds=otp.ttl_seconds),
        max_attempts=otp.max_attempts, max_per_hour=otp.max_per_hour,
        max_per_day=otp.max_per_day, clock=lambda: datetime.now(UTC),
        bindings=managed.bindings, registry=managed.registry,
    )


def _blob_store(cfg: Config, owned: list[Close]) -> BlobStore | None:
    """The RustFS media store, or None, so files' bytes are unavailable; the door only reads."""
    media = cfg.media
    raw = cfg.credentials.get(media.encryption_key_env, "") if media.encryption_key_env else ""
    if not media.enabled or not raw:
        log.warning("public door: files' bytes unavailable, media custody has no key")
        return None
    try:
        cipher = BlobCipher.from_base64(raw)
    except ValueError:
        log.warning("public door: files' bytes unavailable, the media key is not a valid key")
        return None
    rustfs = media.rustfs
    if not rustfs.enabled:
        # A folder store's first read recovers files it finds set aside, which is a write.
        log.warning("public door: files' bytes unavailable, it reads them only from RustFS")
        return None
    access_key = cfg.credentials.get(rustfs.access_key_env, "")
    secret_key = cfg.credentials.get(rustfs.secret_key_env, "")
    if not rustfs.endpoint or not access_key or not secret_key:
        log.warning("public door: files' bytes unavailable, [media.rustfs] is not usable")
        return None
    import boto3

    from nora.infra.blobs.rustfs import RustfsBlobStore

    s3 = boto3.client("s3", endpoint_url=rustfs.endpoint, aws_access_key_id=access_key,
                      aws_secret_access_key=secret_key)

    async def _close() -> None:
        await asyncio.to_thread(s3.close)

    owned.append(_close)
    return RustfsBlobStore(s3_client=s3, bucket=rustfs.bucket, cipher=cipher)


def _parts(
    cfg: Config, engine: AsyncEngine, policy: Policy, database_url: str, shared: SharedParts,
    session: aiohttp.ClientSession, owned: list[Close],
) -> DoorParts:
    wires = {name: importlib.import_module(f"nora.{name}").wire
             for name in ("documents", "location", "memory", "music", "people")}
    share = shared.share
    # Every part below reaches her through this view alone, so a new one is gated untold.
    managed = shared.managed if share is None else share.gated(shared.managed)
    access = managed.access
    ory = cfg.identity.managed
    kratos_public = KratosPublicClient(session, ory.kratos_public_url,
                                       timeout_seconds=ory.timeout_seconds)
    kratos_admin = KratosClient(session, ory.kratos_admin_url,
                                timeout_seconds=ory.timeout_seconds,
                                api_key=_key(cfg, ory.kratos_admin_key_env))
    codes = _codes(cfg, engine, shared, managed)
    sign_in = None if codes is None else CodeSignIn(
        codes=codes, opener=KratosSessionOpener(public=kratos_public, admin=kratos_admin),
        account_sessions=AccountSessions(managed.bindings, managed.registry),
        max_in_flight=SIGN_IN_RECORDINGS)
    if sign_in is not None:
        owned.append(sign_in.close)
    wait = cfg.api.public.statement_timeout_seconds
    # Its reads run on her S3 client and threads, so the other reads' permits are not theirs.
    files = shared.blobs if share is None or shared.blobs is None else Share(
        permits=FILE_READS, wait_seconds=wait).until_ended(shared.blobs)
    lines = SqlPortalLines(
        records=shared.records if shared.records is not None else SqlRecordStore(engine),
        owe_turn=functools.partial(enqueue_portal_turn, store=SqlBridgeStore(engine)))
    registration = SqlItemRegistration(
        RegistrationScope(policy, None, access=access),
        RuntimeRevisions(cfg.model_dump(), policy, None),
        emission=EmissionPolicy(cfg.cognition.wake.emission),
    )
    lineage = wires["people"].lineage(policy, cfg, access.persons_view(), access=access).lineage
    memory = wires["memory"]
    doctrine = shared.doctrine
    return DoorParts(
        shared=shared, managed=managed, policy=policy,
        sessions=KratosSessionAuthority(public=kratos_public, admin=kratos_admin),
        kratos_public=kratos_public, kratos_admin=kratos_admin, sign_in=sign_in,
        documents=SqlDocumentStore(engine),
        exports=SqlComputerExportStore(engine),
        claims=memory.subject_claims(engine, access=access),
        memory_operations=memory.memory_intake(engine, registration,
                                               timezone=cfg.cognition.timezone),
        thread_graph=lambda viewer: memory.graph_query_engine(
            engine, access, lineage, viewer_access=viewer),
        presence=wires["location"].positions_store(cfg, engine, shared.metrics, access),
        presence_circles=access.current_circles,
        screen=wires["documents"].context_screen(
            content_checks=cfg.content_checks.enabled, doctrine_store=lambda: doctrine,
            canary=cfg.doctrine.canary),
        transcript=SqlTranscriptHistory(engine),
        owed_turns=SqlOwedTurns(engine),
        statement_reads=SqlStatementReads(engine),
        roster_services={
            name: service.sources for name, service in cfg.identity.provisioning.items()},
        # Without her record store a message is never recorded here: the read-back's two reads
        # use the engine alone, so the store gets nothing the audit store's writes need. With it,
        # a message waits on her room's lock, so few are written at once.
        portal_lines=lines if share is None else BoundedLines(lines, share=share,
                                                              wait_seconds=wait),
        recognition=recognition(
            engine=engine, bindings=managed.bindings,
            running=cfg.media.recognition.enabled),
        blobs=files,
        database_url=database_url,
        portal_origin=cfg.api.public.portal_origin,
        fresh_proof_seconds=ory.fresh_proof_seconds,
        music=wires["music"].door(
            engine, member_units=access.member_units,
            names=wires["music"].person_names(managed.bindings.person),
            # A track search is the door's own request, never one of hers.
            blobs=files, session=session),
        owned=tuple(owned),
    )


def primary_unit(policy: Policy) -> str | None:
    """The policy's primary unit as the routes name it, read at each call."""
    address = policy.registry.primary_unit()
    return None if address is None else unquote(address.key)


def _key(cfg: Config, name: str) -> str | None:
    if not name:
        return None
    value = cfg.credentials.get(name)
    if not value:
        raise PublicDoorError("an [identity.managed] key variable does not resolve")
    return value


def public_door(parts: DoorParts, *, portal_answered: bool = False) -> web.Application:
    """The public door over `parts`: every person route, the sign-in steps, a portal message
    (unavailable unless `portal_answered`) and the change stream, each reaching her through
    `parts.managed` alone."""
    managed, access = parts.managed, parts.managed.access
    topology, authority = managed.topology, managed.authority
    # Over the policy alone: a method of the parts would hand every route all of them.
    unit = functools.partial(primary_unit, parts.policy)
    routes = public_routes(
        bindings=managed.bindings, sessions=parts.sessions, documents=parts.documents,
        topology=topology, authority=authority,
        room_label=functools.partial(room_label, parts.policy), presence=parts.presence,
        presence_circles=parts.presence_circles,
        location_unit=functools.partial(location_unit_for, parts.policy),
        subject_claims=parts.claims.read, screen=parts.screen, exports=parts.exports,
        direct_access=access, primary_unit=unit, transcript=parts.transcript,
        owed_turns=parts.owed_turns, thread_graph=parts.thread_graph,
        statement_reads=parts.statement_reads, statements=managed.statements,
        roster_services=parts.roster_services, music=parts.music, recognition=parts.recognition,
    )
    operations = public_operations(
        documents=parts.documents, topology=topology, authority=authority,
        memory_operations=parts.memory_operations, claims=parts.claims,
        bindings=managed.bindings, sessions=parts.sessions,
        fresh_proof_seconds=parts.fresh_proof_seconds, portal_lines=parts.portal_lines,
        direct_access=access, primary_unit=unit, portal_answered=portal_answered,
        transcript=parts.transcript, screen=parts.screen, music=parts.music,
        recognition=parts.recognition,
    )
    blobs = public_blobs(bindings=managed.bindings, documents=parts.documents, topology=topology,
                         authority=authority, blobs=parts.blobs, exports=parts.exports,
                         music=parts.music)
    changes = live_changes(database_url=parts.database_url, topology=topology,
                           authority=authority, direct_access=access, primary_unit=unit,
                           thread_graph=parts.thread_graph,
                           music=parts.music and parts.music.audience)
    app = build_public_door(
        routes=routes, metrics=parts.shared.metrics, bindings=managed.bindings,
        sessions=parts.sessions, sign_in=parts.sign_in,
        sign_in_unavailable=parts.sign_in is None, portal_origin=parts.portal_origin,
        operations=operations, blobs=blobs, changes=changes,
    )
    # A call that got no permit in time ends its request as unavailable, holding nothing of hers.
    app.middlewares.append(answer_unavailable)
    return app
