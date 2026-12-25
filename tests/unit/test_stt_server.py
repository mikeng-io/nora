"""The speech service's own model loading (deploy/stt/server.py)."""

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]


def _module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"deploy/stt/{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_whisper_loads_without_kernels_from_the_hub(monkeypatch):
    """Since 5.25.0 an unset `use_kernels` fetches and runs Hub code at load time."""

    class App:
        def __init__(self, **kwargs):
            pass

        def post(self, path):
            return lambda handler: handler

        get = post

    loaded = []
    stubs = {
        "fastapi": SimpleNamespace(
            FastAPI=App, File=lambda *a, **k: None, Form=lambda *a, **k: None,
            HTTPException=Exception, UploadFile=object,
        ),
        "fastapi.responses": SimpleNamespace(JSONResponse=dict),
        "opencc": SimpleNamespace(OpenCC=lambda config: None),
        "torch": SimpleNamespace(float32="float32"),
        "transformers": SimpleNamespace(
            AutoModelForSpeechSeq2Seq=SimpleNamespace(
                from_pretrained=lambda name, **kwargs: loaded.append(kwargs)
            ),
            AutoProcessor=SimpleNamespace(
                from_pretrained=lambda name: SimpleNamespace(
                    tokenizer=None, feature_extractor=None
                )
            ),
            pipeline=lambda *args, **kwargs: "pipeline",
        ),
    }
    for name, stub in stubs.items():
        monkeypatch.setitem(sys.modules, name, stub)
    for sibling in ("config_toml", "log_line", "qwen"):
        monkeypatch.setitem(sys.modules, sibling, _module(sibling))

    assert _module("server")._load_model("noise-detection") == "pipeline"
    assert [kwargs.get("use_kernels") for kwargs in loaded] == [False]
