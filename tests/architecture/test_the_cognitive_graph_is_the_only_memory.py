"""The Cognitive Graph is the only memory: Honcho is named nowhere in the code, compose file or config templates.

Runs the locked `git grep -niE 'honcho' -- nora docker-compose.yml config.example.toml identity.example.toml`
against the tree (exit 1 is clean; any other nonzero exit fails). The positive control runs it over this
file, which names the backend, so a blind or case-sensitive instrument cannot pass.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().relative_to(ROOT).as_posix()


def _locked_gate(*paths: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["git", "grep", "-niE", "honcho", "--", *paths],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )


def test_the_retired_backend_is_named_nowhere_the_gate_reads() -> None:
    found = _locked_gate(
        "nora", "docker-compose.yml", "config.example.toml", "identity.example.toml",
    )
    assert found.returncode in (0, 1), f"git grep failed: {found.stderr}"
    unexpected = found.stdout.splitlines()
    assert not unexpected, (
        "the retired memory backend is named again; say what the surviving thing "
        "does instead:\n" + "\n".join(unexpected)
    )


def test_the_gate_matches_the_name_in_either_case() -> None:
    found = _locked_gate(HERE)
    assert found.returncode == 0, f"the gate found nothing in {HERE}: {found.stderr}"
    lines = found.stdout.splitlines()
    assert any("Honcho" in line for line in lines)
    assert any("'honcho'" in line for line in lines)
