"""Whether Nora is still signed in on a site (docs/design/social/accounts.md «Sessions»): a read
that worked proves it, and only a missing cookie or the site's own 401, twice, says otherwise."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from aiohttp import ClientSession
from aiohttp.test_utils import TestServer

from nora.domain.api import ContractName, ServiceRegistration
from nora.infra.social import OpenCliBridgeClient
from nora.infra.social.accounts_sandbox import AccountsSandbox
from nora.infra.social.accounts_sessions import AccountSessions
from nora.infra.social.bridge_server import SocialBridge
from nora.web.v1.services import Services, issue_service_credential


def refused(message: str, code: str = "AUTH_REQUIRED") -> tuple[int, str]:
    return 77, json.dumps({"ok": False, "error": {"code": code, "message": message}})


FINE = (0, '{"ok": true, "data": {"screen_name": "someone", "bio": "words"}}')
SITE_SAYS_NO = refused("Twitter/X viewer lookup failed (HTTP 401)")


class Sandbox(AccountsSandbox):
    """The sandbox's two answers, set by the test: the cookies, and what a command ends with."""

    def __init__(self) -> None:
        super().__init__(url="http://nowhere", credential="none")
        self.held: dict[str, bool] = {"twitter": True}
        self.ends: tuple[int | None, str] = FINE
        self.visits: list[list[str]] = []

    async def cookies(self) -> dict[str, bool]:
        return self.held

    async def __call__(
        self, argv: list[str], timeout_seconds: float,
    ) -> tuple[int | None, str, str]:
        self.visits.append(argv)
        return *self.ends, ""


class World:
    def __init__(self, path: Path) -> None:
        self.path, self.sandbox = path, Sandbox()
        self.time = datetime(2027, 1, 1, tzinfo=UTC)
        self.again()

    def again(self) -> None:
        """The bridge starts, as after every release."""
        self.sessions = AccountSessions(self.sandbox, self.path, now=lambda: self.time)

    async def look(self, after: timedelta = timedelta(0)) -> Any:
        self.time += after
        await self.sessions.look()
        return self.state

    @property
    def state(self) -> str | None:
        return self.sessions.report()["x"]["session"]


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path / "sessions.json")


TEN, DAY = timedelta(minutes=10), timedelta(days=1)


async def test_a_proof_holds_for_a_day_and_over_a_restart_without_a_visit(world: World) -> None:
    assert await world.look() == "signed_in"
    assert world.sandbox.visits == [["twitter", "whoami", "-f", "json"]]
    world.again()
    assert await world.look(DAY - TEN) == "signed_in"
    assert len(world.sandbox.visits) == 1
    await world.look(TEN)
    assert len(world.sandbox.visits) == 2


@pytest.mark.parametrize("lost", ["cookie", "site", "fetch"])
async def test_signed_out_is_said_after_the_second_sign_and_told_once(
    world: World, lost: str, caplog: pytest.LogCaptureFixture,
) -> None:
    await world.look()
    if lost == "cookie":
        world.sandbox.held = {"twitter": False}
    else:
        world.sandbox.ends = SITE_SAYS_NO if lost == "site" else (
            1, refused("HTTP 401: timeline fetch failed", "COMMAND_EXEC")[1])
    assert await world.look(DAY) == "signed_in"
    assert await world.look(TEN - timedelta(minutes=1)) == "signed_in"
    caplog.clear()  # Another test may have left the level where the first sign-in is recorded too.
    with caplog.at_level(logging.INFO):
        assert await world.look(timedelta(minutes=1)) == "signed_out"
        assert await world.look(TEN) == "signed_out"
        world.again()
        assert await world.look(TEN) == "signed_out"
    assert [r.getMessage() for r in caplog.records] == ["own account signed out: x"]


@pytest.mark.parametrize("ends", [
    refused("Twitter/X viewer lookup failed (HTTP 403)"), refused("a login page", "LOGIN_WALL"),
    refused("Could not detect the logged-in account"), (None, ""), (1, "no json"), (75, "[]"),
])
async def test_what_cannot_be_told_is_never_signed_out_and_visits_no_oftener(
    world: World, ends: tuple[int | None, str],
) -> None:
    await world.look()
    world.sandbox.ends = ends
    for _ in range(3):
        assert await world.look(DAY) == "signed_in"
        assert await world.look(TEN) == "signed_in"
    assert len(world.sandbox.visits) == 4


async def test_cookies_that_could_not_be_read_say_nothing(world: World) -> None:
    await world.look()
    world.sandbox.held = {}
    for _ in range(3):
        assert await world.look(DAY) == "signed_in"


async def test_a_cookie_that_is_there_does_not_take_back_what_the_site_said(world: World) -> None:
    await world.look()
    world.sessions.heard("twitter", "signed_out")
    world.sandbox.ends = SITE_SAYS_NO
    assert await world.look(TEN) == "signed_out"


async def test_a_doubt_that_was_answered_does_not_count_a_day_later(world: World) -> None:
    await world.look()
    world.sandbox.held = {"twitter": False}
    await world.look(TEN)
    world.sandbox.held = {"twitter": True}
    await world.look(TEN)
    world.sandbox.held = {"twitter": False}
    assert await world.look(TEN) == "signed_in"


@pytest.mark.parametrize("lost", ["cookie", "site"])
async def test_a_new_sign_in_ends_signed_out_at_the_next_look_with_one_visit(
    world: World, lost: str,
) -> None:
    await world.look()
    world.sandbox.held = {"twitter": lost == "site"}
    world.sandbox.ends = SITE_SAYS_NO
    if lost == "site":
        world.sessions.heard("twitter", "signed_out")  # A read of hers was refused.
    await world.look()
    assert await world.look(TEN) == "signed_out"
    world.sandbox.held = {"twitter": False}
    await world.look(TEN)
    world.again()
    world.sandbox.held, world.sandbox.ends = {"twitter": True}, FINE
    before = len(world.sandbox.visits)
    assert await world.look(TEN) == "signed_in"
    assert await world.look(TEN) == "signed_in"
    assert len(world.sandbox.visits) == before + 1


async def test_a_returned_cookie_the_site_refuses_is_asked_about_once(world: World) -> None:
    world.sandbox.held, world.sandbox.ends = {"twitter": False}, SITE_SAYS_NO
    await world.look()
    assert await world.look(TEN) == "signed_out"
    world.sandbox.held = {"twitter": True}
    for _ in range(3):
        assert await world.look(TEN) == "signed_out"
    assert len(world.sandbox.visits) == 1


async def test_a_return_the_sandbox_did_not_answer_is_looked_at_again(world: World) -> None:
    world.sandbox.held, world.sandbox.ends = {"twitter": False}, (None, "")
    await world.look()
    await world.look(TEN)
    world.sandbox.held = {"twitter": True}
    assert await world.look(TEN) == "signed_out"
    world.sandbox.ends = FINE
    world.again()
    assert await world.look(timedelta(hours=1)) == "signed_in"


async def test_a_cookie_that_comes_and_goes_costs_one_visit_an_hour_at_most(world: World) -> None:
    world.sandbox.held, world.sandbox.ends = {"twitter": False}, SITE_SAYS_NO
    await world.look()
    await world.look(TEN)
    for turn in range(36):
        world.sandbox.held = {"twitter": turn % 2 == 0}
        await world.look(TEN)
    assert 1 < len(world.sandbox.visits) <= 6


async def test_a_refusal_nothing_confirmed_does_not_count_days_later(world: World) -> None:
    await world.look()
    world.sandbox.ends = SITE_SAYS_NO
    await world.look(DAY)
    world.sandbox.ends = refused("Twitter/X viewer lookup failed (HTTP 403)")
    await world.look(TEN)
    world.sandbox.ends = SITE_SAYS_NO
    assert await world.look(5 * DAY) == "signed_in"
    assert await world.look(TEN) == "signed_out"


async def test_a_record_that_cannot_be_read_starts_a_new_one(world: World) -> None:
    world.path.write_text("not json")
    world.again()
    assert world.state == "unknown"
    assert await world.look() == "signed_in"


@pytest.mark.parametrize(("what", "ends", "state"), [
    ("profile", FINE, "signed_in"), ("profile", SITE_SAYS_NO, "unknown"),
    ("profile", (0, '{"ok": true, "data": []}'), "unknown"), ("profile", (66, ""), "unknown"),
])
async def test_a_read_that_worked_is_the_proof_and_health_tells_it(
    world: World, what: str, ends: tuple[int, str], state: str,
) -> None:
    credential, known = issue_service_credential()
    nora = ServiceRegistration(name="nora", contracts=frozenset({ContractName.SOURCES}))
    world.sandbox.held, world.sandbox.ends = {}, ends
    front = TestServer(SocialBridge(callers=Services([(nora, known)]), sandbox=world.sandbox,
                                    sessions=world.sessions).app())
    await front.start_server()
    url = str(front.make_url("")).rstrip("/")
    await OpenCliBridgeClient(bridge_url=url, credential=credential).read(
        platform="x", what=what, target="someone", limit=1)
    async with ClientSession() as session, session.get(f"{url}/health") as response:
        told = (await response.json())["accounts"]["x"]
    await front.close()
    assert told == {"session": state,
                    "proved_at": world.time.isoformat() if state == "signed_in" else None}


async def test_a_company_page_anybody_may_read_proves_nothing(world: World) -> None:
    credential, known = issue_service_credential()
    nora = ServiceRegistration(name="nora", contracts=frozenset({ContractName.SOURCES}))
    world.sandbox.held = {}
    front = TestServer(SocialBridge(callers=Services([(nora, known)]), sandbox=world.sandbox,
                                    sessions=world.sessions).app())
    await front.start_server()
    client = OpenCliBridgeClient(bridge_url=str(front.make_url("")).rstrip("/"),
                                 credential=credential)
    read = await client.read(platform="linkedin", what="company", target="acme", limit=1)
    await front.close()
    assert read["status"] == "ok"
    assert world.sessions.report()["linkedin"]["session"] == "unknown"


async def test_the_alarms_read_a_lost_session_a_blind_check_and_a_dead_sandbox(
    world: World,
) -> None:
    def read() -> dict[str, float]:
        return {name: float(value) for name, value in (
            line.rsplit(" ", 1) for line in world.sessions.metrics().splitlines())}

    out, age = 'nora_own_account_signed_out{account="x"}', \
        'nora_own_account_unproved_seconds{account="x"}'
    await world.look()
    assert (read()[out], read()[age], read()["nora_accounts_sandbox_unavailable"]) == (0, 0, 0)
    world.sandbox.ends = refused("Twitter/X viewer lookup failed (HTTP 403)")
    for _ in range(3):
        await world.look(DAY)
    assert (read()[out], read()[age]) == (0, 3 * DAY.total_seconds())
    world.sandbox.held = {"twitter": False}
    await world.look(TEN)
    await world.look(TEN)
    world.sandbox.health = "unavailable"
    assert (read()[out], read()["nora_accounts_sandbox_unavailable"]) == (1, 1)
    # An account that never had a session here counts from the first look, also after a restart.
    await world.look()
    world.again()
    world.time += DAY
    assert read()['nora_own_account_unproved_seconds{account="linkedin"}'] >= DAY.total_seconds()
