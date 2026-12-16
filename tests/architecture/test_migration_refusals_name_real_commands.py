"""A migration that refuses to run names the operator command that fixes it; that command runs."""

import re
import subprocess
import sys
from pathlib import Path

VERSIONS = Path(__file__).resolve().parents[2] / "nora/infra/sql/migrations/versions"
COMMAND = re.compile(r"python -m (nora(?:\.\w+)+)((?: --[\w-]+)*)")


def test_every_named_command_answers_help_with_its_named_flags():
    named = {
        (module, tuple(flags.split()))
        for path in VERSIONS.glob("*.py")
        for module, flags in COMMAND.findall(path.read_text(encoding="utf-8"))
    }
    assert COMMAND.findall("python -m nora.infra.sql.graph_query_prepare --reader-indexes") == [
        ("nora.infra.sql.graph_query_prepare", " --reader-indexes"),
    ]
    for module in sorted({module for module, _ in named}):
        shown = subprocess.run(  # noqa: S603 -- this interpreter, a module named in the repo
            [sys.executable, "-m", module, "--help"],
            capture_output=True, text=True, timeout=120, check=False,
        )
        assert shown.returncode == 0, f"{module} --help: {shown.stderr[-500:]}"
        for flag in {flag for name, flags in named if name == module for flag in flags}:
            assert re.search(rf"(?<![\w-]){re.escape(flag)}(?![\w-])", shown.stdout), (
                f"{module} --help does not offer {flag}"
            )
