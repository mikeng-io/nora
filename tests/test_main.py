import asyncio
import json
import shutil
import sys
import tomllib
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import anyio
import pytest
import sqlalchemy as sa
import tomli_w
from aiohttp import web
from alembic import command

from nora.__main__ import App, StartupError, build_app
from nora.agent.room import Room
from nora.domain.models import TagContext
from nora.engagement.graph_context import EngagementGraph
from nora.infra.embedder import QUERY_TIMEOUT_SECONDS, fingerprint, model_file
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
from nora.infra.sql.migrations_runner import alembic_config, head_revision
from nora.memory import AnchorItem, CalledInput, ProactiveInput, wire
from nora.memory.adapters import retrieval_store
from nora.memory.domain.retrieval import RetrievalAnchors
from nora.obs.metrics import Metrics
from nora.testing.memory_index import FakeQueryEmbedder, bag_of_words
from tests.infra.test_pass_anchors import NOW, SCOPE
from tests.infra.test_retrieval_scope import PERSON, ROOM, UNIT, write_edge
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.unit.test_engagement_pipeline import _msg

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
async def env(tmp_path, monkeypatch, aiohttp_server, clean_pg_url, example_config_path):
    # `clean_pg_url` supplies a reset module database and exports DATABASE_URL, which
    # the composition root reads (store.database_url_env).
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")

    async def accounts(request):
        return web.json_response(["+85290000100"])

    app = web.Application()
    app.router.add_get("/api/v1/accounts", accounts)
    # `id` is what makes this catch-all a *working* Honcho as well as a working
    # signal-cli: `HonchoClient.ensure_session` reads `id` off the session POST
    # and returns None (so `feed` returns False) without it. Nothing asserts on
    # the extra key; it is what lets a test drive a successful feed end to end.
    app.router.add_route("*", "/{tail:.*}",
                         lambda r: web.json_response({"ok": True, "id": "session-1"}))
    daemon = await aiohttp_server(app)

    with example_config_path.open("rb") as f:
        cfg = tomllib.load(f)
    base = str(daemon.make_url("")).rstrip("/")
    cfg["platforms"]["signal"]["base_url"] = base
    # This fixture's aiohttp server fakes a DIRECT signal-cli (/api/v1/accounts
    # + a working catch-all). The example ships `mode = "bridge"`, which would
    # make the registry build a BridgeAdapter and call `/v1/self` — a route the
    # fake does not serve and these tests do not exercise.
    cfg["platforms"]["signal"]["mode"] = "direct"
    cfg["store"]["data_dir"] = str(tmp_path)
    cfg["doctrine"]["dir"] = str(ROOT / "nora" / "doctrine")
    # Same reason as the doctrine line above: the config file lives in tmp_path,
    # which has no `nora/prompts/reflection`, and the corpus is validated at startup.
    cfg["dreamer"]["dir"] = str(ROOT / "nora" / "prompts" / "reflection")
    cfg["identity_file"] = str(tmp_path / "identity.toml")
    cfg["policy_file"] = str(tmp_path / "policy.toml")
    cfg["obs"]["metrics"]["port"] = 0
    (tmp_path / "identity.toml").write_text(
        "[persons.miles]\nname = \"Miles\"\n[[persons.miles.signal]]\nphone = \"+852111\"\n"
    )
    (tmp_path / "policy.toml").write_text(
        'default = "deny"\n[[conversations]]\nplatform = "signal"\n'
        'id = "Z3JvdXA="\nlabel = "group"\npersons = "*"\n'
    )
    path = tmp_path / "config.toml"
    with path.open("wb") as f:
        tomli_w.dump(cfg, f)
    return path


async def test_build_app_wires_everything(env):
    app = await build_app(env)
    try:
        assert app.deps.dispatcher is not None
        assert app.adapter.platform == "signal"
        assert app.account == "+85290000100"
        assert app.doctrine.sha256
    finally:
        await app.shutdown()


@pytest.mark.parametrize("enabled", (False, True))
async def test_the_claim_reviser_stands_only_where_it_is_turned_on(env, enabled):
    cfg = tomllib.loads(env.read_text())
    cfg.setdefault("cognition", {})["reviser"] = {"enabled": enabled, "pause_seconds": 7}
    env.write_text(tomli_w.dumps(cfg))
    app = await build_app(env)
    try:
        reviser = app.deps.wake_poller._reviser
        assert (reviser is not None) is enabled
        if enabled:
            assert (reviser._pause, hasattr(reviser._asked, "complete")) == (7, True)
    finally:
        await app.shutdown()


async def _nora(config: Path, *arguments: str) -> tuple[int, str]:
    """The command as an operator types it, in a process of its own."""
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "nora", "--config", str(config), *arguments, cwd=ROOT,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    said, _ = await asyncio.wait_for(process.communicate(), 60)
    return process.returncode, said.decode()


async def test_the_reviser_is_run_by_hand_on_a_database_from_before_it(
    env, clean_pg_url, scenario, aiohttp_server,
):
    asked = []

    async def complete(request):
        asked.append(await request.json())
        notes = asked[-1]["messages"][-1]["content"].count("<note ")
        said = {"claims": [{"n": n, "title": "Release 8.0.3", "summary": "It waits."}
                           for n in range(1, notes + 1)]}
        return web.json_response({
            "id": "x", "object": "chat.completion", "created": 0, "model": "generated",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": json.dumps(said)}}],
            "usage": {"prompt_tokens": 500, "completion_tokens": 40, "total_tokens": 540}})

    app = web.Application()
    app.router.add_post("/{tail:.*}", complete)
    model = await aiohttp_server(app)
    cfg = tomllib.loads(env.read_text())
    cfg["llm"]["base_url"] = str(model.make_url("/v1"))
    env.write_text(tomli_w.dumps(cfg))
    for n in range(23):
        await scenario.claim(f"claim-{n}", part="situation", content={"text": "It waits."})
    await scenario.engine.dispose()
    await asyncio.to_thread(
        command.downgrade, alembic_config(clean_pg_url), "0213_channel_category")

    assert await _nora(env, "migrate") == (0, f"schema at {head_revision()}\n")
    status, said = await _nora(env, "memory", "revise-claims")
    assert status == 0 and "lack a part: 23" in said and asked == [], said
    write = ("memory", "revise-claims", "--apply", "--parallel", "4", "--per-minute", "6000")
    status, said = await _nora(env, *write, "--limit", "10")
    assert status == 0 and "10 claim(s) got a part" in said, said
    status, said = await _nora(env, *write)
    assert status == 0 and "13 claim(s) got a part" in said, said
    assert "1000 tokens in and 80 out" in said and "It waits" not in said
    status, said = await _nora(env, *write)
    assert status == 0 and "lack a part: 0" in said and len(asked) == 3


@pytest.fixture
async def embedder_env(env, scenario):
    cfg = tomllib.loads(env.read_text())
    cfg["memory"]["index"]["embed"] = True
    env.write_text(tomli_w.dumps(cfg))
    await anyio.Path(cfg["policy_file"]).write_text(
        'default = "deny"\n[[conversations]]\nplatform = "signal"\n'
        f'id = "{ROOM}"\nunit = "{UNIT}"\nlabel = "Fixture room"\npersons = "*"\n'
        'ambient = true\n'
    )
    await anyio.Path(cfg["identity_file"]).write_text(
        f'[persons.{PERSON}]\nname = "Fixture reader"\n'
        f'[[persons.{PERSON}.signal]]\nphone = "+852111"\n'
    )
    await scenario.exchange("exact-fixture", "Quasars")
    await scenario.exchange("vector-fixture", "Lantern celebrations")
    model = cfg["memory"]["index"]["embedder_model"]
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.graph_id == "vector-fixture",
        ).values(embedding=bag_of_words("Quasars"), embedding_model=fingerprint(model)))
    return env


@pytest.mark.parametrize("site", ("called", "proactive", "live-wake"))
async def test_live_pass_wiring_contributes_a_vector_only_row(embedder_env, monkeypatch, site):
    embedder = FakeQueryEmbedder()
    clients = []

    def client(url, *, timeout_seconds, query_model_file):
        clients.append((url, timeout_seconds, query_model_file))
        return embedder

    monkeypatch.setattr(wire, "LlamaEmbedder", client)
    app = await build_app(embedder_env)
    try:
        deps = app.deps
        item = AnchorItem("exact-fixture", "Quasars")
        if site == "proactive":
            assembler = deps.proactive_poller._proactive._assembler
            occasion, data = "proactive", ProactiveInput(None, item)
        else:
            assembler = (deps.wake_poller._runner._assembler if site == "live-wake"
                         else deps.engagement._graph._assembler)
            # Wake uses graph IDs today. Run a query on its wired assembler.
            occasion, data = "called", CalledInput(item)
        context = await assembler.assemble(occasion, data, (), SCOPE, NOW)
        assert (context.status, context.cause) == ("ok", None)
        assert {"exact-fixture", "vector-fixture"} <= context.shown
        assert embedder.calls == ["Quasars"]
        index = app.cfg.memory.index
        assert clients == [(
            index.embedder_url, QUERY_TIMEOUT_SECONDS, model_file(index.embedder_model),
        )]
    finally:
        await app.shutdown()


@pytest.mark.parametrize("failure", (OSError("offline"), TimeoutError()),
                         ids=("unavailable", "timeout"))
async def test_called_pass_keeps_its_context_when_query_embedding_fails(
    embedder_env, monkeypatch, failure,
):
    embedder = FakeQueryEmbedder(fail=failure)
    monkeypatch.setattr(wire, "LlamaEmbedder", lambda *args, **kwargs: embedder)
    app = await build_app(embedder_env)
    try:
        assembler = app.deps.engagement._graph._assembler
        data = CalledInput(AnchorItem("exact-fixture", "Quasars"))
        context = await assembler.assemble("called", data, (), SCOPE, NOW)
        assert (context.status, context.cause) == ("partial", "query_embedding_failed")
        assert 'cause="query_embedding_failed"' in context.render()
        assert "exact-fixture" in context.shown and "vector-fixture" not in context.shown
        assert embedder.calls == ["Quasars"]
    finally:
        await app.shutdown()


async def test_disabled_embedding_reports_the_same_partial_read_in_a_pass_and_tool(
    embedder_env, monkeypatch,
):
    cfg = tomllib.loads(embedder_env.read_text())
    cfg["memory"]["index"]["embed"] = False
    embedder_env.write_text(tomli_w.dumps(cfg))

    def unexpected_client(*args, **kwargs):
        pytest.fail("A disabled embedder must not be constructed")

    monkeypatch.setattr(wire, "LlamaEmbedder", unexpected_client)
    app = await build_app(embedder_env)
    try:
        engagement = app.deps.engagement
        assembler = engagement._graph._assembler
        query = "Quasars"
        data = CalledInput(AnchorItem(None, query))
        context = await assembler.assemble("called", data, (), SCOPE, NOW)
        tool = engagement._tool_registry._engagement_graph_retrieval
        room = Room(platform="signal", conversation_id=ROOM, roster_source=None,
                    access=app.deps.access)
        result = await tool.read(room, ROOM, SCOPE, NOW, anchors=RetrievalAnchors(query=query),
                                 depth=2)
        assert context.status == result["status"] == "partial"
        assert context.cause == "query_embedding_failed"
        assert result["note"].startswith(f"Graph read is partial: {context.cause}. ")
        assert context.shown == {"exact-fixture", "exact-fixture-message"}
        assert result["keys"] == [
            ["aggregate", "exact-fixture"], ["item", "exact-fixture-message"],
        ]
    finally:
        await app.shutdown()


@pytest.mark.parametrize("read_budget", (12.0, 8.0))
async def test_slow_pass_embedding_leaves_time_to_walk_and_load_other_seeds(
    embedder_env, scenario, monkeypatch, read_budget,
):
    loop = asyncio.get_running_loop()
    started_at = loop.time()
    elapsed = 0.0

    async def spend(seconds):
        nonlocal elapsed
        elapsed += seconds
        reached = asyncio.Event()
        loop.call_at(loop.time(), reached.set)
        await reached.wait()

    class SlowEmbedder(FakeQueryEmbedder):
        async def embed_query(self, query):
            self.calls.append(query)
            first = read_budget / 2 + 0.5
            await spend(first)
            await spend(QUERY_TIMEOUT_SECONDS - first)
            raise TimeoutError

    embedder = SlowEmbedder()
    original_load = retrieval_store.load_selected

    async def load_after_work(*args, **kwargs):
        await spend(3.0)
        return await original_load(*args, **kwargs)

    monkeypatch.setattr(wire, "LlamaEmbedder", lambda *args, **kwargs: embedder)
    monkeypatch.setattr(retrieval_store, "load_selected", load_after_work)
    await scenario.item("anchor-fixture", "A separate anchor", id=9001)
    await scenario.claim("linked-fixture", content={"text": "A separate claim"})
    await write_edge(scenario, "linked-fixture", "anchor-fixture", "cites")

    app = await build_app(embedder_env)
    try:
        live_graph = app.deps.engagement._graph
        graph = EngagementGraph(app.deps.access, live_graph._ids, live_graph._assembler,
                                timeout_seconds=read_budget)
        ctx = TagContext("generated-budget-test", replace(_msg(ROOM), body="Quasars"), None, (), 0)
        with monkeypatch.context() as clock_patch:
            clock_patch.setattr(loop, "time", lambda: started_at + elapsed)
            result = await graph._assemble("called", ctx, (), SCOPE, NOW, 9001, None)

        assert (result.status, result.cause) == ("partial", "query_embedding_failed")
        assert {"anchor-fixture", "exact-fixture", "linked-fixture"} <= result.shown
        assert "vector-fixture" not in result.shown
        assert embedder.calls == ["Quasars"]
        assert elapsed == read_budget / 2 + 0.5 + 3.0 < read_budget
    finally:
        await app.shutdown()


async def test_missing_secret_refuses_to_start(env, monkeypatch):
    monkeypatch.delenv("OMNIROUTE_API_KEY", raising=False)
    with pytest.raises(StartupError, match="OMNIROUTE_API_KEY"):
        await build_app(env)


@pytest.mark.parametrize("broken", ["frontmatter", "identity"])
async def test_a_broken_doctrine_refuses_to_start(env, tmp_path, broken):
    doctrine_dir = tmp_path / "doctrine"
    shutil.copytree(ROOT / "nora" / "doctrine", doctrine_dir)
    if broken == "frontmatter":
        (doctrine_dir / "broken.md").write_text("no frontmatter")
    else:
        (doctrine_dir / "core/identity.md").unlink()
    cfg = tomllib.loads(env.read_text())
    cfg["doctrine"]["dir"] = str(doctrine_dir)
    env.write_text(tomli_w.dumps(cfg))
    with pytest.raises(StartupError, match="doctrine"):
        await build_app(env)


async def test_a_broken_reflection_objective_refuses_to_start(env, tmp_path):
    """Composition refuses an invalid objective and names its file."""
    dreamer_dir = tmp_path / "dreamer"
    shutil.copytree(ROOT / "nora" / "prompts" / "reflection", dreamer_dir)
    (dreamer_dir / "passes" / "broken.md").write_text("no frontmatter")
    cfg = tomllib.loads(env.read_text())
    cfg["dreamer"]["dir"] = str(dreamer_dir)
    env.write_text(tomli_w.dumps(cfg))
    with pytest.raises(StartupError, match=r"broken\.md"):
        await build_app(env)


async def test_a_missing_dreamer_corpus_refuses_to_start(env, tmp_path):
    """Deny-by-default for instructions: an absent tree is not an empty one.
    A Dreamer that came up with no objectives would look identical to a healthy
    one until somebody went looking for rows that were never written."""
    cfg = tomllib.loads(env.read_text())
    cfg["dreamer"]["dir"] = str(tmp_path / "not-there")
    env.write_text(tomli_w.dumps(cfg))
    with pytest.raises(StartupError, match="Dreamer"):
        await build_app(env)


async def test_a_duplicate_person_mapping_refuses_to_start(env, tmp_path):
    (tmp_path / "identity.toml").write_text(
        "[persons.a]\nname = \"A\"\n[[persons.a.signal]]\nphone = \"+1\"\n"
        "[persons.b]\nname = \"B\"\n[[persons.b.signal]]\nphone = \"+1\"\n"
    )
    with pytest.raises(StartupError, match="duplicate"):
        await build_app(env)


async def test_an_undeterminable_account_refuses_to_start(env):
    cfg = tomllib.loads(env.read_text())
    cfg["platforms"]["signal"]["base_url"] = "http://127.0.0.1:1"
    env.write_text(tomli_w.dumps(cfg))
    with pytest.raises(StartupError, match="account"):
        await build_app(env)


async def test_a_broken_migration_refuses_to_start(env, monkeypatch):
    """`run_migrations` is wrapped in `StartupError` handling: an Alembic failure
    exits with `startup failed: ...`, not a raw traceback. A DATABASE_URL
    pointing nowhere reachable is a reliable way to make `command.upgrade`
    fail."""
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql+asyncpg://bad:bad@127.0.0.1:1/nope"
    )
    with pytest.raises(StartupError, match="migration"):
        await build_app(env)


async def test_the_database_is_migrated_at_startup(env, clean_pg_url):
    from nora.infra.sql.migrations_runner import current_revision, head_revision

    app = await build_app(env)
    try:
        assert current_revision(clean_pg_url) == head_revision()
        assert (await app.store.stats())["schema_revision"] == head_revision()
    finally:
        await app.shutdown()


async def test_shutdown_closes_the_omniroute_client(env):
    app = await build_app(env)
    client = app.deps.client
    await app.shutdown()
    assert client.is_closed()


async def test_the_prune_sweep_actually_prunes(clean_pg_url, monkeypatch):
    """Proves `runtime.prune_loop` — the sweep `App.run` wires in via
    `nora.app.runtime` — runs and calls `store.prune_all`, not merely that the
    coroutine exists. `append` does not prune inline, so this sweep is the only
    thing that enforces the retention window in production."""
    import asyncio
    import contextlib

    import nora.__main__ as main_module
    from nora.app.runtime import prune_loop
    from nora.domain.models import NormalizedMessage
    from nora.infra.sql import SqlRecordStore, create_sql_engine
    from nora.obs.metrics import Metrics

    monkeypatch.setattr(main_module, "PRUNE_INTERVAL_SECONDS", 0.01)
    store = SqlRecordStore(create_sql_engine(clean_pg_url), max_per_conversation=3)
    metrics = Metrics()
    try:
        for i in range(10):
            await store.append(message=NormalizedMessage(
                "signal", "g1", "group", "+1", "A", i, f"m{i}", {}))
        assert len(await store.recent(conversation_id="g1", limit=1000)) == 10

        task = asyncio.create_task(
            prune_loop(store, metrics, interval_seconds=main_module.PRUNE_INTERVAL_SECONDS)
        )
        # Poll the CONDITION (the row count actually dropping), not the clock:
        # a fixed sleep is true on an idle loop and false on a loaded one.
        # The timeout is a DEADLOCK GUARD, not a measurement.
        try:
            deadline = asyncio.get_running_loop().time() + 5.0
            rows = await store.recent(conversation_id="g1", limit=1000)
            while len(rows) != 3:
                if asyncio.get_running_loop().time() > deadline:
                    pytest.fail(
                        "the prune sweep did not prune within 5s; "
                        f"rows={len(rows)}, expected 3"
                    )
                await asyncio.sleep(0.01)
                rows = await store.recent(conversation_id="g1", limit=1000)
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

        assert len(await store.recent(conversation_id="g1", limit=1000)) == 3
    finally:
        await store.aclose()


async def _run_briefly_and_record_prune_wiring(env, monkeypatch) -> list[dict]:
    """Drive `App.run()` far enough to reach its background spawns, with
    `runtime.prune_loop` replaced by a recorder.

    A spy rather than a row count on purpose: the question here is the WIRING
    (does `App.run` spawn the sweep at all), which is a different question from
    `test_the_prune_sweep_actually_prunes` above — that one drives `prune_loop`
    directly and stays green whether or not anything wires it in. Between the
    two, both halves are covered: the sweep works, and the flag decides whether
    it runs.
    """
    import asyncio
    import contextlib

    import nora.__main__ as main_module

    calls: list[dict] = []

    async def _never() -> None:
        await asyncio.sleep(3600)

    def _spy(*args: object, **kwargs: object) -> object:
        calls.append(dict(kwargs))
        return _never()

    monkeypatch.setattr(main_module.runtime, "prune_loop", _spy)
    app = await build_app(env)
    try:
        task = asyncio.create_task(app.run())
        for _ in range(50):
            await asyncio.sleep(0.02)
            if calls:
                break
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    finally:
        await app.shutdown()
    return calls


async def test_the_retention_sweep_is_not_spawned_when_the_flag_is_off(env, monkeypatch):
    """`store.prune_enabled = false` must stop the sweep being wired in at all.

    Not merely widened: `prune_all` runs a `row_number()` window over the WHOLE
    `messages` table on every tick, so a huge `max_per_conversation` would keep
    paying for that scan forever in order to delete nothing. The flag has to
    reach the spawn, which is what this asserts.
    """
    import tomllib

    import tomli_w

    cfg = tomllib.loads(env.read_text())
    cfg["store"]["prune_enabled"] = False
    env.write_text(tomli_w.dumps(cfg))

    assert await _run_briefly_and_record_prune_wiring(env, monkeypatch) == [], (
        "prune_enabled = false must not spawn the retention sweep"
    )


async def test_the_retention_sweep_is_spawned_when_the_flag_is_on(env, monkeypatch):
    """The control for the test above — without it, deleting the spawn entirely
    would leave that one green and this file would assert nothing about pruning
    ever happening. `config.example.toml` carries no `prune_enabled`, so this
    also pins the DEFAULT: absent means enabled, i.e. today's behaviour."""
    import tomllib

    cfg = tomllib.loads(env.read_text())
    assert "prune_enabled" not in cfg["store"], (
        "this test's point is the DEFAULT; the fixture must not set the flag"
    )

    assert await _run_briefly_and_record_prune_wiring(env, monkeypatch), (
        "an unset prune_enabled must keep spawning the retention sweep"
    )


@pytest.mark.parametrize(
    ("provider", "expected_class", "expected_key"),
    [
        ("tavily", "TavilySearchProvider", "tavily-key"),
        ("exa", "ExaSearchProvider", "exa-key"),
    ],
)
async def test_build_app_builds_the_search_backend_the_config_names(
    env, monkeypatch, provider, expected_class, expected_key,
):
    """Both keys are exported, so the branch cannot pass by accident: only the
    SELECTED backend's `api_key_env` may be the one that was read."""
    monkeypatch.setenv("TAVILY_API_KEY", "tavily-key")
    monkeypatch.setenv("EXA_API_KEY", "exa-key")
    cfg = tomllib.loads(env.read_text())
    cfg["search"] = {"enabled": True, "provider": provider}
    env.write_text(tomli_w.dumps(cfg))

    app = await build_app(env)
    try:
        client = app.deps.engagement._tool_registry._search
        assert type(client).__name__ == expected_class
        assert client._api_key == expected_key
    finally:
        await app.shutdown()


async def test_build_app_leaves_search_unwired_when_the_selected_backend_is_keyless(
    env, monkeypatch,
):
    """The control: Tavily's key is
    present and Exa's is not, so a branch that resolved the key before reading
    `provider` would build a working-looking Exa client on Tavily's credential
    and 401 on every call. Off means `None`, and both tools answer
    `unavailable` (R-5), never a silent empty."""
    monkeypatch.setenv("TAVILY_API_KEY", "tavily-key")
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    cfg = tomllib.loads(env.read_text())
    cfg["search"] = {"enabled": True, "provider": "exa"}
    env.write_text(tomli_w.dumps(cfg))

    app = await build_app(env)
    try:
        assert app.deps.engagement._tool_registry._search is None
    finally:
        await app.shutdown()


async def test_app_run_spawns_the_lazy_adoption_backfill(env, monkeypatch):
    """The wiring, not the coroutine: build the real app, audit a message from a
    sender identity.toml *does* know, then drive `App.run()` long enough for the
    background sweep to fire, and assert the row came back marked.

    `App.run()` blocks forever by design (it gathers the adapter tasks), so this
    runs it as a task and cancels it — the same shape production shutdown uses.
    """
    import asyncio
    import contextlib

    import nora.__main__ as main_module
    from nora.domain.models import NormalizedMessage

    monkeypatch.setattr(main_module, "ADOPTION_START_DELAY_SECONDS", 0.0)
    app = await build_app(env)
    try:
        # Ingested while unmapped: person_id NULL, nothing ever fed.
        row_id = await app.deps.audit.append(message=NormalizedMessage(
            "signal", "Z3JvdXA=", "group", "+852111", "Miles", 1, "congee", {}))
        assert (await app.deps.audit.unattributed(limit=10))[0].id == row_id

        task = asyncio.create_task(app.run())
        for _ in range(100):
            await asyncio.sleep(0.02)
            if not await app.deps.audit.unattributed(limit=10):
                break
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

        assert await app.deps.audit.unattributed(limit=10) == [], (
            "App.run() must spawn the lazy-adoption backfill"
        )
    finally:
        await app.shutdown()


async def test_app_run_starts_a_listener_for_every_adapter_not_just_signal(env, monkeypatch):
    """`App.run` supervises EVERY adapter in the registry, not a single-element
    `SupervisedAdapter` list built from `deps.adapter`: a second enabled
    platform is built and identity-resolved at startup, and must also have
    `listen()` called or it is present in `/health` but deaf in practice.
    `runtime.start_adapters`/`supervise_adapter` are generic over any number of
    adapters; this pins the call site to the whole registry.

    A second adapter is inserted into the live registry rather than enabled
    through config, because building a real `DiscordAdapter` would need a bot
    token and a Gateway to connect to. `AdapterRegistry.adapters` is an ordinary
    dict on a frozen dataclass, so this is the registry the app actually reads.
    """
    import asyncio
    import contextlib

    import nora.app.runtime as runtime_module

    class _SecondAdapter:
        platform = "discord"

        def __init__(self) -> None:
            self.listened = False

        async def listen(self, *, on_message) -> None:
            self.listened = True
            await asyncio.sleep(3600)

        def promote(self) -> None:
            pass

    from nora.domain.ports import PlatformIdentity

    app = await build_app(env)
    second = _SecondAdapter()
    app.deps.registry.adapters["discord"] = second
    app.deps.registry.promote(
        "discord",
        PlatformIdentity(platform="discord", primary="generated-bot", aliases=frozenset()),
    )

    started: list[str] = []
    real_start = runtime_module.start_adapters

    def _capture(background, adapters, metrics):
        started.extend(a.platform for a in adapters)
        return real_start(background, adapters, metrics)

    monkeypatch.setattr(runtime_module, "start_adapters", _capture)

    try:
        task = asyncio.create_task(app.run())
        for _ in range(100):
            await asyncio.sleep(0.02)
            if second.listened:
                break
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

        assert sorted(started) == ["discord", "signal"], (
            "App.run must supervise every adapter in the registry"
        )
        assert second.listened, "the second platform's listen() must actually be called"
    finally:
        await app.shutdown()


# ---- the restart floor -------------------------------------------------------

async def _run_briefly(app, *, until, polls: int = 100) -> None:
    import asyncio
    import contextlib

    task = asyncio.create_task(app.run())
    try:
        for _ in range(polls):
            await asyncio.sleep(0.02)
            if await until():
                break
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_app_embeds_graph_search_and_stops_projecting_legacy_messages(
    env, clean_pg_url, aiohttp_server,
):
    import sqlalchemy as sa

    from nora.domain.models import NormalizedMessage
    from nora.infra.embedder import fingerprint
    from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
    from nora.infra.sql.engine import create_sql_engine
    from nora.infra.sql.schema import MEMORY_NODE
    from tests.unit.test_embedder import FakeLlamaServer

    model_id = "model-a.gguf@0000"
    model = fingerprint(model_id)

    server = await aiohttp_server(FakeLlamaServer().app())
    url = str(server.make_url("")).rstrip("/")
    cfg = tomllib.loads(env.read_text())
    cfg["memory"]["index"].update(
        embed=True, embedder_url=url, embedder_model=model_id, refresh_seconds=0.05,
    )
    env.write_text(tomli_w.dumps(cfg))
    policy = env.parent / "policy.toml"
    policy.write_text(policy.read_text() + 'unit = "friends"\nhome_room = true\n')
    app = await build_app(env)
    engine = create_sql_engine(clean_pg_url)
    graph_query = sa.select(GRAPH_SEARCH.c.embedding, GRAPH_SEARCH.c.embedding_model).where(
        GRAPH_SEARCH.c.text.endswith(": Generated graph vector input."),
    )

    async def target_is_indexed():
        async with engine.connect() as conn:
            row = (await conn.execute(graph_query)).one_or_none()
        return row is not None and row.embedding is not None

    try:
        record_id = await app.store.append(message=NormalizedMessage(
            "signal", "Z3JvdXA=", "group", "+852111", None, 1_800_000_000_000,
            "Generated graph vector input.", {},
        ), person_id="miles")
        await _run_briefly(app, until=target_is_indexed)
        async with engine.connect() as conn:
            graph = (await conn.execute(graph_query)).one()
            legacy = await conn.scalar(sa.select(MEMORY_NODE.c.id).where(
                MEMORY_NODE.c.kind == "message", MEMORY_NODE.c.source_id == str(record_id),
            ))
        assert graph.embedding is not None
        assert len(graph.embedding) == 2048 and graph.embedding_model == model
        assert legacy is None
    finally:
        try:
            await app.shutdown()
        finally:
            await engine.dispose()


class _Spawns:
    """The background set, recording each loop it is given instead of running it."""

    def __init__(self) -> None:
        self.names: list[str] = []

    def spawn(self, coro) -> None:
        self.names.append(coro.__qualname__)
        coro.close()


class _Codes:
    async def send_forever(self, *, interval_seconds: float) -> None:
        return None


class _OwedReadings:
    async def run(self) -> None:
        return None


class _Drafts:
    async def send_forever(self) -> None:
        return None

    async def prune_all(self) -> int:
        return 0


@pytest.mark.parametrize("loop", [
    "_Codes.send_forever", "_OwedReadings.run", "_Drafts.send_forever",
    "LinkNotices.send_forever", "prune_loop"])
@pytest.mark.parametrize("driven", [False, True], ids=["live", "driven"])
def test_a_live_app_starts_its_clocks_and_a_driven_one_does_not(driven, loop):
    deps = SimpleNamespace(background=_Spawns(), metrics=Metrics(), graph_observe=None,
                           otp=_Codes(), owed_readings=_OwedReadings(), health_recorder=None,
                           managed_services=SimpleNamespace(bindings=None, links=None),
                           registry=SimpleNamespace(adapters={}), audit=None, doctrine_store=None,
                           lapsed_files=object(), drafts=_Drafts(), slots=None)
    cfg = SimpleNamespace(heartbeat=SimpleNamespace(enabled=False),
                          identity=SimpleNamespace(backend="managed"),
                          doctrine=SimpleNamespace(canary=""))
    App(cfg=cfg, deps=deps, driven=driven)._start_clocks()
    assert (loop in deps.background.names) is not driven
