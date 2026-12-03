"""The single reload-outcome vocabulary, shared by recording and metric help."""

from typing import Literal, get_args

ReloadOutcome = Literal["applied", "refused", "restart_required"]
RELOAD_OUTCOMES = get_args(ReloadOutcome)
