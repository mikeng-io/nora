"""Which Nora workspaces and (unit, workspace) scopes a person belongs to,
read from `policy.toml` alone: the portal's page of a person's accounts.

Here, in the composition layer, because it reads the room policy, which
`nora.infra` may not import (the import-linter contract «the room policy is
composed in»).
"""

from __future__ import annotations

from nora.policy import DEFAULT_WORKSPACE, Policy


def workspaces_of_person(policy: Policy, person_id: str) -> tuple[str, ...]:
    """Sort for stable display. Without units everyone shares the default workspace. With units an
    open room cannot establish named membership."""
    if not policy.units_declared:
        return (DEFAULT_WORKSPACE,)
    # ponytail: membership is a FILE fact — a guild entry's `persons` already
    # lists them for every channel it expands into — so `conversations` is the
    # source; `rooms()` would drop them under `_NoChannels` loaders.
    return tuple(sorted({
        policy.workspace_of(convo.unit) or ""
        for convo in policy.conversations
        if convo.persons is not None and person_id in convo.persons
    } - {""}))


def profile_scopes_of_person(policy: Policy, person_id: str) -> tuple[tuple[str, str], ...]:
    """Sort by unit for stable display. Profiles always require a named member even without units.
    Omit units without a known workspace."""
    # ponytail: same file-fact rule as `workspaces_of_person` — the guild
    # entry carries the listing, so `rooms()` would only hide it.
    return tuple(
        (unit, workspace)
        for unit in sorted({
            convo.unit for convo in policy.conversations
            if convo.persons is not None and person_id in convo.persons and convo.unit
        })
        if (workspace := policy.workspace_of(unit)) is not None
    )
