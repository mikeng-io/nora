"""Only the configured, declared embedding protocol can reach the host dependency."""

from urllib.parse import urlunsplit

import aiohttp
import pytest
from aiohttp import web

from nora.infra.embedder import DIMENSIONS, LlamaEmbedder, fingerprint
from nora.subject.embedder_dependency import EmbedderDependency
from nora.subject.environment import BoundaryEvidenceError, IsolatedServices
from nora.subject.obtain import _with

_MODEL = "generated.gguf@123456789abc"


async def _upstream(aiohttp_server):
    seen = []

    async def props(request: web.Request) -> web.Response:
        seen.append(request.path)
        return web.json_response({"model_path": "/models/generated.gguf"})

    async def embedding(request: web.Request) -> web.Response:
        seen.append(request.path)
        assert "generated question" in (await request.json())["content"]["prompt_string"]
        return web.json_response([{"embedding": [1.0] * DIMENSIONS}])

    app = web.Application()
    app.router.add_get("/embed/props", props)
    app.router.add_post("/embed/embedding", embedding)
    server = await aiohttp_server(app)
    return urlunsplit(("http", f"127.0.0.1:{server.port}", "/embed", "", "")), seen


def _model_apps(cfg):
    model = web.Application()
    return {"llm.base_url": model, **dict.fromkeys(
        (f"providers.{name}.base_url" for name in cfg.providers), model)}


async def test_embedder_admits_only_the_declared_endpoint_and_fingerprint(
    example_config, aiohttp_server,
):
    url, seen = await _upstream(aiohttp_server)
    cfg = _with(_with(_with(example_config, "memory.index.embed", True),
                      "memory.index.embedder_model", _MODEL), "memory.index.embedder_url", url)
    declared = EmbedderDependency(fingerprint(_MODEL), url)
    async with IsolatedServices(database_url="sqlite://", applications=_model_apps(cfg),
                                embedder=declared) as env:
        bound = env.bind_config(cfg)
        client = LlamaEmbedder(bound.memory.index.embedder_url, query_model_file="generated.gguf")
        assert len(await client.embed_query("generated question")) == DIMENSIONS
        assert seen == ["/embed/props", "/embed/embedding"]
        async with aiohttp.ClientSession() as session:
            with pytest.raises(aiohttp.ClientError):
                await session.get(url + "/unchecked")
        with pytest.raises(BoundaryEvidenceError, match="external_dependency_not_isolated"):
            env.check()

    drifted = _with(cfg, "memory.index.embedder_model", "generated.gguf@abcdef123456")
    async with IsolatedServices(database_url="sqlite://", applications=_model_apps(cfg),
                                embedder=declared) as env:
        with pytest.raises(ValueError, match="embedder dependency changed"):
            env.bind_config(drifted)
    assert seen == ["/embed/props", "/embed/embedding"]
