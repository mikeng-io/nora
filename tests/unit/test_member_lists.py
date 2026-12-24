"""Whether somebody is on a room's last member list, and when that is not known."""

from __future__ import annotations

import pytest

from nora.domain.identity import Identifier
from nora.domain.managed import AccountState, ManagedAccount
from nora.people.domain.member_lists import MemberList, state_on

ACI = "0e1d2c3b-0000-4000-8000-000000000001"
OTHER = "0e1d2c3b-0000-4000-8000-000000000002"


def _account(platform: str, **held: str) -> ManagedAccount:
    return ManagedAccount(
        f"{platform}-account", "mei", platform,
        frozenset(Identifier(platform, kind, value) for kind, value in held.items()),
        AccountState.BOUND)


@pytest.mark.parametrize(("platform", "found", "accounts", "expected"), [
    pytest.param("signal", None, [_account("signal", uuid=ACI)], "unknown", id="list not read"),
    pytest.param("signal", MemberList(frozenset({"mei"})), [], "there", id="on it"),
    pytest.param("signal", MemberList(frozenset({"ravi"})), [], "not_there",
                 id="everybody on it is somebody else"),
    pytest.param("signal", MemberList(frozenset(), (frozenset({OTHER}),)), [], "unknown",
                 id="a stranger may be them"),
    pytest.param("signal", MemberList(frozenset(), (frozenset({OTHER, "+15550100"}),)),
                 [_account("signal", uuid=ACI)], "not_there", id="told apart by the same kind"),
    pytest.param("signal", MemberList(frozenset(), (frozenset({OTHER}),)),
                 [_account("signal", phone="+15550101")], "unknown", id="no kind in common"),
    pytest.param("whatsapp", MemberList(frozenset(), (frozenset({"100000000000001"}),)),
                 [_account("whatsapp", phone="+15550101")], "unknown", id="only a lid is shown"),
    pytest.param("instagram", MemberList(frozenset(), (frozenset({"17840000000000001"}),)),
                 [_account("instagram", fbid="17840000000000002")], "not_there", id="instagram"),
    pytest.param("instagram", MemberList(frozenset(), (frozenset({"17840000000000001"}),)),
                 [_account("discord", user_id="17840000000000002")], "unknown",
                 id="an account elsewhere says nothing"),
])
def test_somebody_is_said_to_be_absent_only_when_every_other_member_is_told_apart(
    platform: str, found: MemberList | None, accounts: list[ManagedAccount], expected: str,
) -> None:
    assert state_on(found, "mei", platform, accounts) == expected
