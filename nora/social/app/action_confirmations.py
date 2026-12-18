"""Single-use confirmations, issued by a refused call and spent by the caller's next message."""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from nora.domain.social_actions import ActionAuthority, WriteCap
from nora.social.app.action_commands import confirms
from nora.social.app.action_policy import TurnActionContext

#: No 0/O, 1/I/L or 5/S: a person types it back.
_ALPHABET = "ABCDEFGHJKMNPQRTUVWXYZ234678"
_CODE_LENGTH = 6
_TTL = timedelta(minutes=15)
_MAX_PENDING = 256


@dataclass(frozen=True, slots=True)
class _Pending:
    authority: ActionAuthority
    room_id: str
    issued_pass: str
    expires_at: datetime


class PendingConfirmations:
    # ponytail: process memory; a restart forgets every pending code, so the caller is asked
    # again and nothing is authorised. Persist them if that ever costs a real confirmation.
    def __init__(self, clock: Callable[[], datetime]) -> None:
        self._clock = clock
        self._pending: dict[str, _Pending] = {}

    def ask(self, authority: ActionAuthority, ctx: TurnActionContext) -> str:
        """One code per exact act, room and pass, however often the model asks."""
        now = self._clock()
        self._pending = {k: p for k, p in self._pending.items() if p.expires_at > now}
        for code, held in self._pending.items():
            if (replace(held.authority, confirmation_id=None) == authority
                    and (held.room_id, held.issued_pass) == (ctx.room_id, ctx.pass_id)):
                return code
        while len(self._pending) >= _MAX_PENDING:
            del self._pending[next(iter(self._pending))]
        code = "".join(secrets.choice(_ALPHABET) for _ in range(_CODE_LENGTH))
        self._pending[code] = _Pending(
            replace(authority, confirmation_id=code), ctx.room_id, ctx.pass_id, now + _TTL,
        )
        return code

    def confirmed(
        self, code: str, *, account: str, network: str, verb: WriteCap,
        canonical_target_id: str | None, ctx: TurnActionContext,
    ) -> ActionAuthority | None:
        """The exact act this caller confirmed in this later turn, still unspent. An omitted
        target is the confirmed one; a named target must be the same."""
        held = self._pending.get(code)
        if held is None or held.expires_at <= self._clock():
            return None
        target = canonical_target_id or held.authority.canonical_target_id
        if (held.room_id != ctx.room_id or not ctx.pass_id or held.issued_pass == ctx.pass_id
                or ctx.mentions_others
                or not confirms(
                    ctx.user_message_text, verb, code, mentions_nora=ctx.mentions_nora)
                or not held.authority.matches(
                    caller=ctx.caller_id, account=account, network=network, verb=verb,
                    canonical_target_id=target)):
            return None
        return held.authority

    def spend(self, authority: ActionAuthority) -> bool:
        """Remove the confirmation; False when another call already used it."""
        return self._pending.pop(authority.confirmation_id or "", None) is not None


__all__ = ["PendingConfirmations"]
