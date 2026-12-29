"""Nora without the notes that only retell: what a talk or an evening tells is not written again."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

from nora.memory.adapters.tools import intentions, wake
from nora.memory.app.admission import AdmissionService
from nora.memory.domain.admission import Refusal
from nora.memory.domain.admission_proposals import CreateClaim
from nora.memory.domain.matters import MATTERS

#: The reason of the refusal, as reports count it, and what Nora is told.
RETOLD = "retold"
_TOLD = ("A talk or an evening already tells this, and it stays on record. Leave it. If something "
         "in it is still ahead, to be decided or going on, say so with sort: plan, question or "
         "ongoing.")
#: What the tool says of such notes, and what it says instead.
_ASKED = "situation for a one-off event"
_ASKS = "situation for a plan or what is open"
_SORTED = "noticed for everything else, such as what was shared, recommended, felt or reported"
_SORTS = "noticed only for what you did yourself"


def _instead(text: str, old: str, new: str) -> str:
    if old not in text:
        raise RuntimeError(f"the tool no longer says: {old}")
    return text.replace(old, new)


def _only_retells(proposal: Any, admitted: Any) -> bool:
    """A new situation that is no plan, no question and nothing ongoing, and not of Nora alone."""
    if (not isinstance(proposal, CreateClaim) or proposal.part != "situation"
            or proposal.sort in MATTERS):
        return False
    about = {link.target for link in admitted.links if link.type == "about"}
    return about != {f"{admitted.row.unit}:nora:nora"}


@contextmanager
def no_retelling(on: bool) -> Iterator[None]:
    """Refuse such a note where a new matter like an open one is refused, after all other checks."""
    if not on:
        yield
        return
    looked, bind = AdmissionService._same_matter, wake.WakeToolSurface.bind

    async def look(self: AdmissionService, proposal: Any, admitted: Any, context: Any) -> Any:
        if context.occasion == "wake" and _only_retells(proposal, admitted):
            return Refusal(RETOLD, "sort")  # type: ignore[arg-type]
        return await looked(self, proposal, admitted, context)

    def binding(self: wake.WakeToolSurface, *asked: Any, **how: Any) -> list[Any]:
        tools = bind(self, *asked, **how)
        for tool in tools:
            if tool.tool_spec["name"] == "graph_propose":
                tool.tool_spec["description"] = _instead(
                    tool.tool_spec["description"], _ASKED, _ASKS)
        return tools

    sort = _instead(wake._PART_FIELDS["sort"], _SORTED, _SORTS)
    with patch.object(AdmissionService, "_same_matter", look), patch.object(
            wake.WakeToolSurface, "bind", binding), patch.dict(
            wake._PART_FIELDS, {"sort": sort}), patch.dict(
            intentions._REFUSALS, {RETOLD: _TOLD}):
        yield
