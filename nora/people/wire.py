from __future__ import annotations

import functools
import hmac
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from aiohttp import ClientSession
    from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

    from nora.config.identity import ManagedOryConfig
    from nora.domain.authentication import App
    from nora.domain.changes import ChangeAudience
    from nora.domain.managed import ObservationFreshness, Outcome
    from nora.domain.managed_ports import (
        BindingStore,
        LinkChallengeDelivery,
        StatementReads,
        TopologySource,
    )
    from nora.domain.management import Scope
    from nora.infra.ory import HydraClient, KratosClient, OrySession
    from nora.people.app.app_sign_in import AppSignIn
    from nora.people.app.asked_about import AskedAboutPeople
    from nora.people.app.holder_link import HolderLinkService
    from nora.people.app.link_notices import LinkNoticeDelivery, LinkNotices
    from nora.people.app.managed import ManagedServices
    from nora.people.app.managed_authority import AuthorityService
    from nora.people.app.management_reads import RoomLabel
    from nora.people.app.own_look import LookOperations
    from nora.people.app.people_in_reach import PeopleInReach
    from nora.people.app.portal_links import PortalLinks
    from nora.people.app.proofs import OwnProofs
    from nora.people.app.provider_sign_in import ProviderSignIn
    from nora.people.app.set_up import SetUp
    from nora.people.app.social_choice import SocialChoiceOperations
    from nora.people.domain.member_lists import MemberListReads
    from nora.people.domain.proofs import ProofAuthority
    from nora.people.domain.recognition import LearnedErasure
    from nora.people.domain.sessions import (
        Issuer,
        SessionAuthority,
        SessionOpener,
        SessionsEnded,
    )
    from nora.policy import Policy
    from nora.web.v1 import CollectionRoute

from nora.agent.lineage import LineagePolicy
from nora.agent.whereis import circles_from_persons
from nora.domain.changes import ChangeFeed
from nora.domain.live import LiveMapping, LiveSequence
from nora.domain.ports import SteamPresenceProvider
from nora.domain.presence_circles import CircleObservations, CircleRecord
from nora.people.adapters.tools import build as _build

"""Compose this area's tool adapters from shared dependencies."""


def room_management(services, *, rosters=None):
    """Build one invocation for command and tool on either backend because invoke handles file-mode
    denial."""
    from nora.people.app.room_invocation import RoomManagement

    return RoomManagement(services, rosters=dict(rosters or {}))


def tool_specs(deps):
    return _build(deps)


log = logging.getLogger("nora.app.composition")

#: Enough that a crowd with invented codes keeps nobody out while Telegram is slow.
_TELEGRAM_CONNECTIONS = 64


@dataclass(frozen=True)
class UnitRoomsWiring:
    unit_rooms: Any


def unit_rooms(allowlist) -> UnitRoomsWiring:
    # Share one Standing reader over canonical stores across tag, fire and cognition to avoid
    # duplicate state.
    unit_rooms = LiveMapping(
        lambda: {
            unit: [(c.platform, c.primary_id) for c in allowlist.rooms() if c.unit == unit]
            for unit in {c.unit for c in allowlist.rooms() if c.unit}
        }
    )
    return UnitRoomsWiring(unit_rooms=unit_rooms)


@dataclass(frozen=True)
class SteamWiring:
    steam_client: Any


def steam(cfg) -> SteamWiring:
    # Steam activity requires enablement and the configured key. Without either there is no
    # provider.
    steam_client: SteamPresenceProvider | None = None
    if cfg.online.enabled:
        steam_key = cfg.credentials.get(cfg.online.api_key_env, "")
        if steam_key:
            from nora.infra.steam import SteamPresenceClient

            steam_client = SteamPresenceClient(
                api_key=steam_key,
                base_url=cfg.online.base_url,
                timeout_seconds=cfg.online.timeout_seconds,
            )
        else:
            log.warning(
                "online enabled but the variable [online] api_key_env names is unset — "
                "activity_read's Steam arms stay unavailable",
            )
    return SteamWiring(steam_client=steam_client)


@dataclass(frozen=True)
class LineageWiring:
    lineage: Any


def lineage(allowlist, cfg, persons, access=None) -> LineageWiring:
    # LINEAGE: the ONE value that says who each room of the policy is, held by the fire path
    # below. The tag path's assembler builds the
    # same value from the same three inputs (`build_assembler`).
    lineage = LineagePolicy.from_policy(
        allowlist, circles=LiveSequence(lambda: circles_from_persons(persons)),
        mode=cfg.lineage.mode, content_checks=cfg.content_checks.enabled, access=access)
    return LineageWiring(lineage=lineage)


# Access managed identity only through nora.people.
def file_services(persons, policy):
    """The `file` backend's services over the loaded Persons/Policy —
    reads answer, every managed mutator refuses (`denied`)."""
    from nora.access import IdentityAccess
    from nora.people.adapters.file_backend import (
        FileBindingStore,
        FileGrantStore,
        FileIdentityRegistry,
        FileLinkRequests,
        FileStatementRecord,
        FileTopologySource,
    )
    from nora.people.app.managed import ManagedServices

    return ManagedServices(
        bindings=FileBindingStore(persons),
        statements=FileStatementRecord(policy),
        grants=FileGrantStore(policy),
        topology=FileTopologySource(policy),
        registry=FileIdentityRegistry(),
        links=FileLinkRequests(),
        # File mode IS the selected backend, so the read surface keeps the
        # loaded snapshots for the descriptive reads only file data holds.
        access=IdentityAccess.for_files(persons, policy),
    )


async def ory_session(managed: ManagedOryConfig, session: ClientSession) -> OrySession:
    """What Ory's clients call with: `session`, or with a `region` one that signs each call as this
    process's role. `OrySignInError` names the setting when AWS gives it no sign-in."""
    if not managed.region:
        return session
    from nora.infra.aws import AwsSignInError, role_signer
    from nora.infra.ory import OrySignInError, SignedSession

    try:
        return SignedSession(session, await role_signer(managed.region, "execute-api"))
    except AwsSignInError as exc:
        raise OrySignInError(
            f'[identity.managed] region "{managed.region}" cannot be used: {exc}') from None


def issuer(managed: ManagedOryConfig, session: OrySession) -> HydraClient | None:
    """The issuer of client sign-ins, or None while `hydra_admin_url` is unset."""
    from nora.infra.ory import HydraClient

    if not managed.hydra_admin_url:
        return None
    return HydraClient(session, managed.hydra_admin_url, timeout_seconds=managed.timeout_seconds)


def sign_in_routes(
    *, bindings: BindingStore, sessions: SessionAuthority, issuer: Issuer | None,
) -> tuple[CollectionRoute[Any], ...]:
    """What the asking person is signed in with: their sessions and their client sign-ins."""
    from nora.people.adapters.client_sign_ins_api import client_sign_ins_route
    from nora.people.adapters.sessions_api import sessions_route

    return (sessions_route(bindings=bindings, sessions=sessions, issuer=issuer),
            client_sign_ins_route(bindings=bindings, sessions=sessions, issuer=issuer))


def app_sign_in(
    services: ManagedServices, issuer: Issuer, *, apps: Sequence[App], issuer_url: str,
    portal_origin: str,
) -> AppSignIn:
    """Signing in to an app that Discord shows, through the issuer's own public address: the door
    reaches it as the app's server does."""
    from nora.infra.ory import hydra_walk
    from nora.people.adapters.discord_note import read_discord_note
    from nora.people.app.app_sign_in import AppSignIn
    from nora.people.app.authentication import AccountSessions

    return AppSignIn(
        apps=apps, read_note=read_discord_note, issuer=issuer, bindings=services.bindings,
        accounts=AccountSessions(services.bindings),
        open_walk=functools.partial(
            hydra_walk, issuer_url=issuer_url, portal_origin=portal_origin),
        in_a_unit=services.access.in_a_unit)


def _ory_key(credentials: Mapping[str, str], name: str) -> str | None:
    if not name:
        return None
    value = credentials.get(name)
    if not value:
        raise ValueError("configured Ory credential is unavailable")
    return value


def _kratos_admin(
    managed: ManagedOryConfig, session: OrySession, credentials: Mapping[str, str],
) -> KratosClient:
    from nora.infra.ory import KratosClient

    return KratosClient(
        session=session, admin_url=managed.kratos_admin_url,
        timeout_seconds=managed.timeout_seconds,
        api_key=_ory_key(credentials, managed.kratos_admin_key_env))


async def take_facts_from_sign_in(
    services: ManagedServices, *, managed: ManagedOryConfig, session: OrySession,
    engine: AsyncEngine, credentials: Mapping[str, str],
) -> Outcome:
    """Bring what only the sign-in service held of people into Nora's record, before she reads it
    there. Where nothing is left to bring it asks that service nothing."""
    from nora.people.adapters.managed_handoff import KratosAdmission
    from nora.people.adapters.person_facts import SqlChoiceRecord
    from nora.people.app.person_facts import take_person_facts

    return await take_person_facts(
        services.bindings, SqlChoiceRecord(engine),
        KratosAdmission(_kratos_admin(managed, session, credentials)))


def managed_services(
    *, managed: ManagedOryConfig, session: OrySession, policy: Policy,
    engine: AsyncEngine, credentials: Mapping[str, str],
    freshness: ObservationFreshness | None = None,
    circle_observations: CircleObservations | None = None,
    record_circles: CircleRecord | None = None,
    recognition_erasers: Sequence[LearnedErasure] = (),
    lock_engine: AsyncEngine | None = None, sessions_ended: SessionsEnded | None = None,
    keeps_rooms: bool = False, apps: Sequence[str] = (),
) -> ManagedServices:
    """Build PostgreSQL, Keto and Kratos services over `ory_session` and private credentials.
    Leaving a unit, or a link to an id that is off, erases what `recognition_erasers` learned. A
    small `engine` needs a `lock_engine` of four connections. What `apps` were told ends here."""
    # Only the running Nora `keeps_rooms`: any other process leaves her what needs every room.
    # Policy keeps topology because Nora owns configuration.
    from nora._member_lists import on_any_list
    from nora.infra.ory import KetoClient
    from nora.infra.sql.account_links import SqlLinkRequests
    from nora.infra.sql.managed_identity import SqlBindingStore
    from nora.infra.sql.statement_record import SqlStatementRecord
    from nora.people.adapters.client_sign_in_endings import (
        client_sign_ins_ended,
        membership_ended,
    )
    from nora.people.adapters.file_backend import FileTopologySource
    from nora.people.adapters.keto_grant_store import KetoGrantStore
    from nora.people.adapters.kratos_registry import KratosIdentityRegistry
    from nora.people.adapters.member_lists import SqlMemberLists
    from nora.people.adapters.recognition_choice import SqlRecognitionChoice
    from nora.people.adapters.recognition_leave import LeaveUnitErasure, LinkErasure
    from nora.people.adapters.record_grant_store import RecordGrantStore
    from nora.people.app.client_sign_in_cleanup import ClientSignInCleanup
    from nora.people.app.managed import ManagedServices

    keto_client = KetoClient(
        session=session,
        read_url=managed.keto_read_url,
        write_url=managed.keto_write_url,
        timeout_seconds=managed.timeout_seconds,
        api_key=_ory_key(credentials, managed.keto_key_env),
    )
    kratos_client = _kratos_admin(managed, session, credentials)
    topology = FileTopologySource(policy, keeps_rooms=keeps_rooms)
    hydra = issuer(managed, session)
    erasure = LeaveUnitErasure(topology, recognition_erasers)

    async def left(conn: AsyncConnection, person_id: str, scope: Scope) -> None:
        await erasure(conn, person_id, scope)
        if hydra is not None:
            await membership_ended(conn, person_id)

    bindings = SqlBindingStore(
        engine=engine, membership_left=left,
        linked=LinkErasure(SqlRecognitionChoice(engine), recognition_erasers),
        sign_ins_ended=None if hydra is None else client_sign_ins_ended,
        lock_engine=lock_engine, before_change=topology.refresh,
    )
    return ManagedServices(
        bindings=bindings,
        statements=SqlStatementRecord(engine=engine),
        # Keto is kept as the statements stand, for the release before this one. Nothing asks it.
        grants=RecordGrantStore(engine, publishes_to=KetoGrantStore(keto_client)),
        topology=topology,
        registry=KratosIdentityRegistry(kratos_client, sessions_ended=sessions_ended),
        proofs=_proof_authority(managed, session, kratos_client,
                                admin_key=kratos_client.api_key),
        links=SqlLinkRequests(engine=engine),
        freshness=freshness, circle_observations=circle_observations,
        record_circles=record_circles, member_lists=SqlMemberLists(engine),
        client_sign_ins=None if hydra is None else ClientSignInCleanup(
            bindings, hydra, apps=apps,
            in_a_unit=functools.partial(on_any_list, bindings, topology)),
    )


@dataclass(frozen=True)
class DoorPeople:
    """What the public door serves of people who see each other: whom somebody may see, how
    each is drawn, and who is told of a change in `management`, by feed."""

    reach: PeopleInReach
    looks: LookOperations
    audiences: Mapping[ChangeFeed, ChangeAudience]
    member_lists: MemberListReads | None = None


def door_people(
    engine: AsyncEngine, services: ManagedServices, *, room_label: RoomLabel,
) -> DoorPeople:
    """Built over the door's own engine, so no read waits for a running Nora."""
    from nora.people.adapters.member_lists import SqlMemberLists
    from nora.people.adapters.people_in_reach import SqlPeopleInReach
    from nora.people.app.change_audiences import (
        ManagedChangeAudience,
        OwnChangeAudience,
        PeopleChangeAudience,
    )
    from nora.people.app.own_look import LookOperations
    from nora.people.app.people_in_reach import PeopleInReach

    store = SqlPeopleInReach(engine)
    reach = PeopleInReach(
        topology=services.topology, authority=services.authority, reads=store,
        room_label=room_label)
    return DoorPeople(reach, LookOperations(store), {
        ChangeFeed.PEOPLE: PeopleChangeAudience(reach),
        ChangeFeed.OWN: OwnChangeAudience(),
        ChangeFeed.MANAGED: ManagedChangeAudience(
            topology=services.topology, authority=services.authority),
    }, SqlMemberLists(engine))


def asked_about(
    reach: PeopleInReach, *, primary_unit: Callable[[], str | None],
    screen: Callable[[str], str | None],
) -> AskedAboutPeople:
    from nora.people.app.asked_about import AskedAboutPeople

    return AskedAboutPeople(reach=reach, primary_unit=primary_unit, screen=screen)


def portal_links(
    services: ManagedServices, sessions: SessionAuthority, *, code_key: bytes = b"",
    engine: AsyncEngine | None = None, reach: Sequence[str] = (),
) -> PortalLinks:
    """A signed-in person's links, over the same link service that the private chat uses. A
    link code is made from `code_key`. `reach`: the platforms Nora is written to on in
    private."""
    from nora.people.app.portal_links import PortalLinks

    return PortalLinks(
        bindings=services.bindings, sessions=sessions, links=services.links,
        publication=services.publication, service=holder_links(
            services, code_key=code_key, engine=engine),
        reach=reach)


def link_notices(
    services: ManagedServices, delivery: LinkNoticeDelivery,
    holder: HolderLinkService | None = None,
) -> LinkNotices:
    """What Nora owes the holders of a link in private, for the process that holds their
    accounts' platforms; with `holder` also what a claimed first account leaves to be told."""
    from nora.people.app.link_notices import LinkNotices

    return LinkNotices(
        services.bindings, services.links, delivery,
        first=None if holder is None else holder.first,
        managers=services.publication.every_manager)


def _proof_authority(
    managed: ManagedOryConfig, session: OrySession, admin: KratosClient, *,
    admin_key: str | None,
) -> ProofAuthority:
    """Kratos as the holder of people's passkeys and second factors."""
    from nora.infra.ory import KratosProofClient, KratosPublicClient
    from nora.people.adapters.kratos_proofs import KratosProofAuthority
    from nora.people.adapters.kratos_sessions import KratosSessionAuthority, KratosSessionOpener

    public = KratosPublicClient(session, managed.kratos_public_url,
                                timeout_seconds=managed.timeout_seconds)
    return KratosProofAuthority(
        client=KratosProofClient(
            session, managed.kratos_public_url, managed.kratos_admin_url,
            timeout_seconds=managed.timeout_seconds, api_key=admin_key),
        sessions=KratosSessionAuthority(public=public, admin=admin),
        opener=KratosSessionOpener(public=public, admin=admin))


def holder_links(
    services: ManagedServices,
    *,
    signal_delivery: LinkChallengeDelivery | None = None,
    code_key: bytes = b"",
    engine: AsyncEngine | None = None,
) -> HolderLinkService:
    """Share one managed graph for requests, private views, decisions and exact unlink. Without
    Signal delivery, challenges remain visible only through the holder's own authenticated view.
    A first account is claimed only where `engine` tells who turned recognition off."""
    from nora.memory import talked_privately
    from nora.people.adapters.recognition_choice import SqlRecognitionChoice
    from nora.people.app.first_account import FirstAccountChecks
    from nora.people.app.holder_link import HolderLinkService

    async def said_no(person_id: str) -> bool:
        ids = await services.bindings.identity_ids(person_id)
        if not ids or engine is None:
            raise RuntimeError("the person's ids cannot be read")
        choices = await SqlRecognitionChoice(engine).choices(ids)
        return any(choice.state == "off" for choice in choices) or (
            await services.access.social_off(person_id))

    return HolderLinkService(
        services.bindings,
        services.links,
        services.publication,
        services.registration,
        signal_delivery=signal_delivery,
        code_key=code_key,
        first_accounts=None if engine is None else FirstAccountChecks(
            services.statements, said_no, functools.partial(talked_privately, engine)),
    )


def own_choices(services: ManagedServices) -> SocialChoiceOperations:
    """The holder's own choice about their social accounts being read."""
    from nora.people.app.social_choice import SocialChoiceOperations

    return SocialChoiceOperations(
        bindings=services.bindings, social_off=services.access.social_off)


def own_proofs(
    services: ManagedServices, *, cfg: Any, sessions: SessionAuthority, codes: bool,
    engine: AsyncEngine | None = None,
) -> OwnProofs:
    """A person's own passkeys and second factor, held by this configuration's Kratos. `codes`
    is whether the door can take a sign-in code's request; open pages hear through `engine`."""
    from nora.infra.sql.changes import publish_alone
    from nora.people.app.fresh_proof import FreshProof
    from nora.people.app.proofs import OwnProofs

    if services.proofs is None:
        raise ValueError("a person's proofs need the service that holds them")
    fresh_proof = FreshProof(
        bindings=services.bindings, sessions=sessions, statements=services.statements,
        window=timedelta(seconds=cfg.identity.managed.fresh_proof_seconds), codes=codes)
    return OwnProofs(
        bindings=services.bindings, statements=services.statements,
        proofs=services.proofs, sessions=sessions,
        fresh_proof=fresh_proof, portal_origin=cfg.api.public.portal_origin,
        tell=None if engine is None else functools.partial(publish_alone, engine),
        providers=tuple(sorted(offered_providers(cfg))),
    )


def set_up(
    services: ManagedServices, *, cfg: Any, engine: AsyncEngine, opener: SessionOpener,
) -> SetUp:
    """How the first person comes in, while nobody looks after this Nora."""
    from nora.infra.sql.set_up_links import SqlSetUpLinks
    from nora.people.app.set_up import SetUp

    if services.proofs is None:
        raise ValueError("the first person's passkey needs the service that holds them")
    return SetUp(
        links=SqlSetUpLinks(engine), bindings=services.bindings, registry=services.registry,
        proofs=services.proofs, opener=opener, authority=services.authority,
        topology=services.topology, portal_origin=cfg.api.public.portal_origin,
        name=cfg.doctrine.display_name)


def manage_people_routes(
    *, topology: TopologySource, authority: AuthorityService, reads: StatementReads,
    sessions: SessionAuthority, services: Mapping[str, frozenset[str]] | None,
    member_lists: MemberListReads | None = None,
) -> list[CollectionRoute[Any]]:
    """Who is within a resource somebody manages, and what changed in who holds it."""
    from nora.people.adapters.management_people_api import access_changes_route, people_route

    return [
        people_route(topology=topology, authority=authority, reads=reads, sessions=sessions,
                     services=services, member_lists=member_lists),
        access_changes_route(topology=topology, authority=authority, reads=reads,
                             services=services),
    ]


async def provider_accounts(
    services: ManagedServices, *, cfg: Any, session: ClientSession,
) -> ProviderSignIn:
    """The same, for a process without a door: it only keeps Kratos's accounts Nora's."""
    from nora.infra.ory import KratosClient, KratosPublicClient
    from nora.people.adapters.kratos_sessions import KratosSessionAuthority, KratosSessionOpener

    ory = cfg.identity.managed
    signed = await ory_session(ory, session)
    admin_key = cfg.credentials[ory.kratos_admin_key_env] if ory.kratos_admin_key_env else None
    public = KratosPublicClient(signed, ory.kratos_public_url, timeout_seconds=ory.timeout_seconds)
    admin = KratosClient(signed, ory.kratos_admin_url, timeout_seconds=ory.timeout_seconds,
                         api_key=admin_key)
    return provider_sign_in(
        services, cfg=cfg, session=signed, admin_key=admin_key,
        sessions=KratosSessionAuthority(public=public, admin=admin),
        opener=KratosSessionOpener(public=public, admin=admin))


def provider_sign_in(
    services: ManagedServices, *, cfg: Any, session: OrySession, sessions: SessionAuthority,
    opener: SessionOpener, admin_key: str | None, telegram: ClientSession | None = None,
) -> ProviderSignIn:
    """Signing in at the platforms this configuration names, through its Kratos. Telegram is
    asked over `telegram`, a session of its own, and nobody signs in there without one."""
    from nora.infra.ory import KratosProviderClient
    from nora.infra.telegram_sign_in import TelegramSignIn
    from nora.people.app.account_sign_in import AccountSignIn
    from nora.people.app.authentication import AccountSessions
    from nora.people.app.provider_sign_in import ProviderSignIn
    from nora.people.domain.provider_sign_in import CALLBACK_PATH, PROVIDER_METHODS

    ory, offered = cfg.identity.managed, offered_providers(cfg)
    accounts = AccountSessions(services.bindings)
    asked: dict[str, AccountSignIn] = {}
    if telegram is not None and "telegram" in offered:
        client_id, secret = _telegram_client(cfg)
        asked["telegram"] = AccountSignIn(
            provider=TelegramSignIn(
                telegram, client_id=client_id, client_secret=secret,
                redirect_url=cfg.api.public.portal_origin + CALLBACK_PATH,
                timeout_seconds=ory.timeout_seconds),
            method="telegram_oidc", bindings=services.bindings, opener=opener,
            account_sessions=accounts,
            # The same in every copy of the door, and after a restart.
            key=hmac.digest(secret.encode(), b"nora: sign-in at telegram", "sha256"))
    return ProviderSignIn(
        providers=sorted(offered & PROVIDER_METHODS.keys()), asked=asked,
        sessions=sessions, opener=opener,
        authority=KratosProviderClient(
            session, ory.kratos_public_url, ory.kratos_admin_url,
            timeout_seconds=ory.timeout_seconds, api_key=admin_key),
        account_sessions=accounts,
        bindings=services.bindings, portal_origin=cfg.api.public.portal_origin)


def telegram_session(cfg: Any) -> ClientSession | None:
    """The connections on which the door asks Telegram who signed in, so that a Telegram that
    does not answer takes none of Ory's. None where nobody can sign in there; the caller closes it.
    """
    import aiohttp

    ory = cfg.identity.managed
    if "telegram" not in ory.sign_in_providers:
        return None
    if "telegram" not in offered_providers(cfg):
        log.warning("nobody can sign in at telegram: %s or %s is unset",
                    ory.telegram_client_id_env, ory.telegram_client_secret_env)
        return None
    return aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=_TELEGRAM_CONNECTIONS),
                                 cookie_jar=aiohttp.DummyCookieJar())


def _telegram_client(cfg: Any) -> tuple[str, str]:
    ory = cfg.identity.managed
    return (cfg.credentials.get(ory.telegram_client_id_env, "").strip(),
            cfg.credentials.get(ory.telegram_client_secret_env, "").strip())


def offered_providers(cfg: Any) -> frozenset[str]:
    """The platforms whose own sign-in this configuration sets up: one is nothing without the
    client that the door itself must hold."""
    named = frozenset(cfg.identity.managed.sign_in_providers)
    return named if "telegram" not in named or all(_telegram_client(cfg)) else named - {"telegram"}
