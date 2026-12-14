"""Use an explicit worker allowlist because research excludes computer writes while tag turns
include sends. A worker may use documents, computers and room lookups but cannot speak, remember or
schedule."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Set
from typing import Any

from nora.domain.models import PersonRef
from nora.obs.metrics import Metrics

from .registry import ToolRegistry
from .room import Room

log = logging.getLogger("nora.agent.subagent_tools")

#: The tools the worker may change something with. Everything else it holds is a read.
ACTS: frozenset[str] = frozenset({
    "computer_run", "computer_write", "computer_edit", "computer_import",
    "computer_export", "document_publish",
    # the worker's own place-keeper: not a lookup, not an effect outside
    "checkpoint_update",
})

#: Read-only tools that are still not the worker's.
NOT_LOOKUPS: frozenset[str] = frozenset({
    # reads that leave the launching room: the worker's reach is one room
    "room_list",
    # Exclude unit-wide graph searches from a room-scoped worker.
    "graph_search", "graph_read",
    # the social reads stay on the tag path (a person asked for that account, now)
    "instagram_read", "instagram_search", "x_read", "x_search",
    "linkedin_read", "linkedin_search",
    # reads that belong to a live turn or to a Dreamer pass
    "tool_load", "music_read", "gif_search",
    "computer_session_list",
    # Nora's own handle on background jobs: a worker that held it would recurse
    "subagent_list", "subagent_read",
})

#: Held by nobody on a worker, whatever the registry grows: every send path, every
#: note and memory write, and the document state change.
NEVER: frozenset[str] = frozenset({
    "message_send",
    "image_create", "video_create",
    "document_set_status",
    "music_play", "music_cancel", "music_update",
    # no recursion: a worker never starts, reads or stops a worker
    "subagent_create", "subagent_list", "subagent_read", "subagent_cancel",
})

#: The activation tool the agent factory wires (`AgentSkills`); the guard must admit it.
SKILLS_TOOL = "skills"


class SubagentToolsError(RuntimeError):
    """The worker's tools could not be built as the closed list says. The job fails;
    it never runs with a tool it should not hold, or without the requester."""


def granted_names(registry: ToolRegistry) -> frozenset[str]:
    """The allowlist, derived from the registry's own read-only query."""
    return (registry.read_only_tools() - NOT_LOOKUPS) | ACTS


class SubagentToolSource:
    """Builds one job's tools. Holds the process-lifetime collaborators; `build` is per job."""

    def __init__(
        self, *, registry: ToolRegistry, store: Any, persons: Any,
        metrics: Metrics, rosters: Mapping[str, Any] | None = None,
        self_ids: Set[str] = frozenset(), access: Any = None,
    ) -> None:
        self._registry = registry
        self._store = store
        self._persons = persons
        self._access = access
        # The descriptive `Persons` the built tools close over: the selected
        # backend's view — absent under managed, never a stale file answer.
        self._view = access.persons_view() if access is not None else persons
        self._metrics = metrics
        self._rosters = dict(rosters or {})
        self._self_ids = self_ids  # the live view, never a copy

    def tool_param_names(self) -> Mapping[str, frozenset[str]]:
        """Supply accepted argument names for guard validation."""
        return self._registry.tool_param_names()

    async def _room(self, *, platform: str, conversation_id: str, requester_person_id: str) -> Room:
        tagger: PersonRef | None = (
            await self._access.person_ref(requester_person_id)
            if self._access is not None
            else self._persons.by_person.get(requester_person_id)
        )
        if tagger is None:
            raise SubagentToolsError(
                f"requester {requester_person_id!r} is not in the identity backend: the worker "
                "would hold no requester and document_publish would refuse every call"
            )
        return Room(
            platform=platform, conversation_id=conversation_id,
            roster_source=self._rosters.get(platform), persons=self._view,
            access=self._access,
            tagger=tagger, self_ids=self._self_ids,
        )

    async def run_computer(
        self, *, job_id: str, platform: str, conversation_id: str, conversation_type: str,
        requester_person_id: str, command: str,
    ) -> dict[str, Any]:
        """One `computer_run` call as the worker's own actor: the runner's way to create the
        job's folder and copy its inputs in, audited like any call the worker makes (actor
        `subagent`, path `subagent`, the job's lease key). Not a model-facing tool."""
        room = await self._room(
            platform=platform, conversation_id=conversation_id,
            requester_person_id=requester_person_id,
        )
        specs = self._registry.specs(
            store=self._store, conversation_id=conversation_id,
            conversation_type=conversation_type, persons=self._view,
            deliverer=None, metrics=self._metrics, room=room, subagent_job=job_id,
        )
        spec = next(s for s in specs if s.name == "computer_run")
        return await spec.call(command=command)

    async def build(
        self, *, job_id: str, platform: str, conversation_id: str, conversation_type: str,
        requester_person_id: str, checkpoint_sink: Any = None,
    ) -> list[Any]:
        """The worker's tools for one job, from the job's recorded room facts.
        `checkpoint_sink` is the job's `SubagentProgress`, where `checkpoint_update` writes."""
        room = await self._room(
            platform=platform, conversation_id=conversation_id,
            requester_person_id=requester_person_id,
        )
        grant = granted_names(self._registry)
        surface = self._registry.surface(
            grant=grant, store=self._store, conversation_id=conversation_id,
            conversation_type=conversation_type, persons=self._view,
            # No deliverer, ever: nothing the worker holds speaks to anybody.
            deliverer=None, metrics=self._metrics, room=room,
            subagent_job=job_id, checkpoint_sink=checkpoint_sink,
        )
        names = {getattr(t, "tool_name", "") for t in surface.tools}
        held = names & NEVER
        outside = names - grant
        if held or outside:
            raise SubagentToolsError(
                f"the worker's surface holds {sorted(held | outside)}, which the closed "
                "list does not allow"
            )
        return list(surface.tools)
