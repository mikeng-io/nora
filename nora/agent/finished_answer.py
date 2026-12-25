"""Give an answer the model finished but did not send to the real `message_send`."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from nora.agent.pass_tools import _unwrap_tool_status

#: Every record of the call carries its id, so each says that code made it and not the model.
MADE_BY_CODE = "made_by_code_"


async def send_finished_answer(agent: Any, text: str) -> str | None:
    """Run one `message_send` with exactly `text`, under the turn's own guards and records. Returns
    its status, None where a guard vetoed the call or it raised."""
    call = {"toolUseId": f"{MADE_BY_CODE}{uuid4().hex}", "name": "message_send",
            "input": {"text": text}}
    # The loop runs a call that already ends its messages, and one turn is over before it could ask
    # the model.
    await agent.invoke_async(
        [{"role": "assistant", "content": [{"toolUse": call}]}],
        invocation_state={}, limits={"turns": 1},
    )
    result = agent.messages[-1]["content"][0]["toolResult"]
    return _unwrap_tool_status(result, "message_send")
