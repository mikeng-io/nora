"""The upkeep a sweep does for a Nora without loops: which passes the settings bring, and that one
that fails keeps none of the others from its turn."""

from __future__ import annotations

from types import SimpleNamespace

import aiohttp
from aiohttp import web

from nora.app import work_upkeep
from nora.app.work_upkeep import Upkeep
from nora.config_identity import ManagedOryConfig
from nora.obs.metrics import Metrics
from nora.testing.managed import FakeBindingStore
from tests.builders import override_config


class _Passes:
    def __init__(self) -> None:
        self.made: list[str] = []

    def of(self, name: str, *, fails: bool = False):
        async def once() -> None:
            self.made.append(name)
            if fails:
                raise OSError("generated secret text")
        return once


def _deps(passes: _Passes, **more) -> SimpleNamespace:
    return SimpleNamespace(
        metrics=Metrics(), record_store=SimpleNamespace(prune_all=passes.of("record", fails=True)),
        lapsed_files=SimpleNamespace(prune_all=passes.of("files")),
        drafts=SimpleNamespace(prune_all=passes.of("drafts")),
        audit_log=SimpleNamespace(prune_all=passes.of("entries")),
        dropped_history=SimpleNamespace(prune_all=passes.of("dropped")),
        usage=SimpleNamespace(
            prune_all=passes.of("usage"), add_list_prices=passes.of("prices")), **more)


async def test_each_pass_is_made_once_and_a_failure_is_counted_without_its_text(
    example_config, monkeypatch, caplog, aiohttp_server,
):
    passes, asked = _Passes(), []

    async def identities(request: web.Request) -> web.Response:
        asked.append(request.path)
        return web.json_response([])

    app = web.Application()
    app.router.add_get("/admin/identities", identities)
    kratos = str((await aiohttp_server(app)).make_url("")).rstrip("/")
    ory = ManagedOryConfig(
        kratos_public_url=kratos, kratos_admin_url=kratos, keto_read_url=kratos,
        keto_write_url=kratos, sign_in_providers=("discord",))
    cfg = override_config(example_config, {
        "store.prune_enabled": True, "identity.backend": "managed", "identity.managed": ory})
    monkeypatch.setattr(work_upkeep, "notice_sender", lambda *_: SimpleNamespace(
        send_owed=passes.of("notices")))
    monkeypatch.setattr(work_upkeep, "say_where", lambda _deps: passes.of("where")())
    async with aiohttp.ClientSession() as session:
        deps = _deps(passes, managed_session=session, managed_services=SimpleNamespace(
            reconcile=passes.of("reconcile"), bindings=FakeBindingStore(), registry=None))
        await Upkeep(cfg, deps).run()
    assert passes.made == [
        "record", "files", "drafts", "usage", "entries", "prices", "reconcile", "notices", "where",
        "dropped"]
    assert deps.metrics.get("nora_errors_total", stage="first_account_where") == 0
    assert asked == ["/admin/identities"]
    assert deps.metrics.get("nora_errors_total", stage="prune") == 1
    assert deps.metrics.get("nora_errors_total", stage="provider_accounts") == 0
    assert "OSError" in caplog.text and "generated secret text" not in caplog.text


async def test_what_the_settings_leave_off_is_not_done(example_config):
    passes = _Passes()
    deps = _deps(passes)
    deps.drafts = deps.lapsed_files = None
    await Upkeep(override_config(example_config, {"store.prune_enabled": False}), deps).run()
    # What no setting takes away.
    assert passes.made == ["usage", "entries", "prices", "dropped"]
