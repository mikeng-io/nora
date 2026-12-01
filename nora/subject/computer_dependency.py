"""The trial's one computerd origin and the scope it is allowed to serve."""

from __future__ import annotations

import ipaddress
import json
from dataclasses import dataclass, field

import aiohttp
from aiohttp.payload import BytesPayload
from yarl import URL

from nora.config import Config
from nora.domain.computer import is_eval_computer_scope
from nora.domain.computer_vms import FileScopeEndpoints, ScopedEndpoint
from nora.infra.computer.browser import BrowserError, connect_browser_cdp
from nora.subject.eval_evidence import EvidenceError
from nora.subject.url_world import http_origin


@dataclass(frozen=True, slots=True)
class EvalComputer:
    endpoint: ScopedEndpoint
    token: str = field(repr=False)

    @classmethod
    async def from_config(cls, scope: str, cfg: Config) -> EvalComputer:
        if not is_eval_computer_scope(scope):
            raise EvidenceError("case requires a reserved eval computer scope")
        selected = cfg.computer
        if not selected.enabled or not selected.scoped.enabled or not selected.scoped.registry:
            raise EvidenceError("case requires scoped computer configuration")
        endpoint = await FileScopeEndpoints(selected.scoped.registry).resolve(scope)
        token = cfg.credentials.get(selected.token_env, "")
        if endpoint is None or not endpoint.instance.strip() or not token.strip():
            raise EvidenceError("eval computer scope is unavailable")
        return cls(endpoint, token)

    @property
    def address(self) -> tuple[str, int]:
        try:
            url = URL(self.endpoint.base_url)
            host = str(ipaddress.ip_address(url.host or ""))
            port = url.explicit_port
            if (url.scheme not in {"http", "https"} or port is None or not 0 < port <= 65535
                    or url.user is not None or url.path != "/" or url.query or url.fragment):
                raise ValueError
        except ValueError:
            raise EvidenceError("eval computer registry has an invalid origin") from None
        return host, port

    async def verify(self) -> tuple[str, int]:
        address = self.address
        if not is_eval_computer_scope(self.endpoint.scope) or not self.endpoint.instance.strip():
            raise EvidenceError("eval computer registry has an invalid identity")
        try:
            async with (
                aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session,
                session.get(
                    self.endpoint.base_url + "/v1/identity",
                    headers={"Authorization": f"Bearer {self.token}"},
                    allow_redirects=False,
                ) as response,
            ):
                identity = await response.json() if response.status == 200 else None
        except (aiohttp.ClientError, OSError, TimeoutError, ValueError):
            raise EvidenceError("eval computer identity is unavailable") from None
        if (not isinstance(identity, dict) or identity.get("scope") != self.endpoint.scope
                or identity.get("instance") != self.endpoint.instance):
            raise EvidenceError("eval computer identity does not match the registry")
        return address

    def owns(self, url: URL) -> bool:
        return http_origin(str(url)) == http_origin(self.endpoint.base_url)

    async def warm_browser(self) -> None:
        try:
            async with connect_browser_cdp(
                base_url=self.endpoint.base_url, token=self.token,
                scope=self.endpoint.scope, instance=self.endpoint.instance,
            ):
                pass
        except BrowserError as exc:
            raise EvidenceError("eval computer browser proxy is unavailable") from exc

    def sends_credentials_to(self, request: aiohttp.ClientRequest) -> bool:
        return request.headers.get("Authorization") == f"Bearer {self.token}"

    def admits(self, request: aiohttp.ClientRequest) -> bool:
        url = request.url
        if request.method == "GET":
            if url.path == "/v1/identity":
                return not url.query
            return url.path == "/v1/browser" and url.query.getall("scope", []) == [
                self.endpoint.scope]
        if request.method != "POST" or not url.path.startswith("/v1/"):
            return False
        if url.path == "/v1/put":
            return url.query.getall("scope", []) == [self.endpoint.scope]
        if not isinstance(request.body, BytesPayload):
            return False
        try:
            body = json.loads(request.body.decode())
        except ValueError:
            return False
        return isinstance(body, dict) and body.get("scope") == self.endpoint.scope
