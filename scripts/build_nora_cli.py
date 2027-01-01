"""Build the distribution `nora-cli` (packages/nora-cli) and try it where Nora is not.

Two builds of a commit have to give the same bytes. Both files are compared with the repository,
then each is installed in a fresh environment outside it and its `nora` is run. Nothing is
published here. Needs `uv`, and PyPI for the dependencies."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import tomllib
import zipfile
from collections.abc import Collection, Sequence
from concurrent.futures import ThreadPoolExecutor
from email.parser import HeaderParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "packages/nora-cli"
#: What the package takes from the repository beside its own folder, and nothing else of it.
SHARED = ("nora/__init__.py", "nora/clients", "nora/host_cli")
#: Its runtime dependencies, and all an installation may hold with what those need.
NEEDED = frozenset({"tomlkit", "pyyaml", "cryptography"})
ALLOWED = NEEDED | {"nora-cli", "cffi", "pycparser"}
#: What setuptools writes into each archive beside the tracked files.
SDIST_METADATA = frozenset({"PKG-INFO", "setup.cfg", *(f"nora_cli.egg-info/{name}" for name in (
    "PKG-INFO", "SOURCES.txt", "dependency_links.txt", "entry_points.txt", "requires.txt",
    "top_level.txt"))})
WHEEL_METADATA = ("METADATA", "WHEEL", "RECORD", "entry_points.txt", "top_level.txt")
HELP = ((), ("init",), ("up",), ("down",), ("status",), ("logs",), ("platform", "add"),
        ("platform", "remove"), ("upgrade",), ("doctor",), ("get",), ("do",), ("login",),
        ("logout",), ("mcp",), ("mcp", "login"), ("mcp", "logout"))


class BuildError(Exception):
    """Why what was built must not be published."""


def _run(command: Sequence[str | Path], *, cwd: Path, env: dict[str, str] | None = None,
         told: str | None = None, code: int = 0,
         umask: int = -1) -> subprocess.CompletedProcess[str]:
    done = subprocess.run(  # noqa: S603 -- words made here, and no shell
        list(map(str, command)), cwd=cwd, env=env, text=True, capture_output=True, check=False,
        input=told, timeout=300, umask=umask)
    if done.returncode != code:
        raise BuildError(f"{' '.join(map(str, command))} ended with {done.returncode}, not {code}:"
                         f"\n{done.stdout}{done.stderr}")
    return done


def _uv() -> str:
    if (found := shutil.which("uv")) is None:
        raise BuildError("uv is not installed")
    return found


def _git(*words: str) -> str:
    return _run([shutil.which("git") or "/usr/bin/git", *words], cwd=ROOT).stdout


def repository_version() -> str:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    return str(project["version"])


def commit_time() -> str:
    """The time every file of a build bears: SOURCE_DATE_EPOCH, else that of the commit."""
    return os.environ.get("SOURCE_DATE_EPOCH") or _git("log", "-1", "--format=%ct").strip()


def build(out: Path) -> tuple[Path, Path]:
    """The sdist, and the wheel made from that sdist, in the empty folder `out`."""
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise BuildError(f"{out} is not empty")
    env = {**os.environ, "SOURCE_DATE_EPOCH": commit_time()}
    into = ("--out-dir", out, "--no-create-gitignore")
    _run([_uv(), "build", "--sdist", PACKAGE, *into], cwd=ROOT, env=env)
    for sdist in list(out.iterdir()):
        even_out(sdist, int(env["SOURCE_DATE_EPOCH"]))
        # A wheel keeps the modes its files are unpacked with.
        _run([_uv(), "build", "--wheel", sdist, *into], cwd=ROOT, env=env, umask=0o022)
    sdists, wheels = list(out.glob("*.tar.gz")), list(out.glob("*.whl"))
    if len(sdists) != 1 or len(wheels) != 1 or len(list(out.iterdir())) != 2:
        raise BuildError(f"not one sdist and one wheel: {sorted(p.name for p in out.iterdir())}")
    return sdists[0], wheels[0]


def even_out(sdist: Path, time: int) -> None:
    """Write an sdist again without its builder's name, umask and clock, which setuptools keeps."""
    packed = io.BytesIO()
    with tarfile.open(sdist) as given, tarfile.open(
            fileobj=packed, mode="w", format=tarfile.PAX_FORMAT) as made:
        for member in sorted(given.getmembers(), key=lambda one: one.name):
            member.uid = member.gid = 0
            member.uname = member.gname = ""
            member.mtime, member.pax_headers = time, {}
            member.mode = 0o755 if member.isdir() else 0o644
            made.addfile(member, given.extractfile(member) if member.isreg() else None)
    sdist.write_bytes(gzip.compress(packed.getvalue(), mtime=time))


def digest(archive: Path) -> str:
    return hashlib.sha256(archive.read_bytes()).hexdigest()


def same(built: dict[Path, str]) -> None:
    """That their folder still holds the archives that were checked and nothing beside them, after
    their code has run: all that is there is published."""
    there = {path for folder in {archive.parent for archive in built} for path in folder.iterdir()}
    if other := sorted(path.name for path in there ^ built.keys()):
        raise BuildError(f"added or taken away while they were tried: {other}")
    if changed := [archive.name for archive, before in built.items() if digest(archive) != before]:
        raise BuildError(f"changed while they were tried: {changed}")


def tracked_files() -> dict[str, bytes]:
    """Every tracked file the sdist holds, by its path there."""
    package = f"{PACKAGE.relative_to(ROOT).as_posix()}/"
    listed = _git("ls-files", "-z", "--", "LICENSE", *SHARED, package).split("\0")
    return {name.removeprefix(package): (ROOT / name).read_bytes() for name in listed
            if name and name != f"{package}.gitignore"}


def in_wheel(tracked: dict[str, bytes], info: str) -> dict[str, bytes]:
    """Those of them that a wheel holds, by their path there."""
    return {f"{info}/licenses/LICENSE": tracked["LICENSE"],
            **{name: content for name, content in tracked.items()
               if name.startswith(("nora/", "nora_cli/"))}}


def sdist_files(sdist: Path) -> dict[str, bytes]:
    """Its files by path below its one folder. A link is refused, since it leads out of it."""
    found: dict[str, bytes] = {}
    with tarfile.open(sdist) as archive:
        for member in archive:
            folder, _, name = member.name.partition("/")
            if member.isdir() and folder == sdist.name.removesuffix(".tar.gz"):
                continue
            content = archive.extractfile(member) if member.isreg() else None
            if content is None or name in found or folder != sdist.name.removesuffix(".tar.gz"):
                raise BuildError(f"{sdist.name} holds {member.name}, which is no plain file of its "
                                 "one folder, or is there twice")
            found[name] = content.read()
    return found


def wheel_files(wheel: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise BuildError(f"{wheel.name} holds a file twice")
        return {name: archive.read(name) for name in names}


def check(files: dict[str, bytes], tracked: dict[str, bytes], generated: Collection[str],
          metadata: str, version: str) -> None:
    """That an archive is `nora-cli` at `version` and asks for its three dependencies, and holds
    the tracked files as they are, what setuptools generated, and nothing else."""
    wrong = sorted(name for name in {*files, *tracked, *generated}
                   if name not in files
                   or (name not in generated and files[name] != tracked.get(name)))
    if wrong:
        raise BuildError(f"it differs from the repository's tracked files: {wrong}")
    said = HeaderParser().parsestr(files[metadata].decode())
    if (said["Name"], said["Version"]) != ("nora-cli", version):
        raise BuildError(f"it is {said['Name']} {said['Version']}, not nora-cli {version}")
    asked = said.get_all("Requires-Dist", [])
    names = [_canonical(re.split(r"[^A-Za-z0-9._-]", one)[0]) for one in asked]
    if sorted(names) != sorted(NEEDED):
        raise BuildError(f"it asks for {asked}, not for {sorted(NEEDED)} alone")


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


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
        installed = {_canonical(one["name"]) for one in listed}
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
        built = {archive: digest(archive) for archive in (sdist, wheel)}
        with tempfile.TemporaryDirectory(prefix="nora-cli-again-") as again:
            if [digest(archive) for archive in build(Path(again))] != list(built.values()):
                raise BuildError("a second build of this commit gave other bytes")
        tracked, info = tracked_files(), f"nora_cli-{version}.dist-info"
        check(sdist_files(sdist), tracked, SDIST_METADATA, "PKG-INFO", version)
        check(wheel_files(wheel), in_wheel(tracked, info),
              [f"{info}/{name}" for name in WHEEL_METADATA], f"{info}/METADATA", version)
        with ThreadPoolExecutor(2) as side_by_side:
            for lines in side_by_side.map(lambda what: try_out(what, version), (sdist, wheel)):
                print("\n".join(lines))
        same(built)
    except BuildError as exc:
        parser.exit(1, f"error: {exc}\n")
    for archive, sha256 in built.items():
        print(f"{sha256}  {archive.name}")
    print(f"nora-cli {version} can be published")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
