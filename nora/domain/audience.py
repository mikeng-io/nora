"""Audience labels identify the loop behind each send and metric."""

from __future__ import annotations

from typing import Literal, get_args

#: The tag path: somebody addressed her (`nora.engagement.pipeline`).
TAG = "tag"
#: A fire turn nobody asked for and nobody may decline: a compute result, a relay
#: or a lost job (`nora.app.fire.FirePath`, its default).
HEARTBEAT = "heartbeat"
#: A proactive reminder Nora wrote herself.
PROACTIVE = "proactive"
#: Public summons run a model loop but hold the reply because the summons flush publishes it
#: once.
SUMMONS = "summons"

#: A public comment of Nora's own under a post, held like a summons' reply and published by the
#: act that asked for it.
COMMENT = "comment"

SpeakingAudience = Literal["tag", "heartbeat", "proactive", "summons", "comment"]

#: Every audience that runs a model loop, and therefore every `path` value
#: `reasoning_strip_log` can carry that is not a Dreamer adaptor. DERIVED from
#: the `Literal` above so the help text and the vocabulary cannot disagree.
SPEAKING_AUDIENCES: tuple[str, ...] = get_args(SpeakingAudience)

#: A one-time code sent to one person (`nora.app.otp`): a fixed template, no
#: model, into a direct message. It goes through `deliver.build` so every guard
#: and the audit-first write apply, and it never invokes an agent.
ONE_TIME_CODE = "one-time-code"

#: What a holder of a link is told in private (`nora.app.link_notices`): a fixed text, as a
#: one-time code's is, and nothing in it is secret.
LINK_NOTICE = "link-notice"

#: Audiences that send a fixed notice rather than speech: through
#: `deliver.build`, never a model loop.
NOTICE_AUDIENCES: tuple[str, ...] = (ONE_TIME_CODE, LINK_NOTICE)

AUDIENCES: tuple[str, ...] = SPEAKING_AUDIENCES + NOTICE_AUDIENCES
