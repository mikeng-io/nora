"""Require a tool first, then allow the model to finish voluntarily after speaking."""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger("nora.agent.tool_choice")

#: What every model is built with (`nora.agent.factory.create_model_provider`).
FIRST_CALL = "required"

#: What `nora.agent.guards.ReplyGuard` flips it to once a terminal verb has run.
AFTER_SPEAKING = "auto"


def relax(model: Any) -> bool:
    """Relax only this tag's model because the mutation would affect other turns on a shared
    instance. Never raises: failing leaves the safer `required` in place."""
    if model is None:
        # Without an agent there is no model to relax and logging would add a traceback per turn.
        return False
    return _set(model, AFTER_SPEAKING, "relax")


def force(model: Any, tool_name: str) -> bool:
    """Pin the next call to the named tool on this tag's model and report whether it changed."""
    if model is None:
        return False
    return _set(model, {"type": "function", "function": {"name": tool_name}}, "force")


def require(model: Any) -> bool:
    """Release a routing pin to the model's original choice, which can differ across callers: a
    participation turn is built with `auto`, and `required` would take away its silence."""
    if model is None:
        return False
    initial = getattr(model, "_nora_initial_tool_choice", None)
    if initial is None:
        # Without a recorded mutation the current choice is already the initial one.
        config = model.get_config() or {}
        initial = (config.get("params") or {}).get("tool_choice", FIRST_CALL)
    return _set(model, initial, "require")


def _set(model: Any, value: Any, what: str) -> bool:
    """Copy all params back because Strands 1.50.2's shallow update_config drops siblings."""
    try:
        config = model.get_config() or {}
        params = dict(config.get("params") or {})
        if params.get("tool_choice") == value:
            return False
        if getattr(model, "_nora_initial_tool_choice", None) is None:
            model._nora_initial_tool_choice = params.get("tool_choice", FIRST_CALL)
        params["tool_choice"] = value
        model.update_config(params=params)
    except Exception:
        log.exception("could not %s tool_choice; leaving it at %s", what, FIRST_CALL)
        return False
    return True
