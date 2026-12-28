"""What a model's HTTP answer looks like on the wire, and readers of what was asked of it."""

import json
from collections.abc import Iterator
from contextlib import suppress
from typing import Any


def completion(model: str, content: str, *, stream: bool = False) -> dict[str, Any]:
    response: dict[str, Any] = {
        "id": "generated-response",
        "object": "chat.completion",
        "created": 1,
        "model": model,
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": content},
            }
        ],
        "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
    }
    result: dict[str, Any] = {"status": 200, "headers": {"x-omniroute-model": model + "-served"}}
    if stream:
        chunks = [
            {
                **response,
                "object": "chat.completion.chunk",
                "choices": [
                    {
                        "index": 0,
                        "delta": {"role": "assistant", "content": content},
                        "finish_reason": None,
                    }
                ],
            },
            {
                **response,
                "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            },
        ]
        result["headers"]["content-type"] = "text/event-stream"
        result["chunks"] = chunks
    else:
        result["json"] = response
    return {"method": "POST", "path": "/v1/chat/completions", "response": result}


def objects(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, str):
        with suppress(ValueError, TypeError):
            yield from objects(json.loads(value))
    elif isinstance(value, dict):
        yield value
        for child in value.values():
            yield from objects(child)
    elif isinstance(value, list):
        for child in value:
            yield from objects(child)


def texts(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from texts(child)
    elif isinstance(value, list):
        for child in value:
            yield from texts(child)
