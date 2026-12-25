"""Policy-enforcing executor for Tier 1 (`social_engage`) and Tier 2 (`social_relation`) acts.

Enforces occasion permits, room and caller grants, exact target identity and provenance, the
caller's own command or a bound confirmation, signed action tokens and the act envelope.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from nora.agent.toolkit.clock import utc_now
from nora.domain.instagram_links import (
    instagram_post_code,
    is_handle,
    is_shortened_or_redirect,
    shortcode_of,
)
from nora.domain.lineage import room_key
from nora.domain.observations import object_handle
from nora.domain.ports import InstagramAccountLookup, SocialSubjectIndex
from nora.domain.social_actions import (
    STORY_CAPS,
    TIER1_CAPS,
    TIER2_MUTATIVE_CAPS,
    ActionAuthority,
    ActionFailureKind,
    ActionOccasion,
    ActionOutcome,
    RecordedSocialItems,
    SocialActionAdapter,
    WriteCap,
    closed_code,
    sign_action_token,
)
from nora.memory import (
    Act,
    ActAuthority,
    ActEnvelope,
    ActInvocation,
    Outcome,
    active_act_authority,
    declare_act,
    pass_shown,
    resolve_graph_handle,
)
from nora.social.app.action_commands import CONFIRM_WORDS, commands
from nora.social.app.action_confirmations import PendingConfirmations
from nora.social.app.action_policy import (
    ActionStatus,
    ResolvedTarget,
    SocialActionResult,
    TurnActionContext,
    extract_instagram_handles,
    extract_instagram_post_codes,
)

log = logging.getLogger("nora.social.actions")

_EXECUTOR = "social.action"
#: The day a daily allowance counts over is the members' own.
_DAY = ZoneInfo("Asia/Hong_Kong")
#: Every adapter failure as (status, reason). The adapter's own text is never repeated.
_FAILURES: Mapping[ActionFailureKind, tuple[ActionStatus, str]] = {
    ActionFailureKind.HALT: ("unavailable", "account_halted"),
    ActionFailureKind.RATE_LIMITED: ("unavailable", "rate_limited"),
    ActionFailureKind.NOT_FOUND: ("nothing_found", "not_found"),
    ActionFailureKind.UNSUPPORTED: ("unavailable", "unsupported"),
    ActionFailureKind.REFUSED: ("refused", "bridge_refused"),
    ActionFailureKind.UNAVAILABLE: ("unavailable", "unavailable"),
}


async def _stopped(adapter: SocialActionAdapter) -> str | None:
    """Why this account may not act now: a halt, or that nobody could say. None lets it act."""
    state = await adapter.halt_state()
    return {"clear": None, "halted": "account_halted"}.get(state, "unavailable")


class _Withheld(Exception):  # noqa: N818
    """Nora may not do this by herself now; the message is the reason."""


class SocialActionExecutor:
    """Enforces occasion permits, authority, provenance and the act envelope."""

    def __init__(
        self,
        *,
        adapters: Mapping[str, SocialActionAdapter],
        subjects: SocialSubjectIndex | None,
        accounts: InstagramAccountLookup | None,
        envelope: ActEnvelope | None,
        signing_secret: bytes,
        enabled_tiers: Mapping[str, frozenset[int]] | None = None,
        token_ttl_seconds: int = 60,
        proactive_like_enabled: bool = False,
        proactive_like_daily_budget: int = 5,
        permitted_rooms: frozenset[str] = frozenset(),
        permitted_callers: frozenset[str] = frozenset(),
        recorded_items: RecordedSocialItems | None = None,
        clock: Callable[[], datetime] = utc_now,
        metrics: Any = None,
    ) -> None:
        self._adapters = dict(adapters)
        self._subjects = subjects
        self._accounts = accounts
        self._envelope = envelope
        self._signing_secret = signing_secret
        self._enabled_tiers = {
            net: frozenset(tiers) for net, tiers in (enabled_tiers or {}).items()
        }
        self._token_ttl_seconds = max(5, token_ttl_seconds)
        self._proactive_like_enabled = proactive_like_enabled
        self._proactive_like_daily_budget = max(0, proactive_like_daily_budget)
        #: Empty means nobody and nowhere, never everybody.
        self._permitted_rooms = frozenset(permitted_rooms)
        self._permitted_callers = frozenset(permitted_callers)
        self._recorded_items = recorded_items
        self._clock = clock
        self._metrics = metrics
        self._confirmations = PendingConfirmations(clock)
        self._budget_lock = asyncio.Lock()

    @property
    def proactive_like_enabled(self) -> bool:
        return self._proactive_like_enabled

    async def proactive_budget_available(self, now: datetime | None = None) -> bool:
        """Whether today's proactive social-action allowance still has room."""
        if not self._proactive_like_enabled or self._proactive_like_daily_budget <= 0:
            return False
        if self._envelope is None:
            return False
        instant = (now or self._clock()).astimezone(_DAY)
        midnight = instant.replace(hour=0, minute=0, second=0, microsecond=0)
        try:
            spent = await self._envelope.count_since(_EXECUTOR, "proactive", midnight)
        except Exception:
            log.exception("proactive social-action budget could not be read")
            return False
        return spent < self._proactive_like_daily_budget

    def active_networks_for_tier(self, tier: int) -> tuple[str, ...]:
        """Networks with a wired adapter and the given tier enabled."""
        return tuple(
            sorted(
                net
                for net in self._adapters
                if tier in self._enabled_tiers.get(net, frozenset())
            )
        )

    def tool_permitted(
        self, tool_name: str, *, occasion: ActionOccasion, room_id: str, caller_id: str,
    ) -> bool:
        """Decide whether the tool may even appear in the model's tool surface."""
        tier = {"social_engage": 1, "social_relation": 2}.get(tool_name)
        if tier is None or not self.active_networks_for_tier(tier):
            return False
        if occasion == "proactive" and (tier != 1 or not self._proactive_like_enabled):
            return False
        return self._grant_refusal(occasion, room_id, caller_id) is None

    def _grant_refusal(
        self, occasion: ActionOccasion, room_id: str, caller_id: str,
    ) -> str | None:
        """The one check of occasion, room and caller, for the surface and the call alike."""
        if occasion not in ("called", "proactive"):
            return "occasion_not_permitted"
        if room_id not in self._permitted_rooms:
            return "room_not_permitted"
        if occasion == "called" and (
            not caller_id or caller_id not in self._permitted_callers
        ):
            return "caller_not_permitted"
        return None

    async def list_requests(
        self, *, network: str, ctx: TurnActionContext, limit: int = 20
    ) -> SocialActionResult:
        """Authorised account-scoped read on `social_relation`; creates no `nora_act` row."""
        verb = WriteCap.LIST_REQUESTS
        if denied := self._check_common_permits(network=network, tier=2, verb=verb, ctx=ctx):
            return denied
        adapter = self._adapters[network]
        if stopped := await _stopped(adapter):
            return self._finish(
                SocialActionResult("unavailable", stopped, network, verb.value), ctx
            )
        read = await adapter.list_requests(limit=max(1, min(limit, 50)))
        if read.status == "unavailable":
            return self._finish(
                SocialActionResult(
                    "unavailable", closed_code(read.detail), network, verb.value
                ),
                ctx,
            )
        if read.status == "nothing_found" or not read.requests:
            return self._finish(
                SocialActionResult("nothing_found", "no_requests", network, verb.value), ctx
            )
        return self._finish(
            SocialActionResult("ok", "ok", network, verb.value, requests=read.requests), ctx
        )

    async def engage(
        self,
        *,
        network: str,
        verb: WriteCap,
        ctx: TurnActionContext,
        link: str | None = None,
        item_handle: str | None = None,
    ) -> SocialActionResult:
        """Execute a Tier 1 engagement mutation (`like`, `unlike`, `save`, `unsave`)."""
        if verb not in TIER1_CAPS:
            return self._finish(
                SocialActionResult("unavailable", "invalid_verb", network, verb.value), ctx
            )
        if denied := self._check_common_permits(network=network, tier=1, verb=verb, ctx=ctx):
            return denied
        resolved = await self._resolve_engage_target(
            network=network, verb=verb, link=(link or "").strip(),
            item_handle=(item_handle or "").strip(), ctx=ctx,
        )
        if isinstance(resolved, SocialActionResult):
            return self._finish(resolved, ctx)
        return await self._authorize_and_run(
            network=network, verb=verb, target=resolved, ctx=ctx, confirmation_id=None,
        )

    async def relation(
        self,
        *,
        network: str,
        verb: WriteCap,
        ctx: TurnActionContext,
        person_id: str | None = None,
        person_names: frozenset[str] = frozenset(),
        person_label: str = "",
        handle: str | None = None,
        confirmation_id: str | None = None,
    ) -> SocialActionResult:
        """Execute a Tier 2 relationship mutation (`follow`/`unfollow`/`approve`/`reject`)."""
        if verb not in TIER2_MUTATIVE_CAPS:
            return self._finish(
                SocialActionResult("unavailable", "invalid_verb", network, verb.value), ctx
            )
        if denied := self._check_common_permits(network=network, tier=2, verb=verb, ctx=ctx):
            return denied
        person_id, handle = (person_id or "").strip(), (handle or "").strip()
        resolved = None
        if person_id or handle or not confirmation_id:
            resolved = await self._resolve_relation_target(
                network=network, person_id=person_id, person_names=person_names,
                person_label=person_label, handle=handle, ctx=ctx,
            )
        if isinstance(resolved, SocialActionResult):
            return self._finish(resolved, ctx)
        return await self._authorize_and_run(
            network=network, verb=verb, target=resolved,
            ctx=ctx, confirmation_id=confirmation_id,
        )

    def _check_common_permits(
        self, *, network: str, tier: int, verb: WriteCap, ctx: TurnActionContext
    ) -> SocialActionResult | None:
        active = active_act_authority()
        context = active.pass_context if active is not None else None
        refusal = (
            "occasion_not_permitted"
            if context is not None and context.occasion in {"wake", "review"}
            else self._grant_refusal(ctx.occasion, ctx.room_id, ctx.caller_id)
        )
        if refusal is None and ctx.occasion == "proactive" and (
            not self._proactive_like_enabled or verb is not WriteCap.LIKE
        ):
            refusal = "proactive_not_permitted"
        if refusal is not None:
            return self._finish(SocialActionResult("refused", refusal, network, verb.value), ctx)
        adapter = self._adapters.get(network)
        if adapter is None or tier not in self._enabled_tiers.get(network, frozenset()):
            missing = "tier_disabled"
        elif verb not in adapter.write_caps:
            missing = "cap_unsupported"
        else:
            return None
        return self._finish(SocialActionResult("unavailable", missing, network, verb.value), ctx)

    async def _unit_member(self, person_id: str, ctx: TurnActionContext) -> bool:
        """Whether the invoking unit's own rooms list this person."""
        return self._subjects is not None and ctx.unit_id is not None and (
            await self._subjects.listed_in_unit(person_id=person_id, unit=ctx.unit_id)
        )

    async def _resolve_engage_target(
        self, *, network: str, verb: WriteCap, link: str, item_handle: str, ctx: TurnActionContext
    ) -> ResolvedTarget | SocialActionResult:
        if bool(link) == bool(item_handle):
            return SocialActionResult("unavailable", "need_one_target", network)
        if item_handle:
            return await self._resolve_recorded_item(network, verb, item_handle, ctx)
        if is_shortened_or_redirect(link):
            return SocialActionResult("refused", "redirect_or_shortener", network)
        if network != "instagram":
            return SocialActionResult("unavailable", "unsupported_network", network)
        code = instagram_post_code(link)
        if code is None:
            return SocialActionResult("refused", "invalid_target_link", network)
        explicit = any(code in extract_instagram_post_codes(text)
                       for text in (ctx.user_message_text, *ctx.earlier_texts))
        return ResolvedTarget(
            canonical_target_id=f"post:{code}",
            provenance="user_explicit" if explicit else "untrusted_external",
        )

    async def _resolve_recorded_item(
        self, network: str, verb: WriteCap, item_handle: str, ctx: TurnActionContext
    ) -> ResolvedTarget | SocialActionResult:
        """Only an item this pass was shown resolves, and the record says whose it is."""
        if self._recorded_items is None or ctx.unit_id is None:
            return SocialActionResult("unavailable", "no_recorded_items", network)
        graph_id = resolve_graph_handle(item_handle)
        if graph_id not in (pass_shown() or ()):
            return SocialActionResult("nothing_found", "unknown_item_handle", network)
        try:
            item = await self._recorded_items.recorded_item(graph_id=graph_id, unit=ctx.unit_id)
        except Exception:
            log.exception("social action could not read the recorded item")
            return SocialActionResult("unavailable", "no_recorded_items", network)
        if item is None or item.network != network:
            return SocialActionResult("nothing_found", "unknown_item_handle", network)
        if item.expires_at is not None:
            if verb not in STORY_CAPS:
                return SocialActionResult("unavailable", "unsupported", network, verb.value)
            if self._clock() >= item.expires_at:
                return SocialActionResult("refused", "story_ended", network, verb.value)
        member = await self._unit_member(item.author_person_id, ctx)
        return ResolvedTarget(
            canonical_target_id=item.canonical_target_id,
            provenance="unit_member" if member else "untrusted_external",
            author_person_id=item.author_person_id if member else None, is_recorded_item=True,
        )

    async def _resolve_relation_target(
        self,
        *,
        network: str,
        person_id: str,
        person_names: frozenset[str],
        person_label: str,
        handle: str,
        ctx: TurnActionContext,
    ) -> ResolvedTarget | SocialActionResult:
        if bool(person_id) == bool(handle):
            return SocialActionResult("unavailable", "need_one_target", network)
        if network != "instagram":
            return SocialActionResult("unavailable", "unsupported_network", network)
        if person_id:
            if self._subjects is None:
                return SocialActionResult("unavailable", "no_subject_index", network)
            igids = await self._subjects.igids_for(person_id=person_id)
            if igids is None:
                return SocialActionResult("unavailable", "subject_index_error", network)
            if not igids:
                return SocialActionResult("nothing_found", "no_account", network)
            if len(igids) > 1:
                return SocialActionResult("ambiguous", "multiple_accounts", network)
            (igid,) = igids
            is_member = await self._unit_member(person_id, ctx)
            return ResolvedTarget(
                canonical_target_id=f"account:{igid}",
                provenance="unit_member" if is_member else "untrusted_external",
                author_person_id=person_id if is_member else None, names=person_names,
                label=person_label,
            )
        raw_handle = handle.removeprefix("@")
        if not is_handle(raw_handle):
            return SocialActionResult("refused", "invalid_handle", network)
        if self._accounts is None:
            return SocialActionResult("unavailable", "no_account_lookup", network)
        lookup = await self._accounts.igid_for_username(username=raw_handle)
        if lookup.status == "none":
            return SocialActionResult("nothing_found", "no_such_handle", network)
        if lookup.status != "found" or not lookup.igid:
            return SocialActionResult("unavailable", "account_lookup_unavailable", network)
        person = (
            await self._subjects.person_for_igid(igid=lookup.igid)
            if self._subjects is not None else None
        )
        member_id = person if person and await self._unit_member(person, ctx) else None
        explicit = raw_handle.casefold() in extract_instagram_handles(ctx.user_message_text)
        return ResolvedTarget(
            canonical_target_id=f"account:{lookup.igid}",
            provenance="unit_member" if member_id
            else "user_explicit" if explicit else "untrusted_external",
            author_person_id=member_id, handle=raw_handle.casefold(),
        )

    async def _authorize_and_run(
        self,
        *,
        network: str,
        verb: WriteCap,
        target: ResolvedTarget | None,
        ctx: TurnActionContext,
        confirmation_id: str | None,
    ) -> SocialActionResult:
        """`target` is None only when a confirmation code stands for it."""
        adapter = self._adapters[network]
        if self._envelope is None or not self._signing_secret or not ctx.pass_id:
            missing = "missing_envelope_or_secret" if ctx.pass_id else "no_stable_turn"
            return self._finish(
                SocialActionResult("unavailable", missing, network, verb.value), ctx
            )
        authority = self._verify_authority(
            adapter=adapter, network=network, verb=verb,
            target=target, ctx=ctx, confirmation_id=confirmation_id,
        )
        if isinstance(authority, SocialActionResult):
            return self._finish(authority, ctx)
        if stopped := await _stopped(adapter):
            return self._finish(
                SocialActionResult("unavailable", stopped, network, verb.value), ctx
            )
        if authority.confirmation_id and not self._confirmations.spend(authority):
            return self._finish(
                SocialActionResult("refused", "confirmation_invalid", network, verb.value), ctx
            )
        return self._finish(
            await self._execute_act(self._envelope, adapter=adapter, authority=authority, ctx=ctx),
            ctx,
        )

    def _verify_authority(
        self,
        *,
        adapter: SocialActionAdapter,
        network: str,
        verb: WriteCap,
        target: ResolvedTarget | None,
        ctx: TurnActionContext,
        confirmation_id: str | None,
    ) -> ActionAuthority | SocialActionResult:
        def refused(reason: str) -> SocialActionResult:
            return SocialActionResult("refused", reason, network, verb.value)

        if ctx.occasion == "proactive":
            if target is None or confirmation_id:
                return refused("confirmation_invalid")
            if target.provenance != "unit_member" or not target.author_person_id:
                return refused("proactive_member_only")
            if not target.is_recorded_item:
                return refused("proactive_recorded_only")
            return ActionAuthority(
                caller="proactive", account=adapter.account, network=network,
                verb=verb, canonical_target_id=target.canonical_target_id, occasion="proactive",
                target_label=target.label,
            )
        if confirmation_id:
            return self._confirmations.confirmed(
                confirmation_id.strip().upper(), account=adapter.account, network=network,
                verb=verb, ctx=ctx,
                canonical_target_id=target.canonical_target_id if target else None,
            ) or refused("confirmation_invalid")
        if target is None or target.provenance == "untrusted_external":
            return refused("untrusted_target")
        authority = ActionAuthority(
            caller=ctx.caller_id, account=adapter.account, network=network, verb=verb,
            canonical_target_id=target.canonical_target_id, target_label=target.label,
        )
        if verb in TIER1_CAPS:
            # Easily taken back, and asked for by a permitted caller on a post they named.
            return authority
        if (target.provenance == "unit_member" and not ctx.mentions_others
                and commands(
                    ctx.user_message_text, verb, target, mentions_nora=ctx.mentions_nora)):
            return authority
        code = self._confirmations.ask(authority, ctx)
        return SocialActionResult(
            "refused", "confirmation_required", network, verb.value,
            confirmation_id=code, confirmation_words=f"confirm {CONFIRM_WORDS[verb]} {code}",
        )

    async def _execute_act(
        self, envelope: ActEnvelope, *, adapter: SocialActionAdapter,
        authority: ActionAuthority, ctx: TurnActionContext,
    ) -> SocialActionResult:
        verb = authority.verb
        guarantee = adapter.guarantees.get(verb, "unknown")
        event_id = authority.deterministic_event_id(pass_id=ctx.pass_id)
        room = room_key(ctx.platform, ctx.room_id) if ctx.platform and ctx.room_id else None
        # A turn with a room this cannot name records no unit either, or the act would read as
        # unit-wide. A turn with no room at all keeps its unit.
        unit = ctx.unit_id if room is not None or not ctx.room_id else None
        # The identity follows the pass, verb, target and authority, never the call order, so a
        # rebuilt pass cannot send an act twice or mistake a new one for a repeat.
        act = declare_act(
            _EXECUTOR,
            f"{authority.network}:{authority.account}:{verb.value}:{authority.canonical_target_id}",
            event=event_id, identity_key=event_id,
            authority=ActAuthority(unit=unit, identity=authority.caller, room=room),
            guarantee=guarantee,
            key=event_id if guarantee == "idempotent_effect" else None,
        )
        started = False

        async def _run(key: str | None) -> ActInvocation[ActionOutcome]:
            nonlocal started
            started = True
            token = sign_action_token(
                secret=self._signing_secret, account=authority.account,
                network=authority.network, verb=verb.value,
                canonical_target_id=authority.canonical_target_id,
                occasion=authority.occasion, act_id=act.identity.id,
                expires_at=int(self._clock().timestamp()) + self._token_ttl_seconds,
            )
            outcome = await adapter.execute(
                verb=verb, canonical_target_id=authority.canonical_target_id,
                token=token, idempotency_key=key,
            )
            return ActInvocation(outcome, _to_act_outcome(authority, outcome))

        def ended(status: ActionStatus, reason: str, verdict: str | None) -> SocialActionResult:
            return SocialActionResult(
                status, reason, authority.network, verb.value,
                act_id=act.identity.id, verdict=verdict,
            )

        try:
            if authority.occasion == "proactive":
                invocation = await self._invoke_within_budget(envelope, act, _run)
            else:
                invocation = await envelope.invoke(act, _run)
            if invocation is None:
                # Never sent again, but an answer lost earlier may be readable by now.
                return await self._reconciled(envelope, adapter, authority, act) or ended(
                    "refused", "duplicate_act", None)
            return await self._settle_result(envelope, adapter, authority, act, invocation.value)
        except _Withheld as withheld:
            return ended("refused", str(withheld), None)
        except Exception:
            # The envelope has already recorded a started act as uncertain.
            log.exception("social action did not complete")
            if started:
                return ended("unavailable", "uncertain_timeout", "uncertain")
            return ended("unavailable", "act_store_unavailable", None)

    async def _invoke_within_budget(
        self, envelope: ActEnvelope, act: Act, run: Callable[[str | None], Any],
    ) -> ActInvocation[ActionOutcome] | None:
        """Reserve this act within today's allowance, once per target, under one lock."""
        # The act record is the ledger, so a restart does not refill the day.
        # ponytail: one process holds the lock; a second one needs an advisory lock in Postgres.
        held = True
        await self._budget_lock.acquire()

        def release() -> None:
            nonlocal held
            if held:
                held = False
                self._budget_lock.release()

        async def reserved(key: str | None) -> ActInvocation[ActionOutcome]:
            release()
            return await run(key)

        try:
            # Whoever wanted it and however it ended: a person may have taken it back since.
            earlier = await envelope.by_destination(_EXECUTOR, act.destination)
            if earlier is not None and earlier.identity.id != act.identity.id:
                raise _Withheld("proactive_done_before")
            midnight = self._clock().astimezone(_DAY).replace(
                hour=0, minute=0, second=0, microsecond=0)
            spent = await envelope.count_since(_EXECUTOR, "proactive", midnight)
            if spent >= self._proactive_like_daily_budget:
                raise _Withheld("proactive_budget_spent")
            return await envelope.invoke(act, reserved)
        finally:
            release()

    async def _settle_result(
        self, envelope: ActEnvelope, adapter: SocialActionAdapter, authority: ActionAuthority,
        act: Act, outcome: ActionOutcome,
    ) -> SocialActionResult:
        verb = authority.verb
        status: ActionStatus
        if outcome.failure is None:
            status, reason, verdict = "ok", "ok", "done"
        elif outcome.failure is not ActionFailureKind.TIMEOUT:
            (status, reason), verdict = _FAILURES[outcome.failure], "failed"
        else:
            if settled := await self._reconciled(envelope, adapter, authority, act):
                return settled
            status, reason, verdict = "unavailable", "uncertain_timeout", "uncertain"
        return SocialActionResult(
            status, reason, authority.network, verb.value,
            act_id=act.identity.id, verdict=verdict,
        )

    async def _reconciled(
        self, envelope: ActEnvelope, adapter: SocialActionAdapter, authority: ActionAuthority,
        act: Act,
    ) -> SocialActionResult | None:
        """Settle an act whose answer was lost, or None while its effect stays unknown."""
        if act.guarantee != "read_back":
            return None
        settled = await envelope.settle(
            act, read_back=lambda act_id: _reconcile_read_back(adapter, authority, act_id))
        facts = settled.result if settled is not None else None
        if settled is None or not isinstance(facts, dict) or not facts.get("reconciled"):
            return None
        status: ActionStatus = "ok" if settled.verdict == "done" else "unavailable"
        reason = "reconciled_done" if settled.verdict == "done" else "reconciled_absent"
        return SocialActionResult(
            status, reason, authority.network, authority.verb.value,
            act_id=act.identity.id, verdict=settled.verdict,
        )

    def _finish(self, result: SocialActionResult, ctx: TurnActionContext) -> SocialActionResult:
        if self._metrics is not None:
            self._metrics.inc(
                "nora_social_actions_total",
                network=result.network or "unknown",
                verb=result.verb or "unknown",
                status=result.status,
                occasion=ctx.occasion,
            )
        return result


def _shown_facts(authority: ActionAuthority) -> dict[str, object]:
    """What an outcome may say. Her graph shows it to models, so no account id enters."""
    kind, _, value = authority.canonical_target_id.partition(":")
    if kind == "post":
        target = f"post:{value}"
    elif kind == "story":  # Its author's account id follows the media id.
        target = f"story:{shortcode_of(value.partition('_')[0])}"
    else:
        target = authority.target_label or object_handle(
            "profile", authority.canonical_target_id,
            account_key=f"{authority.network}:{authority.account}")
    return {"network": authority.network, "verb": authority.verb.value, "target": target}


def _to_act_outcome(authority: ActionAuthority, outcome: ActionOutcome) -> Outcome:
    if outcome.ok:
        return Outcome("done", _shown_facts(authority))
    if outcome.failure is ActionFailureKind.TIMEOUT:
        return Outcome("uncertain", {"detail": closed_code(outcome.detail, "uncertain")})
    return Outcome(
        "failed",
        {
            "failure": outcome.failure.value if outcome.failure else "unavailable",
            "detail": closed_code(outcome.detail),
        },
    )


async def _reconcile_read_back(
    adapter: SocialActionAdapter, authority: ActionAuthority, act_id: str,
) -> Outcome:
    """Absence proves nothing while the act may still run, so only the bridge may say it failed."""
    progress = await adapter.act_progress(act_id=act_id)
    if progress == "not_done":
        return Outcome("failed", {"reconciled": True, "absent": True})
    if progress == "done" or (progress == "uncertain" and await adapter.verify_state(
        verb=authority.verb, canonical_target_id=authority.canonical_target_id,
    )):
        return Outcome("done", {**_shown_facts(authority), "reconciled": True})
    return Outcome("uncertain", {"reconciled": False})


__all__ = [
    "ActionStatus",
    "SocialActionExecutor",
    "SocialActionResult",
    "TurnActionContext",
]
