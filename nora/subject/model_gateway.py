"""Require a resolved, authorized gateway with declared model identities. Check destination, method,
route and model per request through the installed bounded transport for exactly one charge. Allow
pinned addresses only during admitted dispatch and refuse all other external effects."""

from __future__ import annotations

import json
import socket
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

_PORTS = {"http": 80, "https": 443}


def subject_model_names(cfg: Any, *extra: tuple[str, str]) -> tuple[str, list[str]]:
    """The single upstream and request names from the compose-time call-site census.

    `extra` adds a caller's own `(purpose, model)` routes, such as an eval judge.
    """
    from nora.app.composition_media import _describe_models

    for modality in ("image", "audio", "video"):
        describer = cfg.media.describer_for(modality)
        if describer is not None and describer.enabled and describer.provider != "omniroute":
            raise ValueError("live plan cannot use a direct-provider media lane")

    tier = cfg.llm.model
    dream = cfg.dreamer_model()
    tag = cfg.endpoint("tag", tier)
    routes = [
        ("proactive", tier),
        ("summons", tier),
        ("summons", tag[2]),  # public_summons uses the composed tag model
        ("browse", cfg.computer.browse.model),
        ("vision", cfg.media.vision_model),
        ("speech_format", cfg.speech.tts.format.model or tier),
        ("reaction", cfg.reaction.model or tier),
        ("standing", cfg.standing.model or tier),
        ("lesson_check", cfg.judge.model),
        ("dreamer", dream),
        ("subagent", tier),
        ("subagent", dream),
        *extra,
    ]
    if cfg.media.comprehension_text_model:
        routes.append(("vision", cfg.media.comprehension_text_model))
    endpoints = [tag, *(cfg.endpoint(purpose, model) for purpose, model in routes)]
    upstreams = {url for url, _, _ in endpoints}
    if len(upstreams) != 1:
        raise ValueError("live plan requires one model gateway upstream")
    # ponytail: a dispatch naming an unlisted model is refused and the trial is ERROR.
    models = {model for _, _, model in endpoints} | set(_describe_models(cfg).values())
    return upstreams.pop(), sorted(models)

#: httpx copies this admission stamp into redirects, which must refuse replay.
_ADMITTED_DISPATCH = "nora_admitted_dispatch"


@dataclass(frozen=True, slots=True)
class ModelGateway:
    """Bind the configured API base path and named subject and judge identities. Refuse undeclared
    models before dispatch and preserve aliases."""

    upstream: str
    models: frozenset[str]

    def __post_init__(self) -> None:
        parts = urlsplit(self.upstream)
        if (parts.scheme not in _PORTS or not parts.hostname or parts.username
                or parts.password or parts.query or parts.fragment):
            raise ValueError("model gateway requires a plain http(s) upstream")
        if parts.port is not None and not (0 < parts.port < 65536):
            raise ValueError("model gateway upstream has a malformed port")
        if not self.models or not all(
                isinstance(model, str) and model for model in self.models):
            raise ValueError("model gateway requires declared model identities")

    def resolve(self) -> ResolvedGateway:
        """Pin the declared upstream's addresses before the process guard installs."""
        parts = urlsplit(self.upstream)
        host = (parts.hostname or "").lower()
        port = parts.port or _PORTS[parts.scheme]
        addresses = frozenset(
            (str(item[4][0]), port)
            for item in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
        if not addresses:
            raise ValueError(
                f"model gateway upstream resolves to no address: {self.upstream}")
        return ResolvedGateway(
            scheme=parts.scheme, host=host, port=port,
            route=parts.path.rstrip("/") + "/chat/completions",
            models=self.models, addresses=addresses)


@dataclass(frozen=True, slots=True)
class ResolvedGateway:
    """A `ModelGateway` pinned against real addresses at environment open."""

    scheme: str
    host: str
    port: int
    route: str
    models: frozenset[str]
    addresses: frozenset[tuple[str, int]]

    def refusal(self, client: Any, request: Any, raw: bytes | None) -> str | None:
        """Return None only for admitted serialized requests. Check the transport selected for this
        URL so the installed budget counts the dispatch exactly once."""
        url = urlsplit(str(request.url))
        port = url.port or _PORTS.get(url.scheme, 0)
        if (url.scheme, (url.hostname or "").lower(), port) != (
                self.scheme, self.host, self.port):
            return "external_dependency_not_isolated"
        if request.method != "POST":
            return "model_method_undeclared"
        if url.path != self.route:
            return "model_path_undeclared"
        body = None
        if raw is not None:
            try:
                body = json.loads(raw)
            except (ValueError, TypeError):
                body = None
        if not isinstance(body, dict) or body.get("model") not in self.models:
            return "model_identity_undeclared"
        from nora.domain.run_budget import active_run_budget

        budget = active_run_budget.get()
        # `_send_single_request` dispatches through the transport selected
        # for this URL — a matching mount, not the client's default.
        select = getattr(client, "_transport_for_url", None)
        transport = (select(request.url) if select is not None
                     else getattr(client, "_transport", None))
        if budget is None or getattr(transport, "_budget", None) is not budget:
            return "model_dispatch_unbudgeted"
        if request.extensions.get(_ADMITTED_DISPATCH):
            return "model_dispatch_replayed"
        return None
