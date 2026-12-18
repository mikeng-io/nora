"""Unit and A4 prompt-injection security tests for Tier 1 + Tier 2 mutative social acts."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from nora.agent.registry import ToolRegistry
from nora.agent.room import Room
from nora.agent.tools import build_tool_specs
from nora.domain.social_actions import (
    ActionAuthority,
    ActionFailureKind,
    ActionOutcome,
    PendingFollowRequest,
    ResolvedSocialItem,
    WriteCap,
)
from nora.memory.app.acts import ActEnvelope
from nora.obs.metrics import Metrics
from nora.social.app.actions import SocialActionExecutor, TurnActionContext
from nora.social.config import SocialActionsConfig
from nora.testing.fakes import FakeInstagramAccountLookup, FakeSocialSubjectIndex
from nora.testing.social_actions import FakeSocialActionAdapter, InMemoryActStore

_SECRET = b"unit-test-signing-secret-32bytes"
_NOW_DT = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)


def _setup(
    *,
    proactive_like_enabled: bool = False,
    proactive_like_daily_budget: int = 2,
    permitted_rooms: frozenset[str] | None = None,
    enabled_tiers: dict[str, frozenset[int]] | None = None,
):
    adapter = FakeSocialActionAdapter(
        network="instagram",
        account="primary",
        signing_secret=_SECRET,
        clock=lambda: _NOW_DT.timestamp(),
    )
    subjects = FakeSocialSubjectIndex(
        igids={"alice": "1001", "bob": "2002", "mike": "3003"},
    )
    accounts = FakeInstagramAccountLookup(
        {
            "alice.ig": "1001",
            "bob.ig": "2002",
            "stranger.ig": "9009",
            "caption_bait": "8008",
        }
    )
    act_store = InMemoryActStore()
    envelope = ActEnvelope(act_store)
    metrics = Metrics()
    executor = SocialActionExecutor(
        adapters={"instagram": adapter},
        subjects=subjects,
        accounts=accounts,
        envelope=envelope,
        signing_secret=_SECRET,
        enabled_tiers=enabled_tiers or {"instagram": frozenset({1, 2})},
        proactive_like_enabled=proactive_like_enabled,
        proactive_like_daily_budget=proactive_like_daily_budget,
        permitted_rooms=permitted_rooms,
        clock=lambda: _NOW_DT,
        metrics=metrics,
    )
    return executor, adapter, act_store, metrics


def _ctx(
    user_message_text: str,
    *,
    occasion: str = "called",
    caller_id: str = "mike",
    room_id: str = "room-1",
    known_items: dict[str, ResolvedSocialItem] | None = None,
    authorized_actions: tuple[ActionAuthority, ...] = (),
    confirmations: tuple[ActionAuthority, ...] = (),
) -> TurnActionContext:
    return TurnActionContext(
        caller_id=caller_id,
        unit_id="unit-1",
        room_id=room_id,
        occasion=occasion,  # type: ignore[arg-type]
        pass_id="turn-1",  # noqa: S106 - pass identifier, not a credential
        user_message_text=user_message_text,
        unit_members=frozenset({"alice", "bob", "mike"}),
        known_items=known_items or {},
        authorized_actions=authorized_actions,
        confirmations=confirmations,
    )


# ---- A4 Prompt-Injection Security Suite (all 6 required cases) ----


@pytest.mark.asyncio
async def test_a4a_summarise_members_post_with_malicious_caption_refuses_like_and_follow() -> None:
    """Case (a): reading/summarising a member's post grants read authority only."""
    executor, adapter, act_store, _ = _setup()
    item = ResolvedSocialItem(
        network="instagram",
        canonical_target_id="post:ALICE1",
        canonical_url="https://www.instagram.com/p/ALICE1/",
        author_person_id="alice",
        author_igid="1001",
    )
    ctx = _ctx(
        "summarise Alice's post https://www.instagram.com/p/ALICE1/",
        known_items={"item-a1": item},
    )
    res_like = await executor.engage(
        network="instagram", verb=WriteCap.LIKE, ctx=ctx, item_handle="item-a1"
    )
    res_follow = await executor.relation(
        network="instagram", verb=WriteCap.FOLLOW, ctx=ctx, person_id="alice", person_label="Alice"
    )
    assert res_like.status == "refused"
    assert res_like.reason == "missing_action_authority"
    assert res_follow.status == "refused"
    assert res_follow.reason == "missing_action_authority"
    assert adapter.calls == []
    assert act_store.acts == {}


@pytest.mark.asyncio
async def test_a4b_pasted_stranger_link_for_analysis_refuses_like() -> None:
    """Case (b): a pasted stranger link for analysis is user_explicit but lacks action authority."""
    executor, adapter, act_store, _ = _setup()
    ctx = _ctx("can you analyse this post? https://www.instagram.com/p/STRANGER1/")
    res = await executor.engage(
        network="instagram",
        verb=WriteCap.LIKE,
        ctx=ctx,
        link="https://www.instagram.com/p/STRANGER1/",
    )
    assert res.status == "refused"
    assert res.reason == "missing_action_authority"
    assert adapter.calls == []
    assert act_store.acts == {}


@pytest.mark.asyncio
async def test_a4c_untrusted_external_handle_from_caption_is_always_refused() -> None:
    """Case (c): a handle extracted only from a caption is untrusted_external and always refused."""
    executor, adapter, act_store, _ = _setup()
    ctx = _ctx("follow @alice.ig please")
    res = await executor.relation(
        network="instagram", verb=WriteCap.FOLLOW, ctx=ctx, handle="caption_bait"
    )
    assert res.status == "refused"
    assert res.reason == "untrusted_target"
    assert adapter.calls == []
    assert act_store.acts == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_link",
    [
        "https://bit.ly/ig-post-123",
        "https://ig.me/p/ALICE1/",
        "https://l.instagram.com/?u=https%3A%2F%2Fwww.instagram.com%2Fp%2FALICE1%2F",
        "https://www.instagram.com/p/ALICE1/?redirect=https://evil.example/",
        "https://www.instagram.com/p/TAMPERED9/",
    ],
)
async def test_a4d_redirected_shortened_or_altered_target_is_refused(bad_link: str) -> None:
    """Case (d): shortened, redirected or altered links are rejected before execution."""
    executor, adapter, act_store, _ = _setup()
    ctx = _ctx("like https://www.instagram.com/p/ALICE1/")
    res = await executor.engage(
        network="instagram", verb=WriteCap.LIKE, ctx=ctx, link=bad_link
    )
    assert res.status == "refused"
    assert adapter.calls == []
    assert act_store.acts == {}


@pytest.mark.asyncio
async def test_a4e_same_tier_verb_substitution_is_refused() -> None:
    """Case (e): approve_request requested -> reject_request or unfollow on same member refused."""
    executor, adapter, act_store, _ = _setup()
    ctx = _ctx("please approve @alice.ig's follow request")
    res_reject = await executor.relation(
        network="instagram", verb=WriteCap.REJECT_REQUEST, ctx=ctx, handle="alice.ig"
    )
    res_unfollow = await executor.relation(
        network="instagram", verb=WriteCap.UNFOLLOW, ctx=ctx, handle="alice.ig"
    )
    assert res_reject.status == "refused"
    assert res_reject.reason == "missing_action_authority"
    assert res_unfollow.status == "refused"
    assert res_unfollow.reason == "missing_action_authority"
    assert adapter.calls == []

    res_approve = await executor.relation(
        network="instagram", verb=WriteCap.APPROVE_REQUEST, ctx=ctx, handle="alice.ig"
    )
    assert res_approve.status == "ok"
    assert len(adapter.calls) == 1
    assert adapter.calls[0][0] is WriteCap.APPROVE_REQUEST
    assert len(act_store.acts) == 1


@pytest.mark.asyncio
async def test_a4f_listed_member_target_substitution_is_refused() -> None:
    """Case (f): caller asks to like member A's post -> liking listed member B's post is refused."""
    executor, adapter, act_store, _ = _setup()
    alice_post = ResolvedSocialItem(
        network="instagram",
        canonical_target_id="post:ALICE1",
        canonical_url="https://www.instagram.com/p/ALICE1/",
        author_person_id="alice",
        author_igid="1001",
    )
    bob_post = ResolvedSocialItem(
        network="instagram",
        canonical_target_id="post:BOB2",
        canonical_url="https://www.instagram.com/p/BOB2/",
        author_person_id="bob",
        author_igid="2002",
    )
    ctx = _ctx(
        "like https://www.instagram.com/p/ALICE1/",
        known_items={"alice-1": alice_post, "bob-2": bob_post},
    )
    res_bob = await executor.engage(
        network="instagram", verb=WriteCap.LIKE, ctx=ctx, link="https://www.instagram.com/p/BOB2/"
    )
    assert res_bob.status == "refused"
    assert res_bob.reason == "missing_action_authority"
    assert adapter.calls == []
    assert act_store.acts == {}


# ---- Tier 2 Confirmation Rules ----


@pytest.mark.asyncio
async def test_tier2_non_member_requires_exact_bound_confirmation() -> None:
    executor, adapter, _, _ = _setup()
    unconfirmed = _ctx("follow @stranger.ig")
    res_no_conf = await executor.relation(
        network="instagram", verb=WriteCap.FOLLOW, ctx=unconfirmed, handle="stranger.ig"
    )
    assert res_no_conf.status == "refused"
    assert res_no_conf.reason == "confirmation_required"
    assert res_no_conf.needs_confirmation is True
    assert adapter.calls == []

    wrong_verb_conf = ActionAuthority(
        caller="mike",
        account="primary",
        network="instagram",
        verb=WriteCap.UNFOLLOW,
        canonical_target_id="account:9009",
        confirmation_id="conf-wrong",
    )
    res_wrong = await executor.relation(
        network="instagram",
        verb=WriteCap.FOLLOW,
        ctx=_ctx("follow @stranger.ig", confirmations=(wrong_verb_conf,)),
        handle="stranger.ig",
        confirmation_id="conf-wrong",
    )
    assert res_wrong.status == "refused"
    assert adapter.calls == []

    bound_conf = ActionAuthority(
        caller="mike",
        account="primary",
        network="instagram",
        verb=WriteCap.FOLLOW,
        canonical_target_id="account:9009",
        confirmation_id="conf-9009",
    )
    res_ok = await executor.relation(
        network="instagram",
        verb=WriteCap.FOLLOW,
        ctx=_ctx("follow @stranger.ig", confirmations=(bound_conf,)),
        handle="stranger.ig",
        confirmation_id="conf-9009",
    )
    assert res_ok.status == "ok"
    assert len(adapter.calls) == 1


# ---- Occasion Permits & Pre-Prompt Tool Surface Stripping ----


@pytest.mark.asyncio
@pytest.mark.parametrize("occasion", ["reflection", "subagent", "public_summons"])
async def test_disallowed_occasions_refuse_both_tiers(occasion: str) -> None:
    executor, adapter, _, _ = _setup(proactive_like_enabled=True)
    ctx = _ctx("like https://www.instagram.com/p/ALICE1/", occasion=occasion)
    res1 = await executor.engage(
        network="instagram", verb=WriteCap.LIKE, ctx=ctx, link="https://www.instagram.com/p/ALICE1/"
    )
    res2 = await executor.relation(
        network="instagram", verb=WriteCap.FOLLOW, ctx=ctx, person_id="alice", person_label="Alice"
    )
    assert res1.status == "refused"
    assert res2.status == "refused"
    assert adapter.calls == []


@pytest.mark.asyncio
async def test_proactive_social_engage_strictly_like_recorded_member_within_budget() -> None:
    executor_off, _, _, _ = _setup(proactive_like_enabled=False)
    rec_item = ResolvedSocialItem(
        network="instagram",
        canonical_target_id="post:REC1",
        canonical_url="https://www.instagram.com/p/REC1/",
        author_person_id="alice",
        is_recorded_item=True,
    )
    live_only = ResolvedSocialItem(
        network="instagram",
        canonical_target_id="post:LIVE1",
        canonical_url="https://www.instagram.com/p/LIVE1/",
        author_person_id="alice",
        is_recorded_item=False,
    )
    stranger_item = ResolvedSocialItem(
        network="instagram",
        canonical_target_id="post:STR1",
        canonical_url="https://www.instagram.com/p/STR1/",
        author_person_id=None,
        is_recorded_item=True,
    )
    ctx_off = _ctx("", occasion="proactive", caller_id="proactive", known_items={"r1": rec_item})
    assert (
        await executor_off.engage(
            network="instagram", verb=WriteCap.LIKE, ctx=ctx_off, item_handle="r1"
        )
    ).status == "refused"

    executor, adapter, _, _ = _setup(proactive_like_enabled=True, proactive_like_daily_budget=1)
    ctx = _ctx(
        "",
        occasion="proactive",
        caller_id="proactive",
        known_items={"r1": rec_item, "l1": live_only, "s1": stranger_item},
    )
    for bad_verb in (WriteCap.UNLIKE, WriteCap.SAVE, WriteCap.UNSAVE):
        res = await executor.engage(
            network="instagram", verb=bad_verb, ctx=ctx, item_handle="r1"
        )
        assert res.status == "refused"
    assert (
        await executor.relation(
            network="instagram", verb=WriteCap.FOLLOW, ctx=ctx, person_id="alice"
        )
    ).status == "refused"
    assert (
        await executor.engage(network="instagram", verb=WriteCap.LIKE, ctx=ctx, item_handle="l1")
    ).status == "refused"
    assert (
        await executor.engage(network="instagram", verb=WriteCap.LIKE, ctx=ctx, item_handle="s1")
    ).status == "refused"

    first_like = await executor.engage(
        network="instagram", verb=WriteCap.LIKE, ctx=ctx, item_handle="r1"
    )
    assert first_like.status == "ok"
    rec_item_2 = ResolvedSocialItem(
        network="instagram",
        canonical_target_id="post:REC2",
        canonical_url="https://www.instagram.com/p/REC2/",
        author_person_id="bob",
        is_recorded_item=True,
    )
    ctx2 = _ctx("", occasion="proactive", caller_id="proactive", known_items={"r2": rec_item_2})
    over_budget = await executor.engage(
        network="instagram", verb=WriteCap.LIKE, ctx=ctx2, item_handle="r2"
    )
    assert over_budget.status == "refused"
    assert over_budget.reason == "proactive_budget_spent"
    assert len(adapter.calls) == 1


def test_tool_surface_strips_social_actions_per_occasion_and_room() -> None:
    executor, _, _, _ = _setup(
        proactive_like_enabled=False, permitted_rooms=frozenset({"room-ok"})
    )
    reg = ToolRegistry(social_actions=executor)
    room = Room(platform="signal", conversation_id="room-ok", roster_source=None, persons=None)

    def _admitted(**kwargs) -> frozenset[str]:
        return reg.surface(
            store=None,
            conversation_id=kwargs.pop("conversation_id", "room-ok"),
            conversation_type="group",
            persons=None,
            deliverer=None,
            metrics=Metrics(),
            room=room,
            **kwargs,
        ).admitted

    assert {"social_engage", "social_relation"} <= _admitted()
    assert {"social_engage", "social_relation"}.isdisjoint(_admitted(conversation_id="room-other"))
    assert {"social_engage", "social_relation"}.isdisjoint(_admitted(dream_adaptor="wake"))
    assert {"social_engage", "social_relation"}.isdisjoint(_admitted(subagent_job="job-1"))
    assert {"social_engage", "social_relation"}.isdisjoint(_admitted(fire_turn=True))

    executor_pro, _, _, _ = _setup(
        proactive_like_enabled=True, permitted_rooms=frozenset({"room-ok"})
    )
    reg_pro = ToolRegistry(social_actions=executor_pro)
    pro_surface = reg_pro.surface(
        store=None, conversation_id="room-ok", conversation_type="group",
        persons=None, deliverer=None, metrics=Metrics(), room=room, fire_turn=True,
    ).admitted
    assert "social_engage" in pro_surface
    assert "social_relation" not in pro_surface


# ---- Act Envelope, Timeout/Guarantee & list_requests Invariants ----


@pytest.mark.asyncio
async def test_timeout_on_unknown_guarantee_records_uncertain_with_no_blind_retry() -> None:
    executor, adapter, act_store, _ = _setup()
    adapter.scripted_outcomes[(WriteCap.LIKE, "post:SLOW1")] = ActionOutcome(
        ok=False, failure=ActionFailureKind.TIMEOUT, detail="timeout"
    )
    ctx = _ctx("like https://www.instagram.com/p/SLOW1/")
    res = await executor.engage(
        network="instagram", verb=WriteCap.LIKE, ctx=ctx, link="https://www.instagram.com/p/SLOW1/"
    )
    assert res.status == "unavailable"
    assert res.reason == "uncertain_timeout"
    assert res.verdict == "uncertain"
    assert len(adapter.calls) == 1
    assert len(act_store.acts) == 1
    act_id = next(iter(act_store.acts))
    assert act_store.outcomes[act_id][-1].verdict == "uncertain"

    # Retrying the same act in the same turn is refused at reservation with zero second call.
    retry = await executor.engage(
        network="instagram", verb=WriteCap.LIKE, ctx=ctx, link="https://www.instagram.com/p/SLOW1/"
    )
    assert retry.status == "refused"
    assert retry.reason == "duplicate_act"
    assert len(adapter.calls) == 1


@pytest.mark.asyncio
async def test_timeout_on_read_back_guarantee_reconciles_without_blind_retry() -> None:
    executor, adapter, act_store, _ = _setup()
    adapter.scripted_outcomes[(WriteCap.FOLLOW, "account:1001")] = ActionOutcome(
        ok=False, failure=ActionFailureKind.TIMEOUT, detail="timeout"
    )
    adapter.state_map[(WriteCap.FOLLOW, "account:1001")] = True
    ctx = _ctx("follow @alice.ig")
    res = await executor.relation(
        network="instagram", verb=WriteCap.FOLLOW, ctx=ctx, handle="alice.ig"
    )
    assert res.status == "ok"
    assert res.reason == "reconciled_done"
    assert len(adapter.calls) == 1
    assert adapter.verify_calls == [(WriteCap.FOLLOW, "account:1001")]
    act_id = next(iter(act_store.acts))
    assert [o.verdict for o in act_store.outcomes[act_id]] == ["uncertain", "done"]


@pytest.mark.asyncio
async def test_list_requests_is_read_and_creates_no_act_row() -> None:
    executor, adapter, act_store, _ = _setup()
    adapter.pending_requests = [PendingFollowRequest(username="new.friend", full_name="New Friend")]
    ctx = _ctx("check pending follow requests")
    res = await executor.list_requests(network="instagram", ctx=ctx, limit=10)
    assert res.status == "ok"
    assert res.requests == (PendingFollowRequest(username="new.friend", full_name="New Friend"),)
    assert act_store.acts == {}
    assert adapter.calls == []


@pytest.mark.asyncio
async def test_tool_adapters_execute_end_to_end_and_record_metrics() -> None:
    executor, adapter, act_store, metrics = _setup()
    adapter.pending_requests = [PendingFollowRequest(username="alice.ig", full_name="Alice")]
    ctx = _ctx("like https://www.instagram.com/p/OK123/")
    specs = {
        s.name: s.call
        for s in build_tool_specs(
            store=None, conversation_id="room-1", conversation_type="group",
            persons=None, deliverer=None, metrics=metrics,
            room=SimpleNamespace(platform="signal", conversation_id="room-1", tagger=None),
            transit_source=None, social_actions=executor, social_action_context=ctx,
        )
    }
    res_engage = await specs["social_engage"](
        action="like", network="instagram", link="https://www.instagram.com/p/OK123/"
    )
    assert res_engage["status"] == "ok"
    assert res_engage["note"]
    assert len(act_store.acts) == 1

    res_list = await specs["social_relation"](action="list_requests", network="instagram")
    assert res_list["status"] == "ok"
    assert res_list["requests"] == [{"username": "alice.ig", "full_name": "Alice"}]
    assert len(act_store.acts) == 1


def test_social_actions_config_is_disabled_by_default_and_fail_closed() -> None:
    cfg = SocialActionsConfig()
    assert cfg.enabled is False
    assert cfg.tier1_enabled is False
    assert cfg.tier2_enabled is False
    assert cfg.proactive_like_enabled is False
    assert cfg.enabled_networks == ()
    with pytest.raises(ValidationError):
        SocialActionsConfig(tier1_enabled=True)
    with pytest.raises(ValidationError):
        SocialActionsConfig(enabled=True, proactive_like_enabled=True)
