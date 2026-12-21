"""Load direct calls by catalog name when Strands supplies selected_tool=None. Register after the
guard so cancelled calls leave the shelf alone. A name not on this turn's shelf stays unknown, so
the hook cannot reach a tool the turn was not given."""

from __future__ import annotations

import logging
from typing import Any

from strands.hooks import BeforeToolCallEvent, HookProvider, HookRegistry

from .surface import ToolShelf

log = logging.getLogger("nora.agent.shelf_hook")


class ShelfLoader(HookProvider):
    """Loads a shelved tool at the moment it is called by name."""

    def __init__(self, shelf: ToolShelf) -> None:
        self._shelf = shelf

    def shelved_names(self) -> frozenset[str]:
        """The tools this pass can still load by name: offered, though not yet resident."""
        return self._shelf.names()

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeToolCallEvent, self._before_tool)

    def _before_tool(self, event: Any) -> None:
        try:
            if getattr(event, "cancel_tool", None):
                return
            if getattr(event, "selected_tool", None) is not None:
                return
            name = (getattr(event, "tool_use", None) or {}).get("name", "")
            tool = self._shelf.get(name)
            if tool is None:
                return
            registry = event.agent.tool_registry
            if name not in registry.dynamic_tools and name not in registry.registry:
                registry.register_dynamic_tool(tool)
            event.selected_tool = tool
        except Exception:
            # Never raises into the loop: the worst case is the pre-hook
            # behaviour, an «Unknown tool» she recovers from with `tool_load`.
            log.exception("ShelfLoader could not load a shelved tool; leaving the call as it was")
