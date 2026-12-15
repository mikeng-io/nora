"""A migration that refuses to run names the operator command that fixes it; that command exists."""

import importlib
import re
from pathlib import Path

VERSIONS = Path(__file__).resolve().parents[2] / "nora/infra/sql/migrations/versions"
COMMAND = re.compile(r"python -m (nora(?:\.\w+)+)((?: --[\w-]+)*)")


def test_every_named_command_is_a_module_with_main_and_its_flags():
    named = {
        (module, tuple(flags.split()))
        for path in VERSIONS.glob("*.py")
        for module, flags in COMMAND.findall(path.read_text(encoding="utf-8"))
    }
    assert named, "no refusal names a command; the pattern no longer matches the text"
    for module, flags in named:
        entry = importlib.import_module(module)
        assert callable(getattr(entry, "main", None)), module
        assert entry.__file__ is not None, module
        source = Path(entry.__file__).read_text(encoding="utf-8")
        for flag in flags:
            assert f'"{flag}"' in source, f"{module} has no {flag}"
