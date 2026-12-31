"""Build the distribution `nora-cli` (packages/nora-cli) and try it where Nora is not.

Both files are compared with the repository, then each is installed in a fresh environment outside
it and its `nora` is run. Nothing is published here. Needs `uv`, and PyPI for the dependencies."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import tomllib
import zipfile
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from email.parser import HeaderParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "packages/nora-cli"
#: What the package takes from the repository's `nora/`, and nothing else of it.
SHARED = ("nora/__init__.py", "nora/clients", "nora/host_cli")
#: Everything an installation may hold: the package, its three dependencies and what those need.
ALLOWED = frozenset({"nora-cli", "tomlkit", "pyyaml", "cryptography", "cffi", "pycparser"})
HELP = ((), ("init",), ("up",), ("down",), ("status",), ("logs",), ("platform", "add"),
        ("platform", "remove"), ("upgrade",), ("doctor",), ("get",), ("do",), ("login",),
        ("logout",), ("mcp",), ("mcp", "login"), ("mcp", "logout"))


class BuildError(Exception):
    """Why what was built must not be published."""


def _run(command: Sequence[str | Path], *, cwd: Path, env: dict[str, str] | None = None,
         told: str | None = None, code: int = 0) -> subprocess.CompletedProcess[str]:
    done = subprocess.run(  # noqa: S603 -- words made here, and no shell
        list(map(str, command)), cwd=cwd, env=env, text=True, capture_output=True, check=False,
        input=told, timeout=300)
    if done.returncode != code:
        raise BuildError(f"{' '.join(map(str, command))} ended with {done.returncode}, not {code}:"
                         f"\n{done.stdout}{done.stderr}")
    return done


def _uv() -> str:
    if (found := shutil.which("uv")) is None:
        raise BuildError("uv is not installed")
    return found


def repository_version() -> str:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    return str(project["version"])


def build(out: Path) -> tuple[Path, Path]:
    """The sdist, and the wheel made from that sdist, in the empty folder `out`."""
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise BuildError(f"{out} is not empty")
    _run([_uv(), "build", PACKAGE, "--out-dir", out, "--no-create-gitignore"], cwd=ROOT)
    sdists, wheels = list(out.glob("*.tar.gz")), list(out.glob("*.whl"))
    if len(sdists) != 1 or len(wheels) != 1:
        raise BuildError(f"not one sdist and one wheel: {sorted(p.name for p in out.iterdir())}")
    return sdists[0], wheels[0]


def shared_files() -> dict[str, bytes]:
    """The repository's own files that both archives carry, by their path."""
    listed = _run([shutil.which("git") or "/usr/bin/git", "ls-files", "-z", "--", *SHARED],
                  cwd=ROOT).stdout
    return {name: (ROOT / name).read_bytes() for name in listed.split("\0") if name}


def sdist_files(sdist: Path) -> dict[str, bytes]:
    """Its files by path below its one folder. A link is refused, since it leads out of it."""
    found = {}
    with tarfile.open(sdist) as archive:
        for member in archive:
            if member.isdir():
                continue
            content = archive.extractfile(member) if member.isreg() else None
            if content is None:
                raise BuildError(f"{sdist.name} holds {member.name}, which is no plain file")
            found[member.name.partition("/")[2]] = content.read()
    return found


def wheel_files(wheel: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(wheel) as archive:
        return {name: archive.read(name) for name in archive.namelist() if name[-1] != "/"}


def check(files: dict[str, bytes], metadata: str, *, version: str,
          shared: dict[str, bytes]) -> None:
    """That an archive is `nora-cli` at `version`, with exactly the repository's shared files."""
    said = HeaderParser().parsestr(files[metadata].decode())
    if (said["Name"], said["Version"]) != ("nora-cli", version):
        raise BuildError(f"it is {said['Name']} {said['Version']}, not nora-cli {version}")
    carried = {name: content for name, content in files.items() if name.startswith("nora/")}
    if carried != shared:
        wrong = sorted(name for name in carried.keys() | shared.keys()
                       if carried.get(name) != shared.get(name))
        raise BuildError(f"it does not carry the repository's own files: {wrong}")


def try_out(what: Path, version: str) -> list[str]:
    """Install an archive in an environment of its own, outside the repository, and run it."""
    with tempfile.TemporaryDirectory(prefix="nora-cli-") as made:
        home = Path(made).resolve()
        if home.is_relative_to(ROOT):
            raise BuildError("the trial must be outside the repository")
        source = what
        if what.name.endswith(".tar.gz"):
            with tarfile.open(what) as archive:
                archive.extractall(home / "source", filter="data")
            (source,) = (home / "source").iterdir()
        kept = {name: os.environ[name] for name in ("PATH", "LANG", "TMPDIR") if name in os.environ}
        _run([_uv(), "venv", home / "venv"], cwd=home)
        python = home / "venv/bin/python"
        _run([_uv(), "pip", "install", "--python", python, source], cwd=home)
        listed = json.loads(_run([_uv(), "pip", "list", "--python", python, "--format", "json"],
                                 cwd=home).stdout)
        installed = {re.sub(r"[-_.]+", "-", one["name"]).lower() for one in listed}
        if more := installed - ALLOWED:
            raise BuildError(f"it brings more than it may: {sorted(more)}")
        return [f"{what.name}: installed {', '.join(sorted(installed))}",
                *_run_it(home / "venv/bin/nora", home, {**kept, "HOME": str(home)}, version)]


def _run_it(nora: Path, home: Path, env: dict[str, str], version: str) -> list[str]:
    """What the installed command answered, one line for each trial."""
    said = _run([nora, "--version"], cwd=home, env=env).stdout.strip()
    if said != f"nora {version}":
        raise BuildError(f"it calls itself {said!r}")
    with ThreadPoolExecutor(4) as side_by_side:
        list(side_by_side.map(
            lambda words: _run([nora, *words, "--help"], cwd=home, env=env), HELP))
    folder = home / "instance"
    _run([nora, "init", "--non-interactive", "--dir", folder, "--platforms", "discord", "--portal"],
         cwd=home, env=env)
    written = sorted(path.name for path in folder.iterdir())
    if not {"compose.yaml", "config.toml", ".env"} <= set(written):
        raise BuildError(f"nora init wrote only {written}")
    refused = _run([nora, "migrate"], cwd=home, env=env, code=2).stderr
    if "docker compose exec nora" not in refused:
        raise BuildError(f"nora migrate is refused without saying where it runs: {refused}")
    asked = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-11-25"}}
    answer = json.loads(_run([nora, "mcp", "--url", "http://127.0.0.1:9"], cwd=home,
                             env={**env, "NORA_MCP_TOKEN": "none"},
                             told=json.dumps(asked) + "\n").stdout)
    if answer.get("result", {}).get("serverInfo", {}).get("version") != version:
        raise BuildError(f"nora mcp does not begin: {answer}")
    return [f"  {said}", f"  --help of {len(HELP)} commands ended with 0",
            f"  init wrote {', '.join(written)}", "  migrate ended with 2 and says where it runs",
            f"  mcp began as {answer['result']['serverInfo']}"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="an empty folder for both files")
    parser.add_argument("--version", default=None,
                        help="the version it must have (default: the repository's)")
    args = parser.parse_args()
    version = args.version or repository_version()
    try:
        sdist, wheel = build(args.out.resolve())
        shared = shared_files()
        check(sdist_files(sdist), "PKG-INFO", version=version, shared=shared)
        check(wheel_files(wheel), f"nora_cli-{version}.dist-info/METADATA", version=version,
              shared=shared)
        with ThreadPoolExecutor(2) as side_by_side:
            for lines in side_by_side.map(lambda what: try_out(what, version), (sdist, wheel)):
                print("\n".join(lines))
    except BuildError as exc:
        parser.exit(1, f"error: {exc}\n")
    print(f"nora-cli {version}: {sdist.name} and {wheel.name} can be published")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
