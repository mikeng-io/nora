"""Nora behind a gateway that lets in only signed calls, in front of the real pinned Kratos and
Keto: the public door on its settings alone, signing in at Discord, every page of a long answer,
and each start without a role. The gateway is a stand-in; nothing here speaks to AWS."""

from __future__ import annotations

import socket
import ssl
import uuid
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import aiohttp.connector
import pytest

import nora.infra.ory.keto as keto
from nora.analytics.composition import AnalyticsStartupError, open_rollup
from nora.app.composition_notifications import device_loops
from nora.app.composition_stores import managed_identity
from nora.app.public_door_process import PublicDoorProcess, PublicDoorStartupError
from nora.app.startup import StartupError
from nora.config_identity import ManagedOryConfig
from nora.conversation import SqlNotifiedDevices
from nora.domain.managed import OutcomeStatus
from nora.infra.ory import KetoClient, KratosClient, KratosProviderClient, RelationTuple
from nora.infra.push_keys import new_key_pair
from nora.infra.sql.engine import create_sql_engine
from nora.obs.metrics import Metrics
from nora.policy import load_policy
from nora.presence.composition import PresenceStartupError, open_collector
from tests.builders import override_config
from tests.infra.signed_gateway import Gateway, listening, passed_on, signed_calls
from tests.integration.provider_stand_in import provider_certificate
from tests.integration.public_door_world import door_config, door_world, ory
from tests.integration.test_device_notices_ory import ADDRESS, _add
from tests.integration.test_provider_sign_in_ory import (
    _Kratos,
    _served,
    _World,
    kratos,
    test_a_stranger_makes_way_for_the_person_nora_admits_with_that_account,
    test_an_account_nora_holds_signs_its_person_in_and_is_recorded,
    test_an_answer_counts_once_and_only_in_the_browser_that_asked,
    test_an_unknown_account_and_a_suspended_person_are_refused_alike,
    test_providing_keeps_other_credentials_and_reads_every_page,
)
from tests.integration.test_schema_at_start import Process, _managed, process
from tests.unit.s3_wire import REGION, made_up_role

pytestmark = pytest.mark.integration

__all__ = [
    "kratos", "ory", "process",
    # Signing in at Discord again, now with the gateway between Nora and Kratos.
    "test_a_stranger_makes_way_for_the_person_nora_admits_with_that_account",
    "test_an_account_nora_holds_signs_its_person_in_and_is_recorded",
    "test_an_answer_counts_once_and_only_in_the_browser_that_asked",
    "test_an_unknown_account_and_a_suspended_person_are_refused_alike",
    "test_providing_keeps_other_credentials_and_reads_every_page",
]

HOST = f"made0up.execute-api.{REGION}.amazonaws.com"
SETTINGS = ManagedOryConfig(
    region=REGION, kratos_admin_url=f"https://{HOST}/kratos-admin",
    kratos_public_url=f"https://{HOST}/kratos-public", keto_read_url=f"https://{HOST}/keto-read",
    keto_write_url=f"https://{HOST}/keto-write")


@pytest.fixture
async def world(kratos: _Kratos, monkeypatch, tmp_path) -> AsyncIterator[_World]:
    """The sign-in journeys' own world, whose client of Kratos goes through the gateway."""
    doors = {"kratos-public": kratos.public_url, "kratos-admin": kratos.admin_url}
    async with _served(kratos) as made, signed_calls(
            monkeypatch, tmp_path, made.http, passed_on(made.http, doors)) as signed:
        made.client = KratosProviderClient(
            signed.calls, f"{signed.base}/kratos-public", f"{signed.base}/kratos-admin")
        made.sign_in._authority = made.client
        yield made
        assert signed.gateway.refused == [] and signed.gateway.let_in


@pytest.fixture
async def region_gateway(monkeypatch, tmp_path, ory: Any) -> AsyncIterator[Gateway]:
    """The stand-in at the address the settings name: this machine's names and its trust alone
    say so, as they would of the real one."""
    made_up_role(monkeypatch, tmp_path)
    certificate = provider_certificate(tmp_path, HOST)
    tls = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    tls.load_cert_chain(certificate)
    monkeypatch.setattr(aiohttp.connector, "_SSL_CONTEXT_VERIFIED",
                        ssl.create_default_context(cafile=str(certificate)))
    async with aiohttp.ClientSession() as http:
        gateway = Gateway(passed_on(http, {
            "kratos-public": ory.kratos_public, "kratos-admin": ory.kratos_admin,
            "keto-read": ory.keto_read, "keto-write": ory.keto_write}))
        async with listening(gateway, tls) as port:
            asked = socket.getaddrinfo

            def _names(host: Any, at: Any, *more: Any, **options: Any) -> Any:
                return asked(*(("127.0.0.1", port) if host == HOST else (host, at)), *more,
                             **options)

            monkeypatch.setattr(socket, "getaddrinfo", _names)
            yield gateway


async def test_the_public_door_serves_a_person_on_its_settings_alone(
    example_config: Any, tmp_path: Path, ory: Any, region_gateway: Gateway, clean_pg_url: str,
) -> None:
    cfg = override_config(
        door_config(example_config, tmp_path, ory),
        {"identity.managed": SETTINGS.model_copy(update={"sign_in_providers": ("discord",)})})
    async with door_world(cfg, clean_pg_url) as world:
        status, sessions = await world.get("/v1/management/sessions", headers=world.headers)
        assert (status, len(sessions["payload"]["items"])) == (200, 1)
        status, managed = await world.get("/v1/management/resources", headers=world.headers)
        assert (status, [r["name"] for r in managed["payload"]["items"]]) == (200, ["Family"])
        status, _ = await world.get("/v1/management/sessions", headers={
            "Authorization": "Bearer nobody"})
        assert status == 401
        assert await world.process.parts.providers.provide()  # the accounts that sign people in
    assert region_gateway.refused == []
    assert region_gateway.doors() == {"kratos-public", "kratos-admin", "keto-read", "keto-write"}


async def test_client_sign_ins_and_the_sweep_of_devices_are_asked_through_the_gateway(
    example_config: Any, tmp_path: Path, ory: Any, region_gateway: Gateway, clean_pg_url: str,
) -> None:
    door = door_config(example_config, tmp_path, ory, url="https://nora.example")
    cfg = override_config(door, {
        "identity.managed": SETTINGS.model_copy(
            update={"hydra_admin_url": f"https://{HOST}/hydra-admin"})})
    async with door_world(cfg, clean_pg_url) as world:
        status, _ = await world.get("/v1/management/client-sign-ins", headers=world.headers)
        assert (status, "hydra-admin" in region_gateway.doors()) == (503, True)  # none is there
        engine = create_sql_engine(clean_pg_url)
        await _add(engine, world.person, "an-ended-session", ADDRESS, new_key_pair()[0])
        managed = await managed_identity(cfg, None, load_policy(cfg.policy_file), engine=engine)
        try:
            [sweep] = device_loops(cfg, engine, None, None, managed, Metrics())
            await sweep.sweep()
            assert await SqlNotifiedDevices(engine).sessions() == {}
        finally:
            await managed.session.close()
            await engine.dispose()
    assert region_gateway.refused == []


async def test_every_page_of_rights_is_read_through_the_gateway(
    ory: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    monkeypatch.setattr(keto, "_ALL_TUPLES_PAGE_SIZE", "2")
    rows = {RelationTuple("Unit", f"generated+/ {uuid.uuid4()}", "grant_view", subject_id="a b+é")
            for _ in range(5)}
    async with aiohttp.ClientSession() as http, signed_calls(
            monkeypatch, tmp_path, http, passed_on(http, {
                "keto-read": ory.keto_read, "keto-write": ory.keto_write})) as signed:
        rights = KetoClient(
            signed.calls, f"{signed.base}/keto-read", f"{signed.base}/keto-write")
        assert (await rights.patch_tuples(inserts=tuple(rows))).status is OutcomeStatus.COMPLETE
        held = await rights.all_tuples()
        assert isinstance(held, frozenset) and rows <= held
        reads = [call for call in signed.gateway.let_in if call.method == "GET"]
        assert len(reads) >= 3 and all("/keto-read/" in call.target for call in reads)
        assert signed.gateway.refused == []


async def test_what_kratos_refuses_is_still_kratoss_word(
    ory: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    async with aiohttp.ClientSession() as http, signed_calls(
            monkeypatch, tmp_path, http, passed_on(http, {
                "kratos-admin": ory.kratos_admin})) as signed:
        admin = KratosClient(signed.calls, f"{signed.base}/kratos-admin")
        nobody = str(uuid.uuid4())
        for asked in (admin.get_by_external_id("nobody+/ é"), admin.get_identity(nobody),
                      admin.create_recovery_code(kratos_identity_id=nobody)):
            outcome, found = await asked
            assert (outcome.status, outcome.detail, found) == (
                OutcomeStatus.DENIED, "absent", None)
        elsewhere = KratosClient(signed.calls, f"{signed.base}/kratos-admn")
        outcome, _ = await elsewhere.get_by_external_id("nobody")
        assert (outcome.status, outcome.detail) == (OutcomeStatus.UNAVAILABLE, "gateway:404")


# ---- a start without a role ----------------------------------------------------------------


async def _nora(process: Process, _door: Any) -> None:
    cfg = process.load()
    cfg = cfg.model_copy(update={"identity": cfg.identity.model_copy(
        update={"backend": "managed", "managed": SETTINGS})})
    await managed_identity(cfg, None, load_policy(cfg.policy_file), engine=None)


async def _door(_process: Process, door: Any) -> None:
    await PublicDoorProcess(override_config(door, {"identity.managed": SETTINGS})).start()


def _collector(area: str, opening: Callable[..., Any]) -> Callable[..., Any]:
    async def _start(process: Process, _door: Any) -> None:
        cfg = _managed(process, area)
        async with opening(cfg.model_copy(update={"identity": cfg.identity.model_copy(
                update={"managed": SETTINGS})})):
            pass

    return _start


@pytest.mark.parametrize(("start", "refusal"), [
    (_nora, StartupError), (_door, PublicDoorStartupError),
    (_collector("presence", open_collector), PresenceStartupError),
    (_collector("analytics", open_rollup), AnalyticsStartupError),
], ids=["nora", "public door", "presence", "analytics"])
async def test_a_start_without_a_role_names_the_setting(
    start: Any, refusal: type[Exception], process: Process, example_config: Any, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch, clean_pg_url: str,
) -> None:
    nowhere = SimpleNamespace(**dict.fromkeys(
        ("kratos_admin", "kratos_public", "keto_read", "keto_write"), "http://127.0.0.1:1"))
    made_up_role(monkeypatch, tmp_path)
    monkeypatch.delenv("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI")
    with pytest.raises(refusal, match=r"\[identity.managed\] region .* give it a role"):
        await start(process, door_config(example_config, tmp_path, nowhere))
