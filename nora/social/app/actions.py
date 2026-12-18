"""Policy-enforcing executor for Tier 1 (`social_engage`) and Tier 2 (`social_relation`) acts.

Enforces occasion permits, exact canonical identity resolution, exact 5-tuple action authority,
target provenance (A4), short-lived HMAC-signed action tokens (A5), and the Cognitive Graph act
envelope (`nora_act` + `nora_act_outcome`) with adapter-declared guarantees and no blind retry.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from nora.agent.toolkit.clock import utc_now
from nora.domain.instagram_links import is_handle, parse_link
from nora.domain.ports import InstagramAccountLookup, SocialSubjectIndex
from nora.domain.social_actions import (
    TIER1_CAPS,
    TIER2_MUTATIVE_CAPS,
    ActionAuthority,
    ActionFailureKind,
    ActionOccasion,
    ActionOutcome,
    ResolvedSocialItem,
    SocialActionAdapter,
    TargetProvenance,
    WriteCap,
    sign_action_token,
)
from nora.memory.app.act_scope import active_act_authority, declare_act
from nora.memory.app.acts import ActEnvelope, ActInvocation
from nora.memory.domain.acts import Act, ActAuthority, Outcome
from nora.social.app.action_policy import (
    ActionStatus,
    ResolvedTarget,
    SocialActionResult,
    TurnActionContext,
    derive_message_authority,
    extract_instagram_handles,
    extract_instagram_post_codes,
    is_shortened_or_redirect,
    match_authority,
)

log = logging.getLogger("nora.social.actions")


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
        permitted_rooms: frozenset[str] | None = None,
        permitted_callers: frozenset[str] | None = None,
        recorded_item_checker: Callable[[str, str, str], Awaitable[bool]] | None = None,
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
        self._permitted_rooms = permitted_rooms
        self._permitted_callers = permitted_callers
        self._recorded_item_checker = recorded_item_checker
        self._clock = clock
        self._metrics = metrics
        self._proactive_daily_counts: dict[str, int] = {}

    @property
    def proactive_like_enabled(self) -> bool:
        return self._proactive_like_enabled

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
        self, tool_name: str, *, occasion: ActionOccasion, room_id: str | None = None
    ) -> bool:
        """Decide whether the tool may even appear in the model's tool surface."""
        if occasion in ("reflection", "subagent", "public_summons"):
            return False
        if tool_name == "social_relation":
            if occasion != "called":
                return False
            tier = 2
        elif tool_name == "social_engage":
            if occasion == "proactive" and not self._proactive_like_enabled:
                return False
            tier = 1
        else:
            return False
        if not self.active_networks_for_tier(tier):
            return False
        return not (
            room_id is not None
            and self._permitted_rooms is not None
            and room_id not in self._permitted_rooms
        )

    async def list_requests(
        self, *, network: str, ctx: TurnActionContext, limit: int = 20
    ) -> SocialActionResult:
        """Authorised account-scoped read on `social_relation`; creates no `nora_act` row."""
        verb = WriteCap.LIST_REQUESTS
        if denied := self._check_common_permits(network=network, tier=2, verb=verb, ctx=ctx):
            return denied
        adapter = self._adapters[network]
        if await adapter.is_halted():
            return self._finish(
                SocialActionResult("unavailable", "account_halted", network, verb.value), ctx
            )
        read = await adapter.list_requests(limit=max(1, min(limit, 50)))
        if read.status == "unavailable":
            return self._finish(
                SocialActionResult(
                    "unavailable", read.detail or "unavailable", network, verb.value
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
        confirmation_id: str | None = None,
    ) -> SocialActionResult:
        """Execute a Tier 1 engagement mutation (`like`, `unlike`, `save`, `unsave`)."""
        if verb not in TIER1_CAPS:
            return self._finish(
                SocialActionResult("unavailable", "invalid_verb", network, verb.value), ctx
            )
        if denied := self._check_common_permits(network=network, tier=1, verb=verb, ctx=ctx):
            return denied
        resolved = await self._resolve_engage_target(
            network=network, link=link, item_handle=item_handle, ctx=ctx
        )
        if isinstance(resolved, SocialActionResult):
            return self._finish(resolved, ctx)
        return await self._authorize_and_run(
            network=network, tier=1, verb=verb, target=resolved,
            ctx=ctx, confirmation_id=confirmation_id,
        )

    async def relation(
        self,
        *,
        network: str,
        verb: WriteCap,
        ctx: TurnActionContext,
        person_id: str | None = None,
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
        resolved = await self._resolve_relation_target(
            network=network, person_id=person_id, person_label=person_label,
            handle=handle, ctx=ctx,
        )
        if isinstance(resolved, SocialActionResult):
            return self._finish(resolved, ctx)
        return await self._authorize_and_run(
            network=network, tier=2, verb=verb, target=resolved,
            ctx=ctx, confirmation_id=confirmation_id,
        )

    def _check_common_permits(
        self, *, network: str, tier: int, verb: WriteCap, ctx: TurnActionContext
    ) -> SocialActionResult | None:
        active_auth = active_act_authority()
        if (
            active_auth is not None
            and active_auth.pass_context is not None
            and active_auth.pass_context.occasion in {"wake", "review"}
        ):
            return self._finish(
                SocialActionResult("refused", "occasion_not_permitted", network, verb.value), ctx
            )
        if ctx.occasion in ("reflection", "subagent", "public_summons"):
            return self._finish(
                SocialActionResult("refused", "occasion_not_permitted", network, verb.value), ctx
            )
        if ctx.occasion == "proactive":
            if tier != 1 or not self._proactive_like_enabled or verb is not WriteCap.LIKE:
                return self._finish(
                    SocialActionResult("refused", "proactive_not_permitted", network, verb.value),
                    ctx,
                )
        elif ctx.occasion == "called":
            if self._permitted_rooms is not None and ctx.room_id not in self._permitted_rooms:
                return self._finish(
                    SocialActionResult("refused", "room_not_permitted", network, verb.value), ctx
                )
            if not ctx.caller_id or (
                self._permitted_callers is not None
                and ctx.caller_id not in self._permitted_callers
            ):
                return self._finish(
                    SocialActionResult("refused", "caller_not_permitted", network, verb.value), ctx
                )
        else:
            return self._finish(
                SocialActionResult("refused", "occasion_not_permitted", network, verb.value), ctx
            )
        adapter = self._adapters.get(network)
        if adapter is None or tier not in self._enabled_tiers.get(network, frozenset()):
            return self._finish(
                SocialActionResult("unavailable", "tier_disabled", network, verb.value), ctx
            )
        if verb not in adapter.write_caps:
            return self._finish(
                SocialActionResult("unavailable", "cap_unsupported", network, verb.value), ctx
            )
        return None

    async def _resolve_engage_target(
        self, *, network: str, link: str | None, item_handle: str | None, ctx: TurnActionContext
    ) -> ResolvedTarget | SocialActionResult:
        if bool(link and link.strip()) == bool(item_handle and item_handle.strip()):
            return SocialActionResult("unavailable", "need_one_target", network)
        if item_handle and item_handle.strip():
            item = ctx.known_items.get(item_handle.strip())
            if item is None or item.network != network:
                return SocialActionResult("nothing_found", "unknown_item_handle", network)
            provenance = await self._classify_item_provenance(item, ctx)
            return ResolvedTarget(
                canonical_target_id=item.canonical_target_id, provenance=provenance,
                author_person_id=item.author_person_id, is_recorded_item=item.is_recorded_item,
                match_tokens=(item_handle.strip(), item.canonical_target_id, item.canonical_url),
            )
        if link is None:
            return SocialActionResult("unavailable", "need_one_target", network)
        raw = link.strip()
        if is_shortened_or_redirect(raw):
            return SocialActionResult("refused", "redirect_or_shortener", network)
        if network != "instagram":
            return SocialActionResult("unavailable", "unsupported_network", network)
        parsed = parse_link(raw)
        if parsed is None or parsed.kind not in ("post", "reel"):
            return SocialActionResult("refused", "invalid_target_link", network)
        canonical_id = f"post:{parsed.key}"
        known = next(
            (
                it for it in ctx.known_items.values()
                if it.network == network and it.canonical_target_id == canonical_id
            ),
            None,
        )
        if known is not None:
            provenance = await self._classify_item_provenance(known, ctx)
            return ResolvedTarget(
                canonical_target_id=canonical_id, provenance=provenance,
                author_person_id=known.author_person_id, is_recorded_item=known.is_recorded_item,
                match_tokens=(canonical_id, parsed.key, parsed.url),
            )
        explicit = parsed.key in extract_instagram_post_codes(ctx.user_message_text)
        return ResolvedTarget(
            canonical_target_id=canonical_id,
            provenance="user_explicit" if explicit else "untrusted_external",
            match_tokens=(canonical_id, parsed.key, parsed.url),
        )

    async def _classify_item_provenance(
        self, item: ResolvedSocialItem, ctx: TurnActionContext
    ) -> TargetProvenance:
        if (
            item.author_person_id
            and item.author_person_id in ctx.unit_members
            and self._subjects is not None
            and await self._subjects.is_tier_zero(person_id=item.author_person_id)
        ):
            return "unit_member"
        if item.author_igid and self._subjects is not None:
            person = await self._subjects.person_for_igid(igid=item.author_igid)
            if person and person in ctx.unit_members and await self._subjects.is_tier_zero(
                person_id=person
            ):
                return "unit_member"
        code = item.canonical_target_id.removeprefix("post:")
        if code and code in extract_instagram_post_codes(ctx.user_message_text):
            return "user_explicit"
        return "untrusted_external"

    async def _resolve_relation_target(
        self,
        *,
        network: str,
        person_id: str | None,
        person_label: str,
        handle: str | None,
        ctx: TurnActionContext,
    ) -> ResolvedTarget | SocialActionResult:
        if bool(person_id and person_id.strip()) == bool(handle and handle.strip()):
            return SocialActionResult("unavailable", "need_one_target", network)
        if network != "instagram":
            return SocialActionResult("unavailable", "unsupported_network", network)
        if person_id and person_id.strip():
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
            is_member = person_id in ctx.unit_members and await self._subjects.is_tier_zero(
                person_id=person_id
            )
            tokens = tuple(t for t in (person_label.strip(), person_id.strip()) if t)
            return ResolvedTarget(
                canonical_target_id=f"account:{igid}",
                provenance="unit_member" if is_member else "untrusted_external",
                author_person_id=person_id if is_member else None,
                match_tokens=tokens,
            )
        if handle is None:
            return SocialActionResult("unavailable", "need_one_target", network)
        raw_handle = handle.strip().removeprefix("@")
        if not is_handle(raw_handle):
            return SocialActionResult("refused", "invalid_handle", network)
        if self._accounts is None:
            return SocialActionResult("unavailable", "no_account_lookup", network)
        lookup = await self._accounts.igid_for_username(username=raw_handle)
        if lookup.status == "none":
            return SocialActionResult("nothing_found", "no_such_handle", network)
        if lookup.status != "found" or not lookup.igid:
            return SocialActionResult("unavailable", "account_lookup_unavailable", network)
        person: str | None = None
        is_member = False
        if self._subjects is not None:
            person = await self._subjects.person_for_igid(igid=lookup.igid)
            if person and person in ctx.unit_members:
                is_member = await self._subjects.is_tier_zero(person_id=person)
        if is_member:
            provenance: TargetProvenance = "unit_member"
        elif raw_handle.casefold() in extract_instagram_handles(ctx.user_message_text):
            provenance = "user_explicit"
        else:
            provenance = "untrusted_external"
        return ResolvedTarget(
            canonical_target_id=f"account:{lookup.igid}", provenance=provenance,
            author_person_id=person if is_member else None, match_tokens=(raw_handle,),
        )

    async def _authorize_and_run(
        self,
        *,
        network: str,
        tier: int,
        verb: WriteCap,
        target: ResolvedTarget,
        ctx: TurnActionContext,
        confirmation_id: str | None,
    ) -> SocialActionResult:
        adapter = self._adapters[network]
        if target.provenance == "untrusted_external":
            return self._finish(
                SocialActionResult("refused", "untrusted_target", network, verb.value), ctx
            )
        authority_or_err = await self._verify_authority(
            adapter=adapter, network=network, tier=tier, verb=verb,
            target=target, ctx=ctx, confirmation_id=confirmation_id,
        )
        if isinstance(authority_or_err, SocialActionResult):
            return self._finish(authority_or_err, ctx)
        if self._envelope is None or not self._signing_secret:
            return self._finish(
                SocialActionResult(
                    "unavailable", "missing_envelope_or_secret", network, verb.value
                ),
                ctx,
            )
        if await adapter.is_halted():
            return self._finish(
                SocialActionResult("unavailable", "account_halted", network, verb.value), ctx
            )
        return self._finish(
            await self._execute_act(adapter=adapter, authority=authority_or_err, ctx=ctx), ctx
        )

    async def _verify_authority(
        self,
        *,
        adapter: SocialActionAdapter,
        network: str,
        tier: int,
        verb: WriteCap,
        target: ResolvedTarget,
        ctx: TurnActionContext,
        confirmation_id: str | None,
    ) -> ActionAuthority | SocialActionResult:
        if ctx.occasion == "proactive":
            if target.provenance != "unit_member" or not target.author_person_id:
                return SocialActionResult("refused", "proactive_member_only", network, verb.value)
            recorded = target.is_recorded_item
            if not recorded and self._recorded_item_checker is not None:
                recorded = await self._recorded_item_checker(
                    network, target.canonical_target_id, target.author_person_id
                )
            if not recorded:
                return SocialActionResult("refused", "proactive_recorded_only", network, verb.value)
            day = self._clock().astimezone(UTC).strftime("%Y-%m-%d")
            if self._proactive_daily_counts.get(day, 0) >= self._proactive_like_daily_budget:
                return SocialActionResult("refused", "proactive_budget_spent", network, verb.value)
            return ActionAuthority(
                caller="proactive", account=adapter.account, network=network,
                verb=verb, canonical_target_id=target.canonical_target_id, occasion="proactive",
            )
        confirmed = match_authority(
            ctx.confirmations, caller=ctx.caller_id, account=adapter.account, network=network,
            verb=verb, canonical_target_id=target.canonical_target_id,
            confirmation_id=confirmation_id, require_confirmation_id=True,
        )
        if confirmed is not None:
            return confirmed
        if tier == 2 and target.provenance != "unit_member":
            return SocialActionResult(
                "refused", "confirmation_required", network, verb.value, needs_confirmation=True
            )
        explicit = match_authority(
            ctx.authorized_actions, caller=ctx.caller_id, account=adapter.account, network=network,
            verb=verb, canonical_target_id=target.canonical_target_id,
            confirmation_id=None, require_confirmation_id=False,
        )
        if explicit is not None:
            return explicit
        derived = derive_message_authority(
            message_text=ctx.user_message_text, caller=ctx.caller_id, account=adapter.account,
            network=network, verb=verb, target=target,
        )
        if derived is not None:
            return derived
        return SocialActionResult("refused", "missing_action_authority", network, verb.value)

    async def _execute_act(
        self, *, adapter: SocialActionAdapter, authority: ActionAuthority, ctx: TurnActionContext
    ) -> SocialActionResult:
        if self._envelope is None:
            return SocialActionResult(
                "unavailable", "missing_envelope_or_secret", authority.network, authority.verb.value
            )
        verb = authority.verb
        guarantee = adapter.guarantees.get(verb, "unknown")
        event_id = authority.deterministic_event_id(pass_id=ctx.pass_id)
        destination = (
            f"{authority.network}:{authority.account}:{verb.value}:{authority.canonical_target_id}"
        )
        act = declare_act(
            "social.action", destination, event=event_id,
            authority=ActAuthority(unit=ctx.unit_id, identity=authority.caller, room=ctx.room_id),
            guarantee=guarantee,
            key=event_id if guarantee == "idempotent_effect" else None,
            from_pass=False,
        )

        async def _run(key: str | None) -> ActInvocation[ActionOutcome]:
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

        invocation = await self._envelope.invoke(act, _run)
        if invocation is None:
            return SocialActionResult(
                "refused", "duplicate_act", authority.network, verb.value, act_id=act.identity.id
            )
        if ctx.occasion == "proactive" and invocation.outcome.verdict == "done":
            day = self._clock().astimezone(UTC).strftime("%Y-%m-%d")
            self._proactive_daily_counts[day] = self._proactive_daily_counts.get(day, 0) + 1
        return await self._settle_result(adapter, authority, act, invocation.value)

    async def _settle_result(
        self, adapter: SocialActionAdapter, authority: ActionAuthority, act: Act,
        outcome: ActionOutcome,
    ) -> SocialActionResult:
        verb = authority.verb
        if outcome.ok:
            return SocialActionResult(
                "ok", "ok", authority.network, verb.value, act_id=act.identity.id, verdict="done"
            )
        if outcome.failure is ActionFailureKind.TIMEOUT:
            if act.guarantee == "read_back" and self._envelope is not None:
                settled = await self._envelope.settle(
                    act,
                    read_back=lambda _id: _reconcile_read_back(
                        adapter, verb, authority.canonical_target_id
                    ),
                )
                if settled is not None and settled.verdict == "done":
                    return SocialActionResult(
                        "ok", "reconciled_done", authority.network, verb.value,
                        act_id=act.identity.id, verdict="done",
                    )
                if settled is not None and settled.verdict == "failed":
                    return SocialActionResult(
                        "unavailable", "reconciled_absent", authority.network, verb.value,
                        act_id=act.identity.id, verdict="failed",
                    )
            return SocialActionResult(
                "unavailable", "uncertain_timeout", authority.network, verb.value,
                act_id=act.identity.id, verdict="uncertain",
            )
        if outcome.failure is ActionFailureKind.NOT_FOUND:
            return SocialActionResult(
                "nothing_found", outcome.detail or "not_found", authority.network, verb.value,
                act_id=act.identity.id, verdict="failed",
            )
        if outcome.failure is ActionFailureKind.REFUSED:
            return SocialActionResult(
                "refused", outcome.detail or "bridge_refused", authority.network, verb.value,
                act_id=act.identity.id, verdict="failed",
            )
        return SocialActionResult(
            "unavailable",
            outcome.detail or (outcome.failure.value if outcome.failure else "unavailable"),
            authority.network, verb.value, act_id=act.identity.id, verdict="failed",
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


def _to_act_outcome(authority: ActionAuthority, outcome: ActionOutcome) -> Outcome:
    if outcome.ok:
        return Outcome(
            "done",
            {
                "network": authority.network,
                "verb": authority.verb.value,
                "target": authority.canonical_target_id,
            },
        )
    if outcome.failure is ActionFailureKind.TIMEOUT:
        return Outcome("uncertain", {"detail": outcome.detail})
    return Outcome(
        "failed",
        {
            "failure": outcome.failure.value if outcome.failure else "unavailable",
            "detail": outcome.detail,
        },
    )


async def _reconcile_read_back(
    adapter: SocialActionAdapter, verb: WriteCap, canonical_target_id: str
) -> Outcome:
    present = await adapter.verify_state(verb=verb, canonical_target_id=canonical_target_id)
    if present is True:
        return Outcome("done", {"reconciled": True})
    if present is False:
        return Outcome("failed", {"reconciled": True, "absent": True})
    return Outcome("uncertain", {"reconciled": False})


__all__ = [
    "ActionStatus",
    "SocialActionExecutor",
    "SocialActionResult",
    "TurnActionContext",
]
