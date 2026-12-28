"""The root guards also protect tests whose dependencies load after setup."""

import asyncio
import gc
import importlib
import os
import sys
import tomllib
from pathlib import Path

import pytest

from nora.subject import sandbox_lock as collection_locks


def test_lock_is_isolated_for_a_collection_import(tmp_path):
    assert tmp_path == collection_locks.EVAL_LOCK_DIR


def _forget_module(patch: pytest.MonkeyPatch, name: str) -> None:
    # Restore the previous module and package binding even when either was absent.
    package, _, leaf = name.rpartition(".")
    patch.setattr(sys.modules[package], leaf, None, raising=False)
    patch.setitem(sys.modules, name, None)
    del sys.modules[name]


def test_lock_is_isolated_when_the_eval_cli_imports_sandbox(tmp_path, monkeypatch):
    import evals  # noqa: F401 - load the parent before forgetting its submodule

    with monkeypatch.context() as patch:
        _forget_module(patch, collection_locks.__name__)
        _forget_module(patch, "nora.subject.sandbox")
        _forget_module(patch, "evals.__main__")
        importlib.import_module("evals.__main__")
        locks = sys.modules[collection_locks.__name__]
        assert locks is not collection_locks
        assert tmp_path == locks.EVAL_LOCK_DIR


def test_lock_is_isolated_when_an_intermediate_module_imports_sandbox(tmp_path, monkeypatch):
    (tmp_path / "sandbox_consumer.py").write_text(
        "from nora.subject.sandbox_lock import EVAL_LOCK_DIR\n", encoding="utf-8",
    )
    with monkeypatch.context() as patch:
        _forget_module(patch, collection_locks.__name__)
        patch.syspath_prepend(str(tmp_path))
        try:
            consumer = importlib.import_module("sandbox_consumer")
            assert sys.modules[collection_locks.__name__] is not collection_locks
            assert tmp_path == consumer.EVAL_LOCK_DIR
        finally:
            sys.modules.pop("sandbox_consumer", None)


def test_eval_exchanges_is_local():
    exchanges = Path(os.environ["NORA_EVAL_EXCHANGES"])
    assert exchanges.name == "eval-evidence"
    assert exchanges.parent.is_dir()
    assert exchanges.parent.name.startswith("test_eval_exchanges_is_local")


def test_template_is_generated_without_requesting_evaluation_config(tmp_path_factory):
    obtain = importlib.import_module("nora.subject.obtain")
    target = obtain._TEMPLATE
    assert target.is_relative_to(tmp_path_factory.getbasetemp())
    assert target.name == "config.evaluation.toml"
    config = tomllib.loads(target.read_text(encoding="utf-8"))
    assert config["llm"]["base_url"] == "http://llm.generated:11434/v1"


async def test_a_client_nobody_closed_starts_nothing_when_it_is_collected() -> None:
    """Otherwise the log of whichever test runs then has its error."""
    openai = importlib.import_module("openai")
    openai.AsyncOpenAI(api_key="generated", base_url="http://127.0.0.1:1")
    gc.collect()
    assert asyncio.all_tasks() == {asyncio.current_task()}
