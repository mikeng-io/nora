"""Audience labels identify the loop behind each send and metric. An omitted audience falls
outside runbook filters. Shadow sends pass delivery guards without invoking a model, so only
speaking audiences should produce reasoning-strip rows.
"""

from __future__ import annotations

from typing import Literal, get_args

#: The tag path: somebody addressed her (`nora.engagement.pipeline`).
TAG = "tag"
#: A fire turn nobody asked for and nobody may decline: a compute result, a relay
#: or a lost job (`nora.app.fire.FirePath`, its default).
HEARTBEAT = "heartbeat"
#: The ambient participation occasion.
PARTICIPATION = "participation"
#: A proactive reminder Nora wrote herself.
PROACTIVE = "proactive"
#: Public summons run a model loop but hold the reply because the summons flush publishes it
#: once.
SUMMONS = "summons"

SpeakingAudience = Literal["tag", "heartbeat", "participation", "proactive", "summons"]

#: Every audience that runs a model loop, and therefore every `path` value
#: `reasoning_strip_log` can carry that is not a Dreamer adaptor. DERIVED from
#: the `Literal` above so the help text and the vocabulary cannot disagree.
SPEAKING_AUDIENCES: tuple[str, ...] = get_args(SpeakingAudience)

#: The participation shadow mirror: operator review traffic, never room
#: speech, so its failures must not read as the tag path's.
SHADOW = "participation-shadow"

#: Shadow sends build an inert watch. A strip row here would imply a model call.
SHADOW_AUDIENCES: tuple[str, ...] = (SHADOW,)

#: A one-time code sent to one person (`nora.app.otp`): a fixed template, no
#: model, into a direct message. It goes through `deliver.build` so every guard
#: and the audit-first write apply, and it never invokes an agent.
ONE_TIME_CODE = "one-time-code"

#: Audiences that send a fixed notice rather than speech: through
#: `deliver.build`, never a model loop, and not review traffic either.
NOTICE_AUDIENCES: tuple[str, ...] = (ONE_TIME_CODE,)

AUDIENCES: tuple[str, ...] = SPEAKING_AUDIENCES + SHADOW_AUDIENCES + NOTICE_AUDIENCES
